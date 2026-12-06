from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from threading import Lock
from typing import Any, ClassVar

from financial_interpreter.connectors.sheet_history import (
    HistoryParseResult,
    WorksheetGrid,
    parse_grid,
)
from financial_interpreter.infrastructure.keychain import SecretStore
from financial_interpreter.modules.finance.domain import Transaction
from financial_interpreter.modules.finance.investment_activity import classify_investment_activity


class GoogleSheetsError(RuntimeError):
    pass


INVESTMENT_FLOW_HEADER = "categoria_fluxo_investimento"
PERIOD_WORKSHEET = "Períodos"
MONTH_BOUNDARY = re.compile(r"'Períodos'!\$?([E-P])\$?([45])(?!\d)")


DEFAULT_DATABASE_HEADERS = [
    "id",
    "source_key",
    "external_id",
    "data",
    "timestamp_original",
    "data_compra",
    "descricao",
    "valor",
    "moeda",
    "direcao",
    "conta_id",
    "conta_nome",
    "fonte",
    "tipo",
    "status",
    "desconsiderada",
    "categoria_despesa",
    "categoria_transacao",
    "subcategoria_transacao",
    "origem_classificacao",
    "categoria_pluggy",
    "categoria_pluggy_id",
    "metodo_pagamento",
    "tipo_operacao",
    "estabelecimento",
    "parcela",
    "total_parcelas",
    "transacao_pai",
    "exportado_em",
    "atualizado_em",
    INVESTMENT_FLOW_HEADER,
]


def _investment_flow_category(transaction: Transaction) -> str:
    activity = classify_investment_activity(transaction)
    return activity.category if activity and activity.kind != "proceeds" else ""


def _exportable(transaction: Transaction, headers: Iterable[str]) -> bool:
    return transaction.exportable or (
        INVESTMENT_FLOW_HEADER in headers and bool(_investment_flow_category(transaction))
    )


@dataclass(frozen=True)
class GoogleSheetsConfig:
    spreadsheet_id: str
    credentials_file: Path
    token_key: str = "google-sheets-token"
    worksheet: str = "Transacoes"
    headers: tuple[str, ...] = tuple(DEFAULT_DATABASE_HEADERS)
    summary_worksheet: str = "Listas de itens"


class GoogleSheetsClient:
    """Cliente de leitura/escrita idempotente para uma planilha Google."""

    scopes: ClassVar[list[str]] = ["https://www.googleapis.com/auth/spreadsheets"]

    def __init__(self, secrets: SecretStore, config: GoogleSheetsConfig) -> None:
        self.secrets = secrets
        self.config = config
        self._service: Any | None = None
        self._sync_lock = Lock()

    @staticmethod
    def _execute(request: Any, *, attempts: int = 3) -> Any:
        """Executa uma chamada Google com retry apenas para falhas transitórias."""
        for attempt in range(attempts):
            try:
                return request.execute()
            except Exception as exc:
                response = getattr(exc, "resp", None)
                status = getattr(response, "status", None)
                retryable = isinstance(exc, (TimeoutError, ConnectionError)) or status in {
                    429,
                    500,
                    502,
                    503,
                    504,
                }
                if not retryable or attempt == attempts - 1:
                    raise
                time.sleep(0.2 * (2**attempt))
        raise AssertionError("A execução do Google Sheets terminou sem resultado")

    def _authorize(self) -> Any:
        try:
            from google.auth.transport.requests import Request
            from google.oauth2.credentials import Credentials
            from google_auth_oauthlib.flow import InstalledAppFlow
            from googleapiclient.discovery import build
        except ImportError as exc:
            raise GoogleSheetsError(
                "Dependências do Google Sheets não estão instaladas"
            ) from exc

        credentials = None
        serialized = self.secrets.get(self.config.token_key)
        if serialized:
            credentials = Credentials.from_authorized_user_info(
                json.loads(serialized), self.scopes
            )
        if credentials and credentials.expired and credentials.refresh_token:
            credentials.refresh(Request())
        if not credentials or not credentials.valid:
            if not self.config.credentials_file.exists():
                raise GoogleSheetsError(
                    f"Arquivo OAuth não encontrado: {self.config.credentials_file}"
                )
            flow = InstalledAppFlow.from_client_secrets_file(
                str(self.config.credentials_file), self.scopes
            )
            credentials = flow.run_local_server(port=0)
        self.secrets.set(self.config.token_key, credentials.to_json())
        return build("sheets", "v4", credentials=credentials)

    @property
    def service(self) -> Any:
        if self._service is None:
            self._service = self._authorize()
        return self._service

    def test_connection(self) -> dict[str, Any]:
        return self._execute(
            self.service.spreadsheets().get(
                spreadsheetId=self.config.spreadsheet_id,
                fields="spreadsheetId,properties.title,sheets.properties",
            )
        )

    def reauthorize(self) -> None:
        self.secrets.delete(self.config.token_key)
        self._service = None

    def read_worksheet_grid(self, worksheet: str) -> WorksheetGrid:
        """Lê valores, fórmulas e valores efetivos de uma aba."""
        response = self._execute(
            self.service.spreadsheets()
            .get(
                spreadsheetId=self.config.spreadsheet_id,
                ranges=[worksheet],
                includeGridData=True,
                fields=(
                    "sheets(properties(sheetId,title),data(startRow,startColumn,"
                    "rowData(values(userEnteredValue,effectiveValue,formattedValue))))"
                ),
            )
        )
        sheets = response.get("sheets", [])
        sheet = next(
            (item for item in sheets if item.get("properties", {}).get("title") == worksheet),
            None,
        )
        if sheet is None:
            raise GoogleSheetsError(f"A aba {worksheet!r} não foi encontrada")
        properties = sheet.get("properties", {})
        cells: dict[tuple[int, int], tuple[Any, str | None]] = {}
        max_row = 0
        max_column = 0
        for grid_data in sheet.get("data", []):
            start_row = int(grid_data.get("startRow", 0))
            start_column = int(grid_data.get("startColumn", 0))
            for row_offset, row_data in enumerate(grid_data.get("rowData", [])):
                for column_offset, cell in enumerate(row_data.get("values", [])):
                    row_index = start_row + row_offset
                    column_index = start_column + column_offset
                    user_value = cell.get("userEnteredValue", {})
                    effective = cell.get("effectiveValue", {})
                    formula = user_value.get("formulaValue")
                    value = self._cell_value(user_value, effective, cell.get("formattedValue"))
                    if value is not None or formula:
                        cells[(row_index, column_index)] = (value, formula)
                        max_row = max(max_row, row_index + 1)
                        max_column = max(max_column, column_index + 1)
        values = [[None for _ in range(max_column)] for _ in range(max_row)]
        formulas = [[None for _ in range(max_column)] for _ in range(max_row)]
        for (row_index, column_index), (value, formula) in cells.items():
            values[row_index][column_index] = value
            formulas[row_index][column_index] = formula
        return WorksheetGrid(
            name=str(properties.get("title") or worksheet),
            values=values,
            formulas=formulas,
            sheet_id=str(properties.get("sheetId") or ""),
        )

    def read_history(
        self,
        *,
        worksheet: str,
        year: int,
        source_document_id: str | None = None,
    ) -> HistoryParseResult:
        grid = self.read_worksheet_grid(worksheet)
        return parse_grid(
            grid,
            source_document_id=source_document_id or self.config.spreadsheet_id,
            year=year,
        )

    @staticmethod
    def _cell_value(
        user_value: Mapping[str, Any],
        effective_value: Mapping[str, Any],
        formatted_value: str | None,
    ) -> Any:
        if "formulaValue" in user_value:
            return effective_value.get("numberValue", formatted_value)
        for key in ("numberValue", "stringValue", "boolValue", "errorValue"):
            if key in user_value:
                return user_value[key]
        for key in ("numberValue", "stringValue", "boolValue"):
            if key in effective_value:
                return effective_value[key]
        return formatted_value

    def _read_values(self, worksheet: str, cells: str = "") -> list[list[Any]]:
        result = self._execute(
            self.service.spreadsheets()
            .values()
            .get(
                spreadsheetId=self.config.spreadsheet_id,
                range=f"{self._a1_sheet(worksheet)}!{cells}" if cells else self._a1_sheet(worksheet),
                valueRenderOption="UNFORMATTED_VALUE",
                dateTimeRenderOption="SERIAL_NUMBER",
            )
        )
        return result.get("values", [])

    @staticmethod
    def _a1_sheet(worksheet: str) -> str:
        return "'" + worksheet.replace("'", "''") + "'"

    def _worksheet_ids(self) -> dict[str, int]:
        metadata = self._execute(
            self.service.spreadsheets()
            .get(spreadsheetId=self.config.spreadsheet_id, fields="sheets.properties")
        )
        return {
            sheet["properties"]["title"]: sheet["properties"]["sheetId"]
            for sheet in metadata.get("sheets", [])
        }

    def _plan_transactions(
        self,
        rows: list[list[Any]],
        transactions: tuple[Transaction, ...],
    ) -> tuple[
        list[str],
        list[list[Any]],
        list[tuple[int, list[Any]]],
        int,
        bool,
        dict[str, list[str]],
    ]:
        if "id" not in self.config.headers:
            raise GoogleSheetsError("A configuração da aba database precisa conter a coluna id")
        was_empty = not rows
        headers = list(self.config.headers)
        if was_empty:
            rows = [headers]
        else:
            existing_headers = list(rows[0])
            if "id" not in existing_headers:
                raise GoogleSheetsError(
                    "A aba Transacoes existente precisa conter a coluna id; nenhuma alteração foi feita"
                )
            headers = existing_headers + [
                header for header in headers if header not in existing_headers
            ]
        id_index = headers.index("id")
        source_key_index = headers.index("source_key") if "source_key" in headers else None
        existing_by_id = {
            row[id_index]: row_number
            for row_number, row in enumerate(rows[1:], start=2)
            if len(row) > id_index and row[id_index]
        }
        existing_by_source_key = {
            row[source_key_index]: row_number
            for row_number, row in enumerate(rows[1:], start=2)
            if source_key_index is not None
            and len(row) > source_key_index
            and row[source_key_index]
        }
        new_rows: list[list[Any]] = []
        updates: list[tuple[int, list[Any]]] = []
        unchanged = 0
        changes = {"inserted": [], "updated": [], "unchanged": []}
        for transaction in transactions:
            row = self._to_row(transaction, headers)
            row_number = existing_by_id.get(transaction.id)
            if row_number is None:
                row_number = existing_by_source_key.get(transaction.source_key)
            if row_number is not None:
                existing_row = rows[row_number - 1] if row_number - 1 < len(rows) else []
                if existing_row + [""] * (len(headers) - len(existing_row)) == row:
                    unchanged += 1
                    changes["unchanged"].append(transaction.id)
                else:
                    updates.append((row_number, row))
                    changes["updated"].append(transaction.id)
            elif _exportable(transaction, headers):
                new_rows.append(row)
                changes["inserted"].append(transaction.id)
        return (
            headers,
            new_rows,
            updates,
            unchanged,
            was_empty or headers != list(rows[0]),
            changes,
        )

    def sync_transactions(
        self,
        transactions: Iterable[Transaction],
        *,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        with self._sync_lock:
            return self._sync_transactions(tuple(transactions), dry_run=dry_run)

    def _sync_transactions(
        self, transactions: tuple[Transaction, ...], *, dry_run: bool,
    ) -> dict[str, Any]:
        worksheet = self.config.worksheet
        worksheet_ids = self._worksheet_ids() if transactions else {}
        sheet_id = worksheet_ids.get(worksheet)
        rows = self._read_values(worksheet) if sheet_id is not None else []
        headers, new_rows, updates, unchanged, header_changed, changes = self._plan_transactions(rows, transactions)
        synced_ids = {item_id for ids in changes.values() for item_id in ids}
        years = {
            item.occurred_on.year
            for item in transactions
            if item.id in synced_ids and _exportable(item, headers)
        }
        summaries = self._missing_summaries(worksheet_ids, years)
        sheets_to_create = [worksheet] if sheet_id is None and new_rows else []
        sheets_to_create.extend(summaries.values())

        if not dry_run:
            if new_rows or updates:
                if sheet_id is None:
                    sheet_id = self._add_worksheet(worksheet, len(headers))
                    worksheet_ids[worksheet] = sheet_id
                self._write_transactions(worksheet, sheet_id, headers, new_rows, updates, header_changed)
            if summaries:
                self._create_summaries(worksheet_ids, summaries)

        return {
            "inserted": len(new_rows),
            "updated": len(updates),
            "unchanged": unchanged,
            "failed": 0,
            "errors": [],
            "would_initialize": bool(new_rows and not rows),
            "sheets_to_create": sheets_to_create,
            "changes": changes,
        }

    def _missing_summaries(self, worksheet_ids: dict[str, int], years: set[int]) -> dict[int, str]:
        template = self.config.summary_worksheet
        candidates = {year: f"{template} {year}" for year in sorted(years)}
        candidates = {year: name for year, name in candidates.items() if name not in worksheet_ids}
        if not candidates or template not in worksheet_ids or PERIOD_WORKSHEET not in worksheet_ids:
            return {}
        values = self._read_values(PERIOD_WORKSHEET, "B2")
        source_year = str(values[0][0]) if values and values[0] else ""
        if not re.fullmatch(r"\d{4}", source_year):
            raise GoogleSheetsError("Preencha o ano em Períodos!B2 para gerar os resumos anuais")
        return {year: name for year, name in candidates.items() if year > int(source_year)}

    def _create_summaries(self, worksheet_ids: dict[str, int], summaries: dict[int, str]) -> None:
        template = self.config.summary_worksheet
        grid = self.read_worksheet_grid(template)
        next_id = max(worksheet_ids.values()) + 1
        for sheet_id, (year, name) in enumerate(summaries.items(), start=next_id):
            requests = self._summary_updates(grid, year, sheet_id)
            if not requests:
                raise GoogleSheetsError(f"A aba {template!r} não contém referências mensais a Períodos")
            self._execute(self.service.spreadsheets().batchUpdate(
                spreadsheetId=self.config.spreadsheet_id,
                body={"requests": [{"duplicateSheet": {
                    "sourceSheetId": worksheet_ids[template], "newSheetId": sheet_id, "newSheetName": name,
                }}, *requests]},
            ), attempts=1)

    @staticmethod
    def _summary_updates(grid: WorksheetGrid, year: int, sheet_id: int) -> list[dict[str, Any]]:
        def boundary(match: re.Match) -> str:
            month = ord(match[1]) - ord("E") + 1
            start = f"DATE({year};{month};1)"
            return start if match[2] == "4" else f"EOMONTH({start};0)"

        requests: list[dict[str, Any]] = []
        manual_month_values: list[dict[str, Any]] = []
        for row, (values, formulas) in enumerate(zip(grid.values, grid.formulas)):
            for col, (value, formula) in enumerate(zip(values, formulas)):
                cell = {"sheetId": sheet_id, "rowIndex": row, "columnIndex": col}
                if formula and (annual := MONTH_BOUNDARY.sub(boundary, formula)) != formula:
                    requests.append({"updateCells": {
                        "start": cell, "fields": "userEnteredValue",
                        "rows": [{"values": [{"userEnteredValue": {"formulaValue": annual}}]}],
                    }})
                elif not formula and row >= 4 and 4 <= col < 16 and type(value) in (float, int):
                    # Amounts entered by hand are actuals for the template year.
                    manual_month_values.append({"updateCells": {
                        "start": cell, "fields": "userEnteredValue", "rows": [{"values": [{}]}],
                    }})
        return requests + manual_month_values if requests else []

    def _add_worksheet(self, title: str, header_count: int) -> int:
        result = self._execute(self.service.spreadsheets().batchUpdate(
            spreadsheetId=self.config.spreadsheet_id,
            body={"requests": [{"addSheet": {"properties": {
                "title": title, "gridProperties": {"columnCount": max(26, header_count)},
            }}}]},
        ), attempts=1)
        return result["replies"][0]["addSheet"]["properties"]["sheetId"]

    def _write_transactions(
        self, worksheet: str, sheet_id: int, headers: list[str], new_rows: list[list[Any]],
        updates: list[tuple[int, list[Any]]], header_changed: bool,
    ) -> None:
        sheet = self._a1_sheet(worksheet)
        if header_changed:
            self._execute(
                self.service.spreadsheets()
                .values()
                .update(
                    spreadsheetId=self.config.spreadsheet_id,
                    range=f"{sheet}!A1:{self._column_name(len(headers))}1",
                    valueInputOption="RAW",
                    body={"values": [headers]},
                )
            )
        if updates:
            self._execute(
                self.service.spreadsheets()
                .values()
                .batchUpdate(
                    spreadsheetId=self.config.spreadsheet_id,
                    body={
                        "valueInputOption": "RAW",
                        "data": [
                            {"range": f"{sheet}!A{row_number}:{self._column_name(len(headers))}{row_number}",
                             "values": [row]}
                            for row_number, row in updates
                        ],
                    },
                )
            )
        if new_rows:
            self._execute(
                self.service.spreadsheets()
                .values()
                .append(
                    spreadsheetId=self.config.spreadsheet_id,
                    range=f"{sheet}!A1",
                    valueInputOption="RAW",
                    insertDataOption="INSERT_ROWS",
                    body={"values": new_rows},
                ), attempts=1,
            )
        if "data" in headers:
            column = headers.index("data")
            self._execute(self.service.spreadsheets().batchUpdate(
                spreadsheetId=self.config.spreadsheet_id,
                body={"requests": [{"repeatCell": {
                    "range": {"sheetId": sheet_id, "startRowIndex": 1,
                              "startColumnIndex": column, "endColumnIndex": column + 1},
                    "cell": {"userEnteredFormat": {"numberFormat": {
                        "type": "DATE", "pattern": "dd/mm/yyyy"}}},
                    "fields": "userEnteredFormat.numberFormat",
                }}]},
            ))

    def preview_transactions(self, transactions: Iterable[Transaction]) -> dict[str, Any]:
        return self.sync_transactions(transactions, dry_run=True)

    @staticmethod
    def _to_row(transaction: Transaction, headers: list[str]) -> list[Any]:
        values = {
            "id": transaction.id,
            "source_key": transaction.source_key,
            "external_id": transaction.external_id or "",
            "data": (transaction.occurred_on - date(1899, 12, 30)).days,
            "timestamp_original": transaction.occurred_at or "",
            "data_compra": transaction.purchase_date or "",
            "descricao": transaction.description,
            "valor": float(Decimal(transaction.amount)),
            "moeda": transaction.currency,
            "direcao": "crédito" if transaction.amount >= 0 else "débito",
            "conta_id": transaction.account_id,
            "conta_nome": transaction.raw.get("_account_alias") or transaction.account_id,
            "fonte": transaction.source,
            "tipo": transaction.kind,
            "status": "replaced" if transaction.superseded_by else transaction.status,
            "desconsiderada": "sim" if transaction.excluded else "não",
            "categoria_despesa": transaction.expense_category or "",
            "categoria_transacao": transaction.transaction_category or "",
            "subcategoria_transacao": transaction.transaction_subcategory or "",
            "origem_classificacao": transaction.classification_origin or "",
            "categoria_pluggy": transaction.source_category or "",
            "categoria_pluggy_id": transaction.source_category_id or "",
            "metodo_pagamento": transaction.payment_method or "",
            "tipo_operacao": transaction.operation_type or "",
            "estabelecimento": transaction.merchant_business_name or transaction.merchant_name or "",
            "parcela": transaction.installment_number or "",
            "total_parcelas": transaction.total_installments or "",
            "transacao_pai": transaction.parent_id or "",
            "exportado_em": transaction.exported_at or "",
            "atualizado_em": transaction.source_updated_at or "",
            INVESTMENT_FLOW_HEADER: _investment_flow_category(transaction),
            # Nomes legados continuam disponíveis se a aba já os possuir.
            "source": transaction.source,
            "account_id": transaction.account_id,
            "date": transaction.occurred_on.isoformat(),
            "description": transaction.description,
            "category": transaction.category or "",
            "kind": transaction.kind,
            "amount": float(Decimal(transaction.amount)),
            "currency": transaction.currency,
            "parent_id": transaction.parent_id or "",
        }
        return [values.get(header, "") for header in headers]

    @staticmethod
    def export_hash(transaction: Transaction) -> str:
        values = GoogleSheetsClient._to_row(
            transaction,
            [header for header in DEFAULT_DATABASE_HEADERS if header not in {"exportado_em", "atualizado_em"}],
        )
        if not values[-1]:
            # Preserve hashes of previously exported rows without an investment flow.
            values.pop()
        return hashlib.sha256(json.dumps(values, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()

    @staticmethod
    def _column_name(number: int) -> str:
        result = ""
        while number:
            number, remainder = divmod(number - 1, 26)
            result = chr(65 + remainder) + result
        return result
