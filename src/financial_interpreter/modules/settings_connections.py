from __future__ import annotations

from typing import Any, Protocol


class GoogleConnectionChecker(Protocol):
    def test_connection(self) -> dict[str, Any]: ...


class PluggyConnectionChecker(Protocol):
    async def test_connection(self) -> dict[str, str]: ...


class InvalidConnectionSelection(ValueError):
    pass


class SettingsConnectionTestService:
    """Checks configured financial integrations for the settings screen."""

    async def test(
        self,
        service: str,
        *,
        google: GoogleConnectionChecker | None,
        pluggy: Any | None,
    ) -> dict[str, Any]:
        if service not in {"all", "google", "pluggy"}:
            raise InvalidConnectionSelection(service)

        results: list[dict[str, Any]] = []
        if service in {"all", "google"}:
            results.append(self._test_google(google))
        if service in {"all", "pluggy"}:
            results.append(await self._test_pluggy(pluggy))
        return {
            "status": "ok" if all(item["status"] != "error" for item in results) else "error",
            "items": results,
        }

    @staticmethod
    def _test_google(google: GoogleConnectionChecker | None) -> dict[str, Any]:
        if google is None:
            return {
                "service": "google",
                "status": "not_configured",
                "message": "Google Sheets não configurado",
            }
        try:
            metadata = google.test_connection()
            title = metadata.get("properties", {}).get("title", "sem título")
            return {
                "service": "google",
                "status": "ok",
                "message": f"Planilha acessível: {title}",
            }
        except Exception as exc:
            return {"service": "google", "status": "error", "message": str(exc)}

    @staticmethod
    async def _test_pluggy(pluggy: Any | None) -> dict[str, Any]:
        if pluggy is None:
            return {
                "service": "pluggy",
                "status": "not_configured",
                "message": "Pluggy não configurado",
            }
        if not hasattr(pluggy, "test_connection"):
            return {"service": "pluggy", "status": "ok", "message": "Fonte Pluggy configurada"}
        try:
            return {"service": "pluggy", **(await pluggy.test_connection())}
        except Exception as exc:
            return {"service": "pluggy", "status": "error", "message": str(exc)}
