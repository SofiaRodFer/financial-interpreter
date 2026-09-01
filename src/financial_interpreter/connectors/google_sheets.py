from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable

from ..domain import Transaction
from ..secrets import SecretStore


class GoogleSheetsError(RuntimeError):
    pass


DEFAULT_DATABASE_HEADERS = [
    "id",
    "source",
    "account_id",
    "date",
    "description",
    "category",
    "kind",
    "amount",
    "currency",
    "status",
    "source_key",
    "parent_id",
]


@dataclass(frozen=True)
class GoogleSheetsConfig:
    spreadsheet_id: str
    credentials_file: Path
    token_key: str = "google-sheets-token"
    worksheet: str = "database"
    headers: tuple[str, ...] = tuple(DEFAULT_DATABASE_HEADERS)


class GoogleSheetsClient:
    """Cliente de escrita idempotente para a aba database."""

    scopes = ["https://www.googleapis.com/auth/spreadsheets"]

    def __init__(self, secrets: SecretStore, config: GoogleSheetsConfig) -> None:
        self.secrets = secrets
        self.config = config
        self._service: Any | None = None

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

    def ensure_database_sheet(self) -> str:
        metadata = (
            self.service.spreadsheets()
            .get(spreadsheetId=self.config.spreadsheet_id, fields="sheets.properties")
            .execute()
        )
        titles = {
            sheet["properties"]["title"] for sheet in metadata.get("sheets", [])
        }
        if self.config.worksheet not in titles:
            (
                self.service.spreadsheets()
                .batchUpdate(
                    spreadsheetId=self.config.spreadsheet_id,
                    body={"requests": [{"addSheet": {"properties": {"title": self.config.worksheet}}}]},
                )
                .execute()
            )
        return self.config.worksheet

    def sync_transactions(self, transactions: Iterable[Transaction]) -> dict[str, int]:
        worksheet = self.ensure_database_sheet()
        if "id" not in self.config.headers:
            raise GoogleSheetsError("A configuração da aba database precisa conter a coluna id")
        range_name = f"'{worksheet}'!A:Z"
        result = (
            self.service.spreadsheets()
            .values()
            .get(spreadsheetId=self.config.spreadsheet_id, range=range_name)
            .execute()
        )
        rows = result.get("values", [])
        headers = list(self.config.headers)
        if not rows:
            (
                self.service.spreadsheets()
                .values()
                .update(
                    spreadsheetId=self.config.spreadsheet_id,
                    range=f"'{worksheet}'!A1",
                    valueInputOption="RAW",
                    body={"values": [headers]},
                )
                .execute()
            )
            rows = [headers]
        elif rows[0] != headers:
            raise GoogleSheetsError(
                "O cabeçalho da aba database não corresponde à configuração atual; "
                "nenhuma alteração foi feita"
            )

        id_index = headers.index("id")
        existing = {
            row[id_index]: row_number
            for row_number, row in enumerate(rows[1:], start=2)
            if len(row) > id_index and row[id_index]
        }
        new_rows: list[list[Any]] = []
        updates: list[tuple[int, list[Any]]] = []
        for transaction in transactions:
            row = self._to_row(transaction, headers)
            if transaction.id in existing:
                updates.append((existing[transaction.id], row))
            else:
                new_rows.append(row)

        for row_number, row in updates:
            self.service.spreadsheets().values().update(
                spreadsheetId=self.config.spreadsheet_id,
                range=f"'{worksheet}'!A{row_number}",
                valueInputOption="RAW",
                body={"values": [row]},
            ).execute()
        if new_rows:
            self.service.spreadsheets().values().append(
                spreadsheetId=self.config.spreadsheet_id,
                range=f"'{worksheet}'!A1",
                valueInputOption="RAW",
                insertDataOption="INSERT_ROWS",
                body={"values": new_rows},
            ).execute()
        return {"inserted": len(new_rows), "updated": len(updates)}

    @staticmethod
    def _to_row(transaction: Transaction, headers: list[str]) -> list[Any]:
        values = {
            "id": transaction.id,
            "source": transaction.source,
            "account_id": transaction.account_id,
            "date": transaction.occurred_on.isoformat(),
            "description": transaction.description,
            "category": transaction.category or "",
            "kind": transaction.kind,
            "amount": float(Decimal(transaction.amount)),
            "currency": transaction.currency,
            "status": transaction.status,
            "source_key": transaction.source_key,
            "parent_id": transaction.parent_id or "",
        }
        return [values.get(header, "") for header in headers]
