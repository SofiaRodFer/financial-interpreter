from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from financial_interpreter.modules.finance.normalization import parse_date, parse_money


class CSVImportError(RuntimeError):
    """Erro estrutural ao ler um CSV de instituição financeira."""


@dataclass(frozen=True)
class CSVParseResult:
    records: list[dict[str, Any]]
    issues: list[dict[str, Any]]
    document_id: str


def _header_key(value: str) -> str:
    text = unicodedata.normalize("NFKD", value or "")
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = re.sub(r"[^a-zA-Z0-9]+", "_", text.casefold())
    return text.strip("_")


def _decode(content: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise CSVImportError("Não foi possível identificar a codificação do CSV")


def _detect_dialect(text: str) -> csv.Dialect:
    try:
        return csv.Sniffer().sniff(text[:8192], delimiters=",;\t|")
    except csv.Error:
        return csv.excel


def _first_field(headers: Mapping[str, str], aliases: tuple[str, ...]) -> str | None:
    normalized = {_header_key(key): key for key in headers}
    for alias in aliases:
        if _header_key(alias) in normalized:
            return normalized[_header_key(alias)]
    return None


def _value(row: Mapping[str, Any], field: str | None) -> str:
    return str(row.get(field, "") or "").strip() if field else ""


def _direction(value: str) -> str:
    normalized = _header_key(value)
    if normalized in {"debit", "debito", "saida", "outflow", "expense", "despesa", "d"}:
        return "debit"
    if normalized in {
        "credit",
        "credito",
        "entrada",
        "inflow",
        "income",
        "receita",
        "c",
    }:
        return "credit"
    return ""


def parse_csv_text(
    text: str,
    *,
    source_name: str = "transacoes.csv",
    document_id: str | None = None,
    account_id: str | None = None,
) -> CSVParseResult:
    if not text.strip():
        raise CSVImportError("O CSV está vazio")
    reader = csv.DictReader(io.StringIO(text), dialect=_detect_dialect(text))
    if not reader.fieldnames:
        raise CSVImportError("O CSV não possui cabeçalho")
    headers = {str(header): str(header) for header in reader.fieldnames if header}
    date_field = _first_field(
        headers,
        (
            "date",
            "data",
            "data da transação",
            "transaction_date",
            "occurred_on",
            "posted_at",
        ),
    )
    description_field = _first_field(
        headers,
        (
            "description",
            "descricao",
            "descrição",
            "historico",
            "histórico",
            "memo",
            "name",
            "nome",
            "estabelecimento",
        ),
    )
    amount_field = _first_field(
        headers,
        ("amount", "valor", "value", "valor da transação", "transaction_amount"),
    )
    debit_field = _first_field(
        headers, ("debit", "debito", "débito", "saida", "saída", "withdrawal")
    )
    credit_field = _first_field(
        headers, ("credit", "credito", "crédito", "entrada", "deposit", "income")
    )
    direction_field = _first_field(
        headers, ("direction", "direcao", "direção", "type", "tipo", "nature")
    )
    account_field = _first_field(
        headers,
        (
            "account_id",
            "account",
            "conta",
            "conta ou cartão",
            "cartao",
            "cartão",
            "card",
        ),
    )
    currency_field = _first_field(headers, ("currency", "moeda"))
    external_id_field = _first_field(
        headers,
        ("external_id", "transaction_id", "id", "identificador", "codigo", "código"),
    )
    category_field = _first_field(
        headers, ("category", "categoria", "categoria pluggy")
    )
    status_field = _first_field(headers, ("status", "situacao", "situação"))
    if (
        not date_field
        or not description_field
        or not (amount_field or debit_field or credit_field)
    ):
        raise CSVImportError(
            "O CSV precisa conter colunas de data, descrição e valor "
            "(ou débito/crédito)"
        )

    default_account = account_id or f"csv:{Path(source_name).stem}"
    stable_document_id = (
        document_id or f"csv:{hashlib.sha256(text.encode('utf-8')).hexdigest()}"
    )
    records: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    occurrences: dict[str, int] = {}
    for row_number, row in enumerate(reader, start=2):
        try:
            date_text = _value(row, date_field)
            occurred_on = parse_date(date_text)
            description = _value(row, description_field)
            if not description:
                raise ValueError("descrição vazia")
            direction = _direction(_value(row, direction_field))
            if amount_field:
                amount = parse_money(_value(row, amount_field))
                if direction == "debit":
                    amount = -abs(amount)
                elif direction == "credit":
                    amount = abs(amount)
            else:
                debit_text = _value(row, debit_field)
                credit_text = _value(row, credit_field)
                if debit_text:
                    amount = -abs(parse_money(debit_text))
                    direction = "debit"
                elif credit_text:
                    amount = abs(parse_money(credit_text))
                    direction = "credit"
                else:
                    raise ValueError("valor vazio")
            if not direction:
                direction = "debit" if amount < 0 else "credit"
            account = _value(row, account_field) or default_account
            canonical = "|".join(
                (
                    occurred_on.isoformat(),
                    description.casefold(),
                    f"{amount:.2f}",
                    account,
                )
            )
            occurrence = occurrences.get(canonical, 0)
            occurrences[canonical] = occurrence + 1
            external_id = _value(row, external_id_field)
            if not external_id:
                external_id = hashlib.sha256(
                    f"{canonical}|{occurrence}".encode()
                ).hexdigest()
            records.append(
                {
                    "external_id": external_id,
                    "account_id": account,
                    "date": occurred_on.isoformat(),
                    "description": description,
                    "amount": str(amount),
                    "direction": direction,
                    "currency": _value(row, currency_field) or "BRL",
                    "category": _value(row, category_field) or None,
                    "status": _value(row, status_field) or "posted",
                    "kind": "expense" if amount < 0 else "income",
                    "raw": {
                        "source_name": source_name,
                        "document_id": stable_document_id,
                        "row": row_number,
                        "original": dict(row),
                    },
                }
            )
        except (TypeError, ValueError, ArithmeticError) as exc:
            issues.append({"row": row_number, "message": str(exc), "raw": dict(row)})
    return CSVParseResult(
        records=records, issues=issues, document_id=stable_document_id
    )


def parse_csv(
    path: str | Path,
    *,
    account_id: str | None = None,
    source_name: str | None = None,
    document_id: str | None = None,
) -> CSVParseResult:
    source_path = Path(path)
    if not source_path.exists():
        raise CSVImportError(f"CSV não encontrado: {source_path}")
    content = source_path.read_bytes()
    return parse_csv_bytes(
        content,
        source_name=source_name or source_path.name,
        document_id=document_id or f"csv:{hashlib.sha256(content).hexdigest()}",
        account_id=account_id,
    )


def parse_csv_bytes(
    content: bytes,
    *,
    source_name: str = "transacoes.csv",
    document_id: str | None = None,
    account_id: str | None = None,
) -> CSVParseResult:
    return parse_csv_text(
        _decode(content),
        source_name=source_name,
        document_id=document_id or f"csv:{hashlib.sha256(content).hexdigest()}",
        account_id=account_id,
    )


def dumps_result(result: CSVParseResult) -> str:
    return json.dumps(
        {
            "document_id": result.document_id,
            "records": result.records,
            "issues": result.issues,
        },
        ensure_ascii=False,
        indent=2,
        default=str,
    )
