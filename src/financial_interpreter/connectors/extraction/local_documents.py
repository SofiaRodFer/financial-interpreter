"""Leitura local conservadora para os formatos documentais já aceitos."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from pypdf import PdfReader

from . import macos_vision
from .ocr import OCRProvider, OCRRecognitionError, OCRUnavailable

EXTRACTOR_ID = "local_document_reader"
EXTRACTOR_VERSION = "3"
MAX_PDF_PAGES = 200
MAX_TEXT_CHARS = 300_000
MIN_NATIVE_PAGE_TEXT = 20
_MONTHS = {
    "janeiro": "01",
    "fevereiro": "02",
    "marco": "03",
    "março": "03",
    "abril": "04",
    "maio": "05",
    "junho": "06",
    "julho": "07",
    "agosto": "08",
    "setembro": "09",
    "outubro": "10",
    "novembro": "11",
    "dezembro": "12",
}


@dataclass(frozen=True)
class ExtractionResult:
    status: str
    fields: tuple[dict[str, object], ...]
    error_code: str | None = None
    source_text: str = ""

    def as_json(self) -> str:
        return json.dumps(
            {"schema_version": 1, "fields": self.fields, "error_code": self.error_code},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )


@dataclass(frozen=True)
class _PageText:
    number: int
    text: str
    method: str
    confidence: float | None = None


def extract_local_document(path: str | Path, detected_mime: str) -> ExtractionResult:
    """Lê texto embutido, XML fiscal e OCR opcional local no macOS."""
    return extract_document_with_ocr(path, detected_mime, macos_vision)


def extract_document_with_ocr(
    path: str | Path,
    detected_mime: str,
    ocr_provider: OCRProvider,
) -> ExtractionResult:
    """Executa os parsers compartilhados com um engine OCR injetado."""
    source = Path(path)
    if detected_mime == "application/pdf":
        return _extract_pdf(source, ocr_provider)
    if detected_mime == "application/xml":
        return _extract_xml(source)
    if detected_mime in {"image/png", "image/jpeg"}:
        return _extract_image(source, ocr_provider)
    return ExtractionResult("unsupported", (), "format_not_supported")


def _field(
    key: str,
    raw: str,
    normalized: str,
    evidence: str,
    *,
    method: str,
    quality: str = "ambiguous",
    validation_flags: tuple[str, ...] = (),
) -> dict[str, object]:
    return {
        "field_key": key,
        "raw_value": raw[:500],
        "normalized_value": normalized[:500],
        "method": method,
        "extractor_id": EXTRACTOR_ID,
        "extractor_version": EXTRACTOR_VERSION,
        "evidence": evidence[:500],
        "validation_flags": list(validation_flags),
        "quality": quality,
    }


def _extract_pdf(path: Path, ocr_provider: OCRProvider) -> ExtractionResult:
    try:
        reader = PdfReader(str(path), strict=False)
        if reader.is_encrypted:
            return ExtractionResult("needs_password", (), "pdf_password_required")
        if len(reader.pages) > MAX_PDF_PAGES:
            return ExtractionResult("failed", (), "pdf_page_limit_exceeded")
        pages: dict[int, _PageText] = {}
        needs_ocr: list[int] = []
        remaining = MAX_TEXT_CHARS
        for page_number, page in enumerate(reader.pages, start=1):
            text = (page.extract_text() or "")[:remaining]
            remaining -= len(text)
            if text.strip():
                pages[page_number] = _PageText(page_number, text, "native_pdf")
            if len(text.strip()) < MIN_NATIVE_PAGE_TEXT:
                needs_ocr.append(page_number)
            if remaining <= 0:
                break
    except Exception:  # noqa: BLE001 - parsers falhos não podem interromper o upload.
        return ExtractionResult("failed", (), "pdf_read_failed")

    ocr_error: str | None = None
    if needs_ocr and remaining > 0:
        try:
            recognized_pages = ocr_provider.recognize_pdf_pages(path, needs_ocr)
        except OCRUnavailable:
            recognized_pages = {}
            ocr_error = "local_ocr_not_configured"
        except OCRRecognitionError:
            recognized_pages = {}
            ocr_error = "local_ocr_failed"
        for page_number, recognized in recognized_pages.items():
            if recognized.text.strip():
                pages[page_number] = _PageText(
                    page_number,
                    recognized.text[:MAX_TEXT_CHARS],
                    recognized.method,
                    recognized.confidence,
                )
        if len(recognized_pages) < len(needs_ocr) and ocr_error is None:
            ocr_error = "local_ocr_partial"
        elif any(not page.text.strip() for page in recognized_pages.values()):
            ocr_error = "local_ocr_no_text"

    page_text: list[_PageText] = []
    remaining = MAX_TEXT_CHARS
    for page in sorted(pages.values(), key=lambda page: page.number):
        if remaining <= 0:
            break
        clipped = page.text[:remaining]
        page_text.append(_PageText(page.number, clipped, page.method, page.confidence))
        remaining -= len(clipped)
    full_text = "\n".join(page.text for page in page_text)
    if len(full_text.strip()) < 20:
        if ocr_error == "local_ocr_not_configured":
            return ExtractionResult("unsupported", (), ocr_error)
        if ocr_error == "local_ocr_no_text":
            return ExtractionResult("unsupported", (), ocr_error)
        if ocr_error in {"local_ocr_failed", "local_ocr_partial"}:
            return ExtractionResult("failed", (), ocr_error)
        return ExtractionResult("unsupported", (), "pdf_text_not_found_ocr_required")

    fields = _candidates_from_text(page_text)
    return ExtractionResult("succeeded", tuple(fields), ocr_error, full_text)


def _extract_image(path: Path, ocr_provider: OCRProvider) -> ExtractionResult:
    try:
        page = ocr_provider.recognize_image(path)
    except OCRUnavailable:
        return ExtractionResult("unsupported", (), "local_ocr_not_configured")
    except OCRRecognitionError:
        return ExtractionResult("failed", (), "local_ocr_failed")
    if len(page.text.strip()) < MIN_NATIVE_PAGE_TEXT:
        return ExtractionResult("unsupported", (), "local_ocr_no_text")
    fields = _candidates_from_text(
        [_PageText(page.page_number, page.text, page.method, page.confidence)]
    )
    return ExtractionResult(
        "succeeded", tuple(fields), source_text=page.text[:MAX_TEXT_CHARS]
    )


def _page_evidence(page: _PageText, detail: str) -> str:
    engine_labels = {
        "macos_vision": "OCR local macOS",
        "tesseract_ocr": "OCR local Tesseract",
    }
    engine_label = engine_labels.get(page.method)
    if engine_label and page.confidence is not None:
        confidence = round(page.confidence * 100)
        return (
            f"Página {page.number}: {engine_label} ({confidence}% confiança): {detail}"
        )
    if engine_label:
        return f"Página {page.number}: {engine_label}: {detail}"
    return f"Página {page.number}: {detail}"


def _candidates_from_text(page_text: list[_PageText]) -> list[dict[str, object]]:
    fields: list[dict[str, object]] = []
    normalized_pages = [(page, page.text, page.text.casefold()) for page in page_text]
    for page, text, lowered in normalized_pages:
        if any(
            marker in lowered for marker in ("nota fiscal eletrônica", "danfe", "nf-e")
        ):
            fields.append(
                _field(
                    "document_type",
                    "NF-e / DANFE",
                    "nfe",
                    _page_evidence(page, "identificação de NF-e/DANFE"),
                    method=page.method,
                )
            )
            fields.append(
                _field(
                    "category",
                    "Nota fiscal",
                    "Notas fiscais",
                    _page_evidence(page, "tipo documental identificado"),
                    method=page.method,
                )
            )
            break
        if any(
            marker in lowered
            for marker in (
                "comprovante de pagamento",
                "pagamento realizado",
                "pagamento efetuado",
            )
        ):
            fields.append(
                _field(
                    "document_type",
                    "Comprovante de pagamento",
                    "payment_receipt",
                    _page_evidence(page, "texto de comprovante de pagamento"),
                    method=page.method,
                )
            )
            fields.append(
                _field(
                    "category",
                    "Comprovante",
                    "Contas",
                    _page_evidence(page, "tipo documental identificado"),
                    method=page.method,
                )
            )
            break
        if any(
            marker in lowered
            for marker in ("boleto bancário", "linha digitável", "código de barras")
        ):
            fields.append(
                _field(
                    "document_type",
                    "Boleto",
                    "bank_slip",
                    _page_evidence(page, "linha digitável/código de barras"),
                    method=page.method,
                )
            )
            fields.append(
                _field(
                    "category",
                    "Conta",
                    "Contas",
                    _page_evidence(page, "tipo documental identificado"),
                    method=page.method,
                )
            )
            break
        if any(
            marker in lowered
            for marker in (
                "fatura",
                "conta de energia",
                "conta de água",
                "valor total a pagar",
            )
        ):
            fields.append(
                _field(
                    "document_type",
                    "Fatura/conta",
                    "bill",
                    _page_evidence(page, "texto de fatura/conta"),
                    method=page.method,
                )
            )
            fields.append(
                _field(
                    "category",
                    "Conta",
                    "Contas",
                    _page_evidence(page, "tipo documental identificado"),
                    method=page.method,
                )
            )
            break

    for page, text, _lowered in normalized_pages:
        for line in text.splitlines():
            match = re.search(
                r"(?i)\b(?:compet[eê]ncia|refer[eê]ncia|m[eê]s\s*(?:de\s*)?refer[eê]ncia)\b\s*[:\-]?\s*([^\n]{1,60})",
                line,
            )
            if match:
                raw = match.group(1).strip(" \t:.-")
                period = _normalize_period(raw)
                if period:
                    fields.append(
                        _field(
                            "competence",
                            raw,
                            period,
                            _page_evidence(page, line.strip()[:220]),
                            method=page.method,
                        )
                    )
                    break
        if any(item["field_key"] == "competence" for item in fields):
            break

    amount_labels = re.compile(
        r"(?i)\b(total\s+(?:a\s+pagar|da\s+nota|pago|da\s+fatura)|valor\s+(?:total|pago|da\s+fatura))\b\s*[:\-]?\s*(?:R\$\s*)?([0-9][0-9.]*,[0-9]{2}|[0-9]+\.[0-9]{2})"
    )
    for page, text, _lowered in normalized_pages:
        match = amount_labels.search(text)
        if match:
            raw = match.group(2)
            decimal_value = raw.replace(".", "") if "," in raw else raw
            decimal_value = decimal_value.replace(",", ".")
            fields.append(
                _field(
                    "amount",
                    raw,
                    decimal_value,
                    _page_evidence(page, match.group(0)[:220]),
                    method=page.method,
                    validation_flags=("brl_label_context",),
                )
            )
            break

    issuer_pattern = re.compile(
        r"(?im)^\s*(?:benefici[aá]rio|concession[aá]ria|emitente|prestador)\s*:\s*(.{2,100})$"
    )
    for page, text, _lowered in normalized_pages:
        match = issuer_pattern.search(text)
        if match:
            issuer = match.group(1).strip()
            fields.append(
                _field(
                    "issuer.name",
                    issuer,
                    issuer,
                    _page_evidence(page, match.group(0).strip()[:220]),
                    method=page.method,
                )
            )
            break
    return fields


def _normalize_period(value: str) -> str | None:
    text = value.strip().casefold()
    month_year = re.search(r"\b(0?[1-9]|1[0-2])\s*[/.-]\s*(20\d{2})\b", text)
    if month_year:
        return f"{month_year.group(2)}-{int(month_year.group(1)):02d}"
    year_month = re.search(r"\b(20\d{2})\s*[/.-]\s*(0?[1-9]|1[0-2])\b", text)
    if year_month:
        return f"{year_month.group(1)}-{int(year_month.group(2)):02d}"
    for month_name, month_number in _MONTHS.items():
        match = re.search(
            rf"\b{re.escape(month_name)}\s*(?:/| de |[- ])?\s*(20\d{{2}})\b", text
        )
        if match:
            return f"{match.group(1)}-{month_number}"
    return None


def _local_name(element: ET.Element) -> str:
    return element.tag.rsplit("}", 1)[-1]


def _first_text(root: ET.Element, names: set[str]) -> tuple[str, str] | None:
    for element in root.iter():
        if _local_name(element) in names and element.text and element.text.strip():
            return element.text.strip(), _local_name(element)
    return None


def _extract_xml(path: Path) -> ExtractionResult:
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError, ValueError):
        return ExtractionResult("failed", (), "xml_parse_failed")

    names = {_local_name(element) for element in root.iter()}
    if not ({"infNFe", "NFe"} & names):
        return ExtractionResult("unsupported", (), "xml_fiscal_profile_not_recognized")

    fields: list[dict[str, object]] = [
        _field(
            "document_type",
            "NF-e XML",
            "nfe",
            "XML: elemento infNFe",
            method="xml",
            quality="validated",
        ),
        _field(
            "category",
            "Nota fiscal",
            "Notas fiscais",
            "XML fiscal NF-e",
            method="xml",
            quality="validated",
        ),
    ]
    emitter = next(
        (element for element in root.iter() if _local_name(element) == "emit"), None
    )
    if emitter is not None:
        issuer = _first_text(emitter, {"xNome"})
        if issuer:
            fields.append(
                _field(
                    "issuer.name", issuer[0], issuer[0], "XML: emit/xNome", method="xml"
                )
            )
        tax_id = _first_text(emitter, {"CNPJ", "CPF"})
        if tax_id:
            fields.append(
                _field(
                    "issuer.tax_id",
                    tax_id[0],
                    tax_id[0].strip().upper(),
                    f"XML: emit/{tax_id[1]}",
                    method="xml",
                    validation_flags=("tax_id_checksum_not_verified",),
                )
            )
    amount = _first_text(root, {"vNF"})
    if amount:
        try:
            decimal_amount = Decimal(amount[0])
            if (
                decimal_amount.is_finite()
                and decimal_amount >= 0
                and decimal_amount.as_tuple().exponent >= -2
            ):
                normalized_amount = f"{decimal_amount.quantize(Decimal('0.01')):.2f}"
            else:
                normalized_amount = ""
        except InvalidOperation:
            normalized_amount = ""
        if normalized_amount:
            fields.append(
                _field(
                    "amount",
                    amount[0],
                    normalized_amount,
                    "XML: total/ICMSTot/vNF",
                    method="xml",
                    validation_flags=("currency_from_nfe_profile",),
                )
            )
    issue_date = _first_text(root, {"dhEmi", "dEmi"})
    if issue_date:
        date_value = issue_date[0][:10]
        try:
            parsed_date = date.fromisoformat(date_value)
        except ValueError:
            parsed_date = None
        if parsed_date is not None:
            fields.append(
                _field(
                    "issued_on",
                    issue_date[0],
                    date_value,
                    f"XML: ide/{issue_date[1]}",
                    method="xml",
                    quality="validated",
                )
            )
            fields.append(
                _field(
                    "organization_period",
                    date_value[:7],
                    date_value[:7],
                    f"XML: ide/{issue_date[1]}",
                    method="xml",
                    quality="validated",
                )
            )
    access_key = next(
        (
            element.attrib.get("Id", "")
            for element in root.iter()
            if _local_name(element) == "infNFe" and element.attrib.get("Id")
        ),
        None,
    )
    if access_key:
        value = access_key.removeprefix("NFe")
        fields.append(
            _field(
                "fiscal.access_key",
                value,
                value,
                "XML: infNFe/@Id",
                method="xml",
                quality="validated",
            )
        )
    return ExtractionResult("succeeded", tuple(fields))


def suggested_values(
    result: ExtractionResult,
) -> tuple[dict[str, object], dict[str, object]]:
    """Projeta candidatos na revisão sem marcá-los como confirmados."""
    values: dict[str, object] = {
        "document_type": "unknown",
        "category": "Outros",
        "target_name": "",
        "target_id": "",
        "competence": "",
        "organization_period": "",
        "amount": "",
        "confirmed": False,
    }
    origins: dict[str, object] = {}
    field_map = {
        "document_type": "document_type",
        "category": "category",
        "issuer.name": "target_name",
        "competence": "competence",
        "organization_period": "organization_period",
        "amount": "amount",
    }
    for candidate in result.fields:
        target = field_map.get(str(candidate.get("field_key")))
        if target is None or values.get(target) not in {None, "", "unknown", "Outros"}:
            continue
        values[target] = candidate.get("normalized_value", "")
        origins[target] = {
            "method": candidate.get("method"),
            "extractor_id": candidate.get("extractor_id"),
            "extractor_version": candidate.get("extractor_version"),
            "quality": candidate.get("quality"),
            "evidence": candidate.get("evidence"),
            "confirmed": False,
        }
    values["extraction_state"] = result.status
    values["extraction_error"] = result.error_code
    return values, origins


__all__ = [
    "EXTRACTOR_ID",
    "EXTRACTOR_VERSION",
    "ExtractionResult",
    "extract_document_with_ocr",
    "extract_local_document",
    "suggested_values",
]
