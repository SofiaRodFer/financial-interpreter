"""Applies durable Pluggy transaction events through existing finance services."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from typing import Any, Protocol
from uuid import UUID

from .pluggy_webhook_worker import (
    PermanentPluggyWebhookError,
    PluggyWebhookExecutionContext,
    RetryablePluggyWebhookError,
)
from .pluggy_webhooks import PluggyWebhookEvent
from .transaction_source_presence import TransactionSourcePresenceService
from .transaction_sync import TransactionSyncService

_EXTERNAL_ID_PREFIX = "pluggy-api:"


class IncrementalPluggyConnector(Protocol):
    async def fetch_transactions_by_ids(
        self,
        *,
        item_id: str,
        account_id: str,
        transaction_ids: list[str] | tuple[str, ...],
    ) -> list[dict[str, Any]]: ...

    async def fetch_transactions_created_since(
        self,
        *,
        item_id: str,
        account_id: str,
        created_at_from: str,
    ) -> list[dict[str, Any]]: ...


class PluggyWebhookProcessor:
    """Re-fetches current provider state; webhook content never replaces it."""

    def __init__(
        self,
        connector: IncrementalPluggyConnector,
        sync_service: TransactionSyncService,
        source_presence_service: TransactionSourcePresenceService,
        *,
        allowed_item_ids: Iterable[str],
    ) -> None:
        self.connector = connector
        self.sync_service = sync_service
        self.source_presence_service = source_presence_service
        self.allowed_item_ids = frozenset(
            str(UUID(item_id.strip())) for item_id in allowed_item_ids if item_id.strip()
        )

    def __call__(
        self,
        event: PluggyWebhookEvent,
        context: PluggyWebhookExecutionContext,
    ) -> None:
        asyncio.run(self.process(event, context))

    async def process(
        self,
        event: PluggyWebhookEvent,
        context: PluggyWebhookExecutionContext,
    ) -> None:
        item_id, account_id = self._validated_scope(event)

        if event.event_type == "transactions/created":
            if not event.created_at_from:
                raise PermanentPluggyWebhookError("created_timestamp_missing")
            records = await self.connector.fetch_transactions_created_since(
                item_id=item_id,
                account_id=account_id,
                created_at_from=event.created_at_from,
            )
            self._validate_records(records, account_id)
            context.assert_lease()
            self.sync_service.apply_incremental_api_records(records)
            return

        if event.event_type not in {
            "transactions/updated",
            "transactions/deleted",
        }:
            raise PermanentPluggyWebhookError("unsupported_event_type")
        if not event.transaction_ids:
            raise PermanentPluggyWebhookError("transaction_ids_missing")

        records = await self.connector.fetch_transactions_by_ids(
            item_id=item_id,
            account_id=account_id,
            transaction_ids=event.transaction_ids,
        )
        self._validate_records(records, account_id)
        present_ids = self._provider_ids(records)
        requested_ids = set(event.transaction_ids)
        if event.event_type == "transactions/updated":
            if requested_ids - present_ids:
                raise RetryablePluggyWebhookError("updated_event_ids_not_returned")
            context.assert_lease()
            self.sync_service.apply_incremental_api_records(records)
            return

        context.assert_lease()
        self.source_presence_service.apply_pluggy_deletion_event(
            event.transaction_ids,
            currently_present_ids=present_ids,
            event_id=event.event_id,
        )

    def _validated_scope(self, event: PluggyWebhookEvent) -> tuple[str, str]:
        item_id = event.item_id
        account_id = event.account_id
        if not item_id or not account_id:
            raise PermanentPluggyWebhookError("item_or_account_missing")
        try:
            normalized_item_id = str(UUID(item_id))
            normalized_account_id = str(UUID(account_id))
        except ValueError as exc:
            raise PermanentPluggyWebhookError("item_or_account_invalid") from exc
        if normalized_item_id not in self.allowed_item_ids:
            raise PermanentPluggyWebhookError("item_not_allowlisted")
        return normalized_item_id, normalized_account_id

    @staticmethod
    def _validate_records(records: list[dict[str, Any]], account_id: str) -> None:
        for record in records:
            if record.get("source") != "pluggy_api":
                raise PermanentPluggyWebhookError("provider_record_source_mismatch")
            if str(record.get("account_id") or "") != account_id:
                raise PermanentPluggyWebhookError("provider_record_account_mismatch")

    @staticmethod
    def _provider_ids(records: list[dict[str, Any]]) -> set[str]:
        result: set[str] = set()
        for record in records:
            external_id = str(record.get("external_id") or "")
            if not external_id.startswith(_EXTERNAL_ID_PREFIX):
                raise PermanentPluggyWebhookError("provider_record_id_missing")
            raw_id = external_id.removeprefix(_EXTERNAL_ID_PREFIX)
            try:
                result.add(str(UUID(raw_id)))
            except ValueError as exc:
                raise PermanentPluggyWebhookError("provider_record_id_invalid") from exc
        return result
