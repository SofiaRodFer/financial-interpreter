from __future__ import annotations

import hashlib
import re
from datetime import date
from pathlib import Path
from typing import Any

from .normalization import parse_date, parse_money


class BradescoPDFError(RuntimeError):
    pass


class BradescoPDFParser:
    """Extrai lançamentos da seção de transações das faturas Bradesco Cartões."""

    line_pattern = re.compile(
        r"^\s*(?P<day>\d{2}/\d{2}(?:/\d{2,4})?)\s+"
        r"(?P<description>.+?)\s+"
        r"(?P<amount>\(?-?\s*R?\$?\s*[\d.]+,\d{2}\)?)\s*$"
    )

    def __init__(self, account_id: str = "bradesco-card") -> None:
        self.account_id = account_id

    def parse(
        self,
        path: str | Path,
        *,
        year: int | None = None,
        source_name: str | None = None,
        document_id: str | None = None,
        password: str | None = None,
    ) -> list[dict[str, Any]]:
        try:
            from pypdf import PdfReader
        except ImportError as exc:
            raise BradescoPDFError("A dependência pypdf não está instalada") from exc

        source_path = Path(path)
        if not source_path.exists():
            raise BradescoPDFError(f"PDF não encontrado: {source_path}")
        document_name = source_name or source_path.name
        stable_source_name = document_id or document_name
        inferred_year = year or self._year_from_filename(document_name) or date.today().year
        reader = PdfReader(str(source_path))
        if reader.is_encrypted:
            if not password:
                raise BradescoPDFError("Este PDF está protegido por senha. Informe a senha da fatura para processá-lo.")
            try:
                decrypted = reader.decrypt(password)
            except Exception as exc:
                raise BradescoPDFError("Não foi possível desbloquear este PDF com a senha informada.") from exc
            if not decrypted:
                raise BradescoPDFError("A senha informada para este PDF está incorreta.")
        records: list[dict[str, Any]] = []
        for page_number, page in enumerate(reader.pages, start=1):
            text = page.extract_text() or ""
            records.extend(
                self.parse_text(
                    text,
                    source_name=stable_source_name,
                    page_number=page_number,
                    year=inferred_year,
                )
            )
        return records

    def parse_text(
        self,
        text: str,
        *,
        source_name: str,
        page_number: int,
        year: int,
    ) -> list[dict[str, Any]]:
        if "Data Descrição Valor" not in text:
            return []
        section = text.split("Nacionais em Reais", 1)[-1]
        section = section.split("Lançamentos Total", 1)[0]
        records: list[dict[str, Any]] = []
        for line_number, line in enumerate(section.splitlines(), start=1):
            match = self.line_pattern.match(line)
            if not match:
                continue
            raw_day = match.group("day")
            date_value = raw_day if raw_day.count("/") == 2 else f"{raw_day}/{year}"
            occurred_on = parse_date(date_value)
            raw_amount = match.group("amount")
            amount = parse_money(raw_amount)
            if amount > 0:
                amount = -amount
            external_id = hashlib.sha256(
                f"{source_name}|{page_number}|{line_number}|{line}".encode("utf-8")
            ).hexdigest()
            records.append(
                {
                    "external_id": external_id,
                    "account_id": self.account_id,
                    "date": occurred_on.isoformat(),
                    "description": match.group("description").strip(),
                    "amount": str(amount),
                    "direction": "debit" if amount < 0 else "credit",
                    "kind": "expense" if amount < 0 else "income",
                    "raw": {
                        "source_name": source_name,
                        "page": page_number,
                        "line": line,
                    },
                }
            )
        return records

    @staticmethod
    def _year_from_filename(filename: str) -> int | None:
        years = re.findall(r"(?:19|20)\d{2}", filename)
        return int(years[-1]) if years else None
