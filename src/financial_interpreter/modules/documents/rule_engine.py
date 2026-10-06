"""Validação e avaliação pura do DSL de regras documentais.

Este módulo não conhece HTTP, SQLite, Drive ou o estado mutável da interface.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

Truth = Literal["true", "false", "unknown"]

DOCUMENT_TYPES = {
    "bill", "payment_receipt", "bank_slip", "nfe", "nfce", "nfse", "receipt", "other"
}
DOCUMENT_CATEGORIES = {"Contas", "Notas fiscais", "Outros"}
FIELD_TYPES: dict[str, str] = {
    "issuer.name": "text",
    "issuer.tax_id": "identifier",
    "beneficiary.name": "text",
    "beneficiary.tax_id": "identifier",
    "installation_id": "identifier",
    "contract_id": "identifier",
    "customer_id": "identifier",
    "document.reference": "identifier",
    "fiscal.access_key": "identifier",
    "competence": "period",
    "organization_period": "period",
    "issued_on": "date",
    "due_on": "date",
    "payment_date": "date",
    "amount": "money",
}
_TEXT_CONTAINS_FIELDS = {"issuer.name", "beneficiary.name"}
_IDENTITY_FIELDS = {
    "issuer.tax_id", "beneficiary.tax_id", "installation_id", "contract_id",
    "customer_id", "document.reference", "fiscal.access_key",
}
_ALLOWED_CONDITION_KEYS = {"field", "op", "value", "values"}


class RuleValidationError(ValueError):
    """Uma regra ultrapassa o contrato estruturado permitido."""


@dataclass(frozen=True)
class Evaluation:
    state: Truth
    groups: tuple[dict[str, Any], ...]


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def content_hash(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def validate_rule(value: Any) -> dict[str, Any]:
    """Valida o contrato V1 e devolve uma cópia JSON serializável normalizada."""
    if not isinstance(value, dict):
        raise RuleValidationError("A regra deve ser um objeto")
    allowed = {
        "schema_version", "name", "document_types", "any_of", "actions",
        "period_strategy", "automatic_archive", "example_document_ids",
    }
    _exact_keys(value, allowed, "regra")
    if type(value.get("schema_version")) is not int or value.get("schema_version") != 1:
        raise RuleValidationError("schema_version deve ser 1")
    name = _string(value.get("name"), "name", 120)
    if not name.strip():
        raise RuleValidationError("Informe um nome para a regra")

    document_types = value.get("document_types")
    if not isinstance(document_types, list) or not document_types:
        raise RuleValidationError("Selecione ao menos um tipo documental")
    if len(document_types) > len(DOCUMENT_TYPES) or any(
        not isinstance(item, str) or item not in DOCUMENT_TYPES for item in document_types
    ):
        raise RuleValidationError("A regra contém um tipo documental inválido")
    if len(set(document_types)) != len(document_types):
        raise RuleValidationError("Tipos documentais repetidos")

    groups = value.get("any_of")
    if not isinstance(groups, list) or not groups or len(groups) > 10:
        raise RuleValidationError("Use de 1 a 10 grupos alternativos")
    normalized_groups: list[dict[str, Any]] = []
    for index, group in enumerate(groups, start=1):
        if not isinstance(group, dict):
            raise RuleValidationError(f"Grupo {index} inválido")
        _exact_keys(group, {"all_of"}, f"grupo {index}")
        conditions = group.get("all_of")
        if not isinstance(conditions, list) or not conditions or len(conditions) > 10:
            raise RuleValidationError(f"O grupo {index} deve ter de 1 a 10 condições")
        normalized_groups.append(
            {"all_of": [_validate_condition(item, index) for item in conditions]}
        )

    actions = value.get("actions")
    if not isinstance(actions, dict):
        raise RuleValidationError("actions deve indicar uma conta ou assunto")
    if set(actions) - {"account_id", "subject_id", "document_category"} or "document_category" not in actions:
        raise RuleValidationError("actions contém chaves inválidas")
    account_id = actions.get("account_id")
    subject_id = actions.get("subject_id")
    if bool(account_id) == bool(subject_id):
        raise RuleValidationError("actions deve indicar exatamente uma conta ou um assunto")
    target_id = account_id if account_id else subject_id
    if not _is_uuid(target_id):
        raise RuleValidationError("O destino deve ser um ID válido")
    category = actions.get("document_category")
    if category not in DOCUMENT_CATEGORIES:
        raise RuleValidationError("Categoria documental inválida")
    if account_id and category != "Contas":
        raise RuleValidationError("Conta recorrente só pode usar a categoria Contas")
    if subject_id and category == "Contas":
        raise RuleValidationError("Assunto não pode usar a categoria Contas")

    strategy = value.get("period_strategy")
    if not isinstance(strategy, dict):
        raise RuleValidationError("Defina como o período será lido")
    _exact_keys(strategy, {"kind", "field"}, "period_strategy")
    field = strategy.get("field")
    if strategy.get("kind") != "explicit_field" or field not in {"competence", "organization_period", "issued_on"}:
        raise RuleValidationError("A estratégia de período não é compatível com a V1")
    if account_id and field != "competence":
        raise RuleValidationError("Conta recorrente exige o campo de competência")
    if subject_id and field == "competence":
        raise RuleValidationError("Assunto avulso exige período de emissão")

    if value.get("automatic_archive") is not False:
        raise RuleValidationError("Arquivamento automático está desativado nesta versão")
    examples = value.get("example_document_ids")
    if not isinstance(examples, list) or not examples or len(examples) > 20:
        raise RuleValidationError("Selecione de 1 a 20 documentos de exemplo")
    if any(not _is_uuid(item) for item in examples) or len(set(examples)) != len(examples):
        raise RuleValidationError("Os documentos de exemplo devem ter IDs únicos e válidos")

    return {
        "schema_version": 1,
        "name": name.strip(),
        "document_types": list(document_types),
        "any_of": normalized_groups,
        "actions": {
            **({"account_id": account_id} if account_id else {"subject_id": subject_id}),
            "document_category": category,
        },
        "period_strategy": {"kind": "explicit_field", "field": field},
        "automatic_archive": False,
        "example_document_ids": list(examples),
    }


def _validate_condition(value: Any, group_index: int) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise RuleValidationError(f"Condição inválida no grupo {group_index}")
    if set(value) - _ALLOWED_CONDITION_KEYS:
        raise RuleValidationError(f"Condição contém campos extras não permitidos no grupo {group_index}")
    field = value.get("field")
    op = value.get("op")
    if field not in FIELD_TYPES:
        raise RuleValidationError(f"Campo não permitido: {field}")
    if op not in {"eq", "in", "contains", "exists"}:
        raise RuleValidationError("Operador não permitido")
    if op == "exists":
        _exact_keys(value, {"field", "op"}, "condição exists")
        return {"field": field, "op": op}
    if op == "in":
        _exact_keys(value, {"field", "op", "values"}, "condição in")
        values = value.get("values")
        if not isinstance(values, list) or not values or len(values) > 20:
            raise RuleValidationError("in aceita de 1 a 20 valores")
        normalized_values = [_string(item, "values", 200) for item in values]
        if any(not item.strip() for item in normalized_values):
            raise RuleValidationError("Os valores da condição não podem estar vazios")
        return {"field": field, "op": op, "values": normalized_values}
    _exact_keys(value, {"field", "op", "value"}, "condição")
    if op == "contains" and field not in _TEXT_CONTAINS_FIELDS:
        raise RuleValidationError("contains só é permitido para nome do emissor ou beneficiário")
    expected = _string(value.get("value"), "value", 200)
    if not expected.strip():
        raise RuleValidationError("O valor da condição não pode estar vazio")
    return {"field": field, "op": op, "value": expected}


def evaluate_rule(rule: dict[str, Any], fields: dict[str, Any], document_type: str) -> Evaluation:
    """Avalia AND/OR com true/false/unknown e conserva evidência por condição."""
    if document_type == "unknown":
        type_state: Truth = "unknown"
    else:
        type_state = "true" if document_type in rule["document_types"] else "false"
    groups: list[dict[str, Any]] = []
    for group in rule["any_of"]:
        evaluated = [_evaluate_condition(condition, fields) for condition in group["all_of"]]
        state = _and([item["state"] for item in evaluated])
        groups.append({"state": state, "conditions": evaluated})
    groups_state = _or([item["state"] for item in groups])
    overall = _and([type_state, groups_state])
    return Evaluation(overall, tuple(groups))


def is_strong_identity_group(group: dict[str, Any]) -> bool:
    conditions = group.get("all_of", group.get("conditions", []))
    identifying = [
        item for item in conditions
        if item["op"] in {"eq", "in"} and item.get("state", "true") == "true"
    ]
    fields = {item["field"] for item in identifying}
    if "fiscal.access_key" in fields:
        return True
    issuer = bool(fields & {"issuer.tax_id", "issuer.name", "beneficiary.tax_id", "beneficiary.name"})
    relation = bool(fields & {"installation_id", "contract_id", "customer_id"})
    return issuer and relation


def _evaluate_condition(condition: dict[str, Any], fields: dict[str, Any]) -> dict[str, Any]:
    key = condition["field"]
    observed = fields.get(key)
    if isinstance(observed, dict):
        actual = observed.get("value")
        evidence = observed.get("evidence")
        method = observed.get("method")
    else:
        actual, evidence, method = observed, None, None
    present = isinstance(actual, str) and bool(actual.strip())
    if condition["op"] == "exists":
        state: Truth = "true" if present else "false"
    elif not present:
        state = "unknown"
    else:
        normalized_actual = normalize_field_value(key, actual)
        if condition["op"] == "eq":
            state = "true" if normalized_actual == normalize_field_value(key, condition["value"]) else "false"
        elif condition["op"] == "in":
            wanted = {normalize_field_value(key, item) for item in condition["values"]}
            state = "true" if normalized_actual in wanted else "false"
        else:
            state = "true" if normalize_field_value(key, condition["value"]) in normalized_actual else "false"
    return {
        "field": key,
        "op": condition["op"],
        "state": state,
        "expected": condition.get("value", condition.get("values")),
        "actual": actual if isinstance(actual, str) else None,
        "evidence": evidence,
        "method": method,
        "strong_identity_field": key in _IDENTITY_FIELDS and state == "true" and condition["op"] in {"eq", "in"},
    }


def normalize_field_value(field: str, value: str) -> str:
    value = unicodedata.normalize("NFKC", value).strip()
    kind = FIELD_TYPES.get(field)
    if kind == "text":
        decomposed = unicodedata.normalize("NFKD", value.casefold())
        return " ".join("".join(ch for ch in decomposed if not unicodedata.combining(ch)).split())
    if kind == "identifier":
        return "".join(ch for ch in value.upper() if ch.isalnum())
    if kind == "money":
        text = value.replace("R$", "").replace(" ", "")
        if "," in text:
            text = text.replace(".", "").replace(",", ".")
        try:
            decimal = Decimal(text)
        except InvalidOperation:
            return value.casefold()
        return f"{decimal.quantize(Decimal('0.01')):.2f}" if decimal.is_finite() else value.casefold()
    if kind in {"period", "date"}:
        match = re.match(r"^(20\d{2})[-/.](\d{1,2})(?:[-/.](\d{1,2}))?$", value)
        if match:
            year, month, day = match.groups()
            return f"{year}-{int(month):02d}" + (f"-{int(day):02d}" if day else "")
    return value.casefold()


def _and(values: list[Truth]) -> Truth:
    if "false" in values:
        return "false"
    if "unknown" in values:
        return "unknown"
    return "true"


def _or(values: list[Truth]) -> Truth:
    if "true" in values:
        return "true"
    if "unknown" in values:
        return "unknown"
    return "false"


def _exact_keys(value: dict[str, Any], expected: set[str], label: str) -> None:
    if set(value) != expected:
        missing = expected - set(value)
        detail = "campos ausentes" if missing else "campos extras"
        raise RuleValidationError(f"{label}: {detail} não são permitidos")


def _string(value: Any, label: str, limit: int) -> str:
    if not isinstance(value, str) or len(value) > limit:
        raise RuleValidationError(f"{label} deve ser texto de até {limit} caracteres")
    return value


def _is_uuid(value: Any) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[1-8][0-9a-fA-F]{3}-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}",
        value,
    ))


__all__ = [
    "DOCUMENT_CATEGORIES", "DOCUMENT_TYPES", "Evaluation", "FIELD_TYPES",
    "RuleValidationError", "canonical_json", "content_hash", "evaluate_rule",
    "is_strong_identity_group", "normalize_field_value", "validate_rule",
]
