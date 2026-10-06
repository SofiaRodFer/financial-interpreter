from __future__ import annotations

import hashlib
import hmac
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, Protocol
from uuid import UUID

MAX_WEBHOOK_BODY_BYTES = 64 * 1024
MAX_WEBHOOK_TRANSACTION_IDS = 2_000
_EVENT_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,200}$")
_EVENT_TYPE_PATTERN = re.compile(r"^[A-Za-z0-9_./-]{1,120}$")

PluggyWebhookStatus = Literal[
    "pending", "processing", "retry", "processed", "ignored", "dead"
]


class PluggyWebhookError(ValueError):
    """Evento recebido não respeita o contrato local permitido."""


class PluggyWebhookConfigurationError(RuntimeError):
    """O segredo receptor não foi configurado no runtime."""


class PluggyWebhookAuthenticationError(PermissionError):
    """O segredo do cabeçalho do webhook está ausente ou incorreto."""


class PluggyWebhookConflict(RuntimeError):
    """Uma identidade de evento existente foi reutilizada com outro payload."""


class PluggyWebhookLeaseLost(RuntimeError):
    """O worker já não possui a lease da tentativa vigente."""


@dataclass(frozen=True)
class PluggyWebhookCommand:
    event_id: str
    event_type: str
    item_id: str | None = None
    account_id: str | None = None
    created_at_from: str | None = None
    transaction_ids: tuple[str, ...] = ()
    ignored: bool = False

    @property
    def payload_hash(self) -> str:
        canonical = {
            "event_id": self.event_id,
            "event_type": self.event_type,
            "item_id": self.item_id,
            "account_id": self.account_id,
            "created_at_from": self.created_at_from,
            "transaction_ids": self.transaction_ids,
            "ignored": self.ignored,
        }
        payload = json.dumps(
            canonical,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()


@dataclass(frozen=True)
class PluggyWebhookEvent:
    id: str
    application_id: str
    event_id: str
    event_type: str
    payload_hash: str
    item_id: str | None
    account_id: str | None
    created_at_from: str | None
    transaction_ids: tuple[str, ...]
    status: PluggyWebhookStatus
    attempts: int
    available_at: datetime
    lease_owner: str | None
    lease_expires_at: datetime | None
    received_at: datetime
    processed_at: datetime | None
    last_error: str | None


@dataclass(frozen=True)
class PluggyWebhookReceipt:
    event: PluggyWebhookEvent
    inserted: bool


class PluggyWebhookInboxRepository(Protocol):
    def accept(
        self,
        application_id: str,
        command: PluggyWebhookCommand,
        *,
        now: datetime | None = None,
    ) -> PluggyWebhookReceipt: ...


class PluggyWebhookParser:
    """Parses only the small, allowlisted subset needed by the finance worker."""

    _SUPPORTED_TYPES = frozenset(
        {
            "transactions/created",
            "transactions/updated",
            "transactions/deleted",
        }
    )

    def parse(self, body: bytes) -> PluggyWebhookCommand:
        if not isinstance(body, bytes):
            raise PluggyWebhookError("O corpo do webhook deve ser bytes")
        if len(body) > MAX_WEBHOOK_BODY_BYTES:
            raise PluggyWebhookError("O corpo do webhook ultrapassa o limite permitido")
        try:
            payload = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise PluggyWebhookError("O corpo do webhook não contém JSON válido") from exc
        if not isinstance(payload, dict):
            raise PluggyWebhookError("O payload do webhook deve ser um objeto JSON")

        event_id = payload.get("eventId")
        event_type = payload.get("event")
        if not isinstance(event_id, str) or not _EVENT_ID_PATTERN.fullmatch(event_id):
            raise PluggyWebhookError("O evento não contém eventId válido")
        if not isinstance(event_type, str) or not _EVENT_TYPE_PATTERN.fullmatch(event_type):
            raise PluggyWebhookError("O evento não contém tipo válido")

        if event_type not in self._SUPPORTED_TYPES:
            return PluggyWebhookCommand(
                event_id=event_id,
                event_type=event_type,
                ignored=True,
            )

        item_id = self._uuid_field(payload, "itemId")
        account_id = self._uuid_field(payload, "accountId")
        if event_type == "transactions/created":
            created_at_from = self._created_at_from(
                payload.get("transactionsCreatedAtFrom")
            )
            return PluggyWebhookCommand(
                event_id=event_id,
                event_type=event_type,
                item_id=item_id,
                account_id=account_id,
                created_at_from=created_at_from,
            )

        transaction_ids = self._transaction_ids(payload.get("transactionIds"))
        if not transaction_ids:
            raise PluggyWebhookError("O evento não contém IDs de transação")
        return PluggyWebhookCommand(
            event_id=event_id,
            event_type=event_type,
            item_id=item_id,
            account_id=account_id,
            transaction_ids=transaction_ids,
        )

    @staticmethod
    def _uuid_field(payload: dict[str, object], field: str) -> str:
        value = payload.get(field)
        if not isinstance(value, str):
            raise PluggyWebhookError(f"O evento não contém {field} válido")
        try:
            return str(UUID(value))
        except (ValueError, AttributeError) as exc:
            raise PluggyWebhookError(f"O evento não contém {field} válido") from exc

    @staticmethod
    def _transaction_ids(value: object) -> tuple[str, ...]:
        if not isinstance(value, list):
            raise PluggyWebhookError("transactionIds deve ser uma lista")
        if len(value) > MAX_WEBHOOK_TRANSACTION_IDS:
            raise PluggyWebhookError("O evento contém IDs demais")
        unique: dict[str, None] = {}
        for item in value:
            if not isinstance(item, str):
                raise PluggyWebhookError("transactionIds contém um ID inválido")
            try:
                unique[str(UUID(item))] = None
            except (ValueError, AttributeError) as exc:
                raise PluggyWebhookError("transactionIds contém um ID inválido") from exc
        return tuple(unique)

    @staticmethod
    def _created_at_from(value: object) -> str:
        if not isinstance(value, str):
            raise PluggyWebhookError("transactionsCreatedAtFrom é obrigatório")
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise PluggyWebhookError("transactionsCreatedAtFrom é inválido") from exc
        if parsed.tzinfo is None:
            raise PluggyWebhookError("transactionsCreatedAtFrom precisa informar fuso horário")
        return parsed.astimezone(UTC).isoformat(timespec="milliseconds").replace(
            "+00:00", "Z"
        )


class PluggyWebhookInboxService:
    """Authenticates a delivery and durably accepts its minimal typed event."""

    def __init__(
        self,
        repository: PluggyWebhookInboxRepository,
        *,
        parser: PluggyWebhookParser | None = None,
        allowed_item_ids: Iterable[str] = (),
    ) -> None:
        self.repository = repository
        self.parser = parser or PluggyWebhookParser()
        self.allowed_item_ids = frozenset(
            str(UUID(item_id.strip())) for item_id in allowed_item_ids if item_id.strip()
        )

    def receive(
        self,
        body: bytes,
        *,
        supplied_secret: str | None,
        expected_secret: str | None,
        application_id: str,
        now: datetime | None = None,
    ) -> PluggyWebhookReceipt:
        if expected_secret is None or not expected_secret.strip():
            raise PluggyWebhookConfigurationError("O segredo receptor não está configurado")
        if supplied_secret is None or not hmac.compare_digest(
            supplied_secret.encode("utf-8"), expected_secret.encode("utf-8")
        ):
            raise PluggyWebhookAuthenticationError("Cabeçalho de webhook inválido")

        command = self.parser.parse(body)
        if command.item_id is not None and command.item_id not in self.allowed_item_ids:
            raise PluggyWebhookError("O Item do evento não está configurado")
        return self.repository.accept(application_id, command, now=now)
