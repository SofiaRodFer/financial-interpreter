from __future__ import annotations

from collections.abc import Iterable

from .ports import TransactionSourcePresenceRepository


class TransactionSourcePresenceService:
    """Applies verified Pluggy absence while keeping provider state reversible."""

    def __init__(self, repository: TransactionSourcePresenceRepository) -> None:
        self.repository = repository

    def apply_pluggy_deletion_event(
        self,
        external_ids: Iterable[str],
        *,
        currently_present_ids: Iterable[str],
        event_id: str,
    ) -> int:
        if not event_id.strip():
            raise ValueError("Informe o ID do evento de exclusão")
        candidates = self._pluggy_external_ids(external_ids)
        currently_present = self._pluggy_external_ids(currently_present_ids)
        confirmed_missing = candidates - currently_present
        return self.repository.mark_pluggy_transactions_deleted(
            sorted(confirmed_missing),
            event_id.strip(),
        )

    @staticmethod
    def _pluggy_external_ids(values: Iterable[str]) -> set[str]:
        prefix = "pluggy-api:"
        return {
            value if value.startswith(prefix) else f"{prefix}{value}"
            for item in values
            if (value := str(item).strip())
        }
