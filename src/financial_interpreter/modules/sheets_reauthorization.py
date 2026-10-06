from __future__ import annotations

from typing import Any, Protocol


class GoogleSheetsOAuthClient(Protocol):
    def reauthorize(self) -> None: ...

    def test_connection(self) -> dict[str, Any]: ...


class GoogleSheetsNotConfigured(LookupError):
    pass


class GoogleSheetsReauthorizationFailed(RuntimeError):
    pass


class GoogleSheetsReauthorizationService:
    """Reauthorizes the Sheets adapter and verifies access to its spreadsheet."""

    def reauthorize(self, client: GoogleSheetsOAuthClient | None) -> dict[str, Any]:
        if client is None:
            raise GoogleSheetsNotConfigured("Google Sheets ainda não está configurado")
        try:
            client.reauthorize()
            metadata = client.test_connection()
        except Exception as exc:
            raise GoogleSheetsReauthorizationFailed(str(exc)) from exc
        return {
            "status": "reauthorized",
            "spreadsheet": metadata.get("properties", {}).get("title"),
        }
