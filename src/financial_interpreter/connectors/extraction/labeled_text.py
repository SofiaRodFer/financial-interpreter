"""Perfis locais de extração por rótulo literal em texto/OCR de documentos."""

from __future__ import annotations

import re
import unicodedata
from typing import Any

MAX_PROFILE_FIELDS = 10
MAX_LABEL_CHARS = 80
MAX_VALUE_CHARS = 200
MAX_SOURCE_CHARS = 300_000
MAX_LABEL_MATCHES = 200
CAPTURE_MODES = {"same_line_after_label", "next_nonempty_line"}
PROFILE_FIELD_KEYS = {
    "issuer.name": "text",
    "issuer.tax_id": "identifier",
    "beneficiary.name": "text",
    "beneficiary.tax_id": "identifier",
    "installation_id": "identifier",
    "contract_id": "identifier",
    "customer_id": "identifier",
    "document.reference": "identifier",
}


class LabelProfileError(ValueError):
    """Um perfil de rótulos não obedece aos limites do extrator local."""


def validate_label_profile(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != {"schema_version", "fields"}:
        raise LabelProfileError("O perfil precisa conter somente schema_version e fields")
    if type(value.get("schema_version")) is not int or value["schema_version"] != 1:
        raise LabelProfileError("schema_version deve ser 1")
    fields = value.get("fields")
    if not isinstance(fields, list) or not 1 <= len(fields) <= MAX_PROFILE_FIELDS:
        raise LabelProfileError(f"Use de 1 a {MAX_PROFILE_FIELDS} campos por perfil")
    normalized: list[dict[str, str]] = []
    keys: set[str] = set()
    labels: set[str] = set()
    for index, item in enumerate(fields, start=1):
        if not isinstance(item, dict) or set(item) != {"field_key", "label", "capture"}:
            raise LabelProfileError(f"Campo {index}: informe field_key, label e capture")
        field_key = item.get("field_key")
        if not isinstance(field_key, str) or field_key not in PROFILE_FIELD_KEYS:
            raise LabelProfileError(f"Campo {index}: tipo de dado não permitido")
        label = item.get("label")
        if not isinstance(label, str) or not 2 <= len(label.strip()) <= MAX_LABEL_CHARS:
            raise LabelProfileError(f"Campo {index}: o rótulo deve ter de 2 a {MAX_LABEL_CHARS} caracteres")
        if "\n" in label or "\r" in label or "\x00" in label:
            raise LabelProfileError(f"Campo {index}: o rótulo deve estar em uma única linha")
        capture = item.get("capture")
        if not isinstance(capture, str) or capture not in CAPTURE_MODES:
            raise LabelProfileError(f"Campo {index}: forma de captura não permitida")
        folded_label = _fold(label.strip())
        if folded_label in labels:
            raise LabelProfileError("O perfil contém rótulos repetidos")
        if field_key in keys:
            raise LabelProfileError("Escolha no máximo um rótulo por tipo de campo")
        labels.add(folded_label)
        keys.add(field_key)
        normalized.append({"field_key": field_key, "label": label.strip(), "capture": capture})
    return {"schema_version": 1, "fields": normalized}


def extract_labeled_fields(
    source_text: str,
    profile: dict[str, Any],
    *,
    method: str = "labeled_text",
) -> dict[str, Any]:
    """Extrai somente valores não ambíguos; nunca escolhe entre valores distintos."""
    validated = validate_label_profile(profile)
    text = source_text[:MAX_SOURCE_CHARS]
    lines = text.splitlines()
    known_labels = [item["label"] for item in validated["fields"]]
    output: list[dict[str, Any]] = []
    diagnostics: list[dict[str, str]] = []
    for config in validated["fields"]:
        matches, too_many_matches = _capture(
            lines, config["label"], config["capture"], known_labels
        )
        if too_many_matches:
            diagnostics.append({"field_key": config["field_key"], "status": "too_many_matches"})
            continue
        distinct: dict[str, tuple[str, int]] = {}
        for raw, line_number in matches:
            value = _normalize(config["field_key"], raw)
            if value and len(value) <= MAX_VALUE_CHARS:
                distinct.setdefault(value, (raw, line_number))
        if not distinct:
            diagnostics.append({"field_key": config["field_key"], "status": "not_found"})
            continue
        if len(distinct) > 1:
            diagnostics.append({"field_key": config["field_key"], "status": "ambiguous"})
            continue
        normalized, (raw, line_number) = next(iter(distinct.items()))
        output.append({
            "field_key": config["field_key"],
            "raw_value": raw[:MAX_VALUE_CHARS],
            "normalized_value": normalized,
            "method": method,
            "quality": "candidate",
            "evidence": f"Rótulo “{config['label']}” · linha {line_number}",
            "validation_flags": ["profile_label_match", "not_independently_verified"],
        })
        diagnostics.append({"field_key": config["field_key"], "status": "found"})
    return {"fields": output, "diagnostics": diagnostics}


def _capture(
    lines: list[str], label: str, capture_mode: str, known_labels: list[str]
) -> tuple[list[tuple[str, int]], bool]:
    folded_label = _fold(label)
    candidates: list[tuple[str, int]] = []
    for index, line in enumerate(lines):
        folded_line, offsets = _fold_with_offsets(line)
        start = 0
        while (position := folded_line.find(folded_label, start)) >= 0:
            end = position + len(folded_label)
            start = max(end, position + 1)
            if not _has_label_boundaries(folded_line, position, end):
                continue
            original_end = offsets[end - 1] + 1 if end and offsets else len(line)
            if capture_mode == "same_line_after_label":
                value_end = _next_label_position(line, original_end, known_labels)
                value = line[original_end:value_end].rstrip(" \t:：-–—")
                value = value.lstrip(" \t:：-–—")
                if value.strip():
                    candidates.append((value.strip(), index + 1))
                    if len(candidates) > MAX_LABEL_MATCHES:
                        return [], True
                continue
            for next_index in range(index + 1, min(index + 3, len(lines))):
                value = lines[next_index].strip()
                if value:
                    value_end = _next_label_position(value, 0, known_labels)
                    value = value[:value_end].rstrip(" \t:：-–—").strip()
                    if value:
                        candidates.append((value, next_index + 1))
                        if len(candidates) > MAX_LABEL_MATCHES:
                            return [], True
                    break
    return candidates, False


def _next_label_position(line: str, start: int, labels: list[str]) -> int:
    folded_line, offsets = _fold_with_offsets(line)
    earliest = len(line)
    folded_start = len(_fold(line[:start]))
    for label in labels:
        folded_label = _fold(label)
        position = folded_line.find(folded_label, folded_start)
        if position < 0 or not _has_label_boundaries(folded_line, position, position + len(folded_label)):
            continue
        original_position = offsets[position]
        earliest = min(earliest, original_position)
    return earliest


def _has_label_boundaries(line: str, start: int, end: int) -> bool:
    before = line[start - 1] if start else " "
    after = line[end] if end < len(line) else " "
    return not (before.isalnum() or after.isalnum())


def _normalize(field_key: str, raw: str) -> str:
    value = unicodedata.normalize("NFKC", raw).strip()
    if field_key.endswith(".name"):
        return " ".join(value.split())[:MAX_VALUE_CHARS]
    # A masked identifier must not become a strong identity condition.
    if re.search(r"(?:\*|•|…|\bx\b){2,}", value, re.IGNORECASE):
        return ""
    return "".join(char for char in value.upper() if char.isalnum())[:MAX_VALUE_CHARS]


def _fold_with_offsets(value: str) -> tuple[str, list[int]]:
    folded: list[str] = []
    offsets: list[int] = []
    for index, char in enumerate(value):
        for normalized in unicodedata.normalize("NFKD", char).casefold():
            if not unicodedata.combining(normalized):
                folded.append(normalized)
                offsets.append(index)
    return "".join(folded), offsets


def _fold(value: str) -> str:
    return _fold_with_offsets(value)[0]


__all__ = [
    "CAPTURE_MODES", "LabelProfileError", "MAX_LABEL_MATCHES", "PROFILE_FIELD_KEYS",
    "extract_labeled_fields", "validate_label_profile",
]
