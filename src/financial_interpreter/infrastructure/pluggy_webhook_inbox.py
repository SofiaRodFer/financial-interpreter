"""SQLite adapter for Pluggy's durable inbox in the financial database."""

from __future__ import annotations

import json
import math
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal
from uuid import uuid4

from ..modules.finance.pluggy_webhooks import (
    PluggyWebhookCommand,
    PluggyWebhookConflict,
    PluggyWebhookEvent,
    PluggyWebhookLeaseLost,
    PluggyWebhookReceipt,
    PluggyWebhookStatus,
)

_ERROR_CODE_PATTERN = re.compile(r"[^A-Za-z0-9_.:-]+")
_MAX_ERROR_CODE_LENGTH = 120


def _utc(value: datetime | None) -> datetime:
    result = value or datetime.now(UTC)
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("O horário do evento precisa de timezone")
    return result.astimezone(UTC)


def _timestamp(value: datetime) -> str:
    return _utc(value).isoformat(timespec="microseconds")


def _parse_timestamp(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value is not None else None


def _safe_error_code(value: str) -> str:
    safe = _ERROR_CODE_PATTERN.sub("_", value)[:_MAX_ERROR_CODE_LENGTH]
    return safe or "unknown_error"


@contextmanager
def _write_transaction(connection: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise


def _from_row(row: sqlite3.Row) -> PluggyWebhookEvent:
    transaction_ids = json.loads(row["transaction_ids_json"])
    if not isinstance(transaction_ids, list) or any(
        not isinstance(value, str) for value in transaction_ids
    ):
        raise RuntimeError("IDs persistidos na inbox Pluggy são inválidos")
    return PluggyWebhookEvent(
        id=str(row["id"]),
        application_id=str(row["application_id"]),
        event_id=str(row["event_id"]),
        event_type=str(row["event_type"]),
        payload_hash=str(row["payload_hash"]),
        item_id=row["item_id"],
        account_id=row["account_id"],
        created_at_from=row["created_at_from"],
        transaction_ids=tuple(transaction_ids),
        status=row["status"],
        attempts=int(row["attempts"]),
        available_at=datetime.fromisoformat(row["available_at"]),
        lease_owner=row["lease_owner"],
        lease_expires_at=_parse_timestamp(row["lease_expires_at"]),
        received_at=datetime.fromisoformat(row["received_at"]),
        processed_at=_parse_timestamp(row["processed_at"]),
        last_error=row["last_error"],
    )


class SQLitePluggyWebhookInbox:
    """Persists typed Pluggy events and fenced worker attempts in finance SQLite."""

    def __init__(self, database_path: str | Path) -> None:
        self.path = Path(database_path).expanduser().resolve()
        if not self.path.is_file():
            raise RuntimeError("Inicialize o banco financeiro antes da inbox Pluggy")
        with closing(self._connect()) as connection:
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
        if not {
            "pluggy_webhook_events",
            "pluggy_webhook_attempts",
        } <= tables:
            raise RuntimeError("O schema financeiro não contém a inbox Pluggy")

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    def accept(
        self,
        application_id: str,
        command: PluggyWebhookCommand,
        *,
        now: datetime | None = None,
    ) -> PluggyWebhookReceipt:
        application = application_id.strip()
        if not application or len(application) > 200:
            raise ValueError("application_id precisa ter de 1 a 200 caracteres")
        moment = _utc(now)
        received_at = _timestamp(moment)
        initial_status: Literal["pending", "ignored"] = (
            "ignored" if command.ignored else "pending"
        )
        processed_at = received_at if command.ignored else None
        with closing(self._connect()) as connection, _write_transaction(connection):
            cursor = connection.execute(
                """
                INSERT INTO pluggy_webhook_events(
                    id,provider,application_id,event_id,event_type,payload_hash,
                    item_id,account_id,created_at_from,transaction_ids_json,status,
                    attempts,available_at,received_at,processed_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(provider,application_id,event_id) DO NOTHING
                """,
                (
                    str(uuid4()),
                    "pluggy",
                    application,
                    command.event_id,
                    command.event_type,
                    command.payload_hash,
                    command.item_id,
                    command.account_id,
                    command.created_at_from,
                    json.dumps(command.transaction_ids, separators=(",", ":")),
                    initial_status,
                    0,
                    received_at,
                    received_at,
                    processed_at,
                ),
            )
            inserted = cursor.rowcount == 1
            row = connection.execute(
                """
                SELECT * FROM pluggy_webhook_events
                WHERE provider='pluggy' AND application_id=? AND event_id=?
                """,
                (application, command.event_id),
            ).fetchone()
            if row is None:
                raise RuntimeError("O evento Pluggy não foi persistido")
            event = _from_row(row)
            if not inserted and event.payload_hash != command.payload_hash:
                raise PluggyWebhookConflict(
                    "eventId existente recebeu um payload normalizado diferente"
                )
            return PluggyWebhookReceipt(event=event, inserted=inserted)

    def get(self, application_id: str, event_id: str) -> PluggyWebhookEvent | None:
        with closing(self._connect()) as connection:
            row = connection.execute(
                """
                SELECT * FROM pluggy_webhook_events
                WHERE provider='pluggy' AND application_id=? AND event_id=?
                """,
                (application_id, event_id),
            ).fetchone()
        return _from_row(row) if row is not None else None

    def claim(
        self,
        worker_id: str,
        *,
        now: datetime | None = None,
        lease_seconds: int = 60,
        max_attempts: int = 5,
    ) -> PluggyWebhookEvent | None:
        if not worker_id.strip() or len(worker_id) > 200:
            raise ValueError("worker_id precisa ter de 1 a 200 caracteres")
        if lease_seconds < 1 or lease_seconds > 3_600:
            raise ValueError("lease_seconds precisa estar entre 1 e 3600")
        if max_attempts < 1:
            raise ValueError("max_attempts precisa ser positivo")
        moment = _utc(now)
        now_text = _timestamp(moment)
        lease_until = _timestamp(moment + timedelta(seconds=lease_seconds))
        with closing(self._connect()) as connection, _write_transaction(connection):
            candidates = connection.execute(
                """
                SELECT * FROM pluggy_webhook_events
                WHERE (
                    status IN ('pending','retry') AND available_at <= ?
                ) OR (
                    status='processing' AND lease_expires_at IS NOT NULL
                    AND lease_expires_at <= ?
                )
                ORDER BY available_at,received_at,id
                LIMIT 50
                """,
                (now_text, now_text),
            ).fetchall()
            for row in candidates:
                current = _from_row(row)
                if current.attempts >= max_attempts:
                    if current.status == "processing":
                        self._finish_attempt(
                            connection,
                            current,
                            "lease_expired",
                            "lease_expired",
                            moment,
                        )
                    connection.execute(
                        """
                        UPDATE pluggy_webhook_events SET status='dead',
                            lease_owner=NULL,lease_expires_at=NULL,
                            last_error='attempts_exhausted'
                        WHERE id=? AND attempts=?
                        """,
                        (current.id, current.attempts),
                    )
                    continue
                if current.status == "processing":
                    self._finish_attempt(
                        connection,
                        current,
                        "lease_expired",
                        "lease_expired",
                        moment,
                    )
                cursor = connection.execute(
                    """
                    UPDATE pluggy_webhook_events SET status='processing',
                        attempts=attempts+1,lease_owner=?,lease_expires_at=?
                    WHERE id=? AND attempts=? AND (
                        (status IN ('pending','retry') AND available_at <= ?) OR
                        (status='processing' AND lease_expires_at IS NOT NULL
                            AND lease_expires_at <= ?)
                    )
                    """,
                    (
                        worker_id,
                        lease_until,
                        current.id,
                        current.attempts,
                        now_text,
                        now_text,
                    ),
                )
                if cursor.rowcount != 1:
                    continue
                attempt_number = current.attempts + 1
                connection.execute(
                    """
                    INSERT INTO pluggy_webhook_attempts(
                        id,event_row_id,attempt_no,worker_id,claimed_at,outcome
                    ) VALUES(?,?,?,?,?,'running')
                    """,
                    (
                        str(uuid4()),
                        current.id,
                        attempt_number,
                        worker_id,
                        now_text,
                    ),
                )
                claimed_row = connection.execute(
                    "SELECT * FROM pluggy_webhook_events WHERE id=?", (current.id,)
                ).fetchone()
                if claimed_row is None:
                    raise RuntimeError("Evento reivindicado desapareceu da inbox")
                return _from_row(claimed_row)
            return None

    def heartbeat(
        self,
        event: PluggyWebhookEvent,
        *,
        now: datetime | None = None,
        lease_seconds: int = 60,
    ) -> bool:
        if lease_seconds < 1 or lease_seconds > 3_600:
            raise ValueError("lease_seconds precisa estar entre 1 e 3600")
        if event.status != "processing" or event.lease_owner is None:
            return False
        moment = _utc(now)
        with closing(self._connect()) as connection, _write_transaction(connection):
            cursor = connection.execute(
                """
                UPDATE pluggy_webhook_events SET lease_expires_at=?
                WHERE id=? AND status='processing' AND lease_owner=? AND attempts=?
                    AND lease_expires_at > ?
                """,
                (
                    _timestamp(moment + timedelta(seconds=lease_seconds)),
                    event.id,
                    event.lease_owner,
                    event.attempts,
                    _timestamp(moment),
                ),
            )
            return cursor.rowcount == 1

    def complete(
        self,
        event: PluggyWebhookEvent,
        *,
        now: datetime | None = None,
    ) -> None:
        moment = _utc(now)
        now_text = _timestamp(moment)
        with closing(self._connect()) as connection, _write_transaction(connection):
            self._require_active_lease(connection, event, now_text)
            cursor = connection.execute(
                """
                UPDATE pluggy_webhook_events SET status='processed',processed_at=?,
                    lease_owner=NULL,lease_expires_at=NULL,last_error=NULL
                WHERE id=? AND status='processing' AND lease_owner=? AND attempts=?
                    AND lease_expires_at > ?
                """,
                (now_text, event.id, event.lease_owner, event.attempts, now_text),
            )
            if cursor.rowcount != 1:
                raise PluggyWebhookLeaseLost("A lease do evento expirou")
            self._finish_attempt(connection, event, "succeeded", None, moment)

    def fail(
        self,
        event: PluggyWebhookEvent,
        error_code: str,
        *,
        retryable: bool,
        retry_after_seconds: float | None = None,
        now: datetime | None = None,
        max_attempts: int = 5,
    ) -> PluggyWebhookStatus:
        if max_attempts < 1:
            raise ValueError("max_attempts precisa ser positivo")
        if retry_after_seconds is not None and (
            not math.isfinite(retry_after_seconds) or retry_after_seconds < 0
        ):
            raise ValueError("retry_after_seconds precisa ser finito e não negativo")
        moment = _utc(now)
        now_text = _timestamp(moment)
        error = _safe_error_code(error_code)
        retry = retryable and event.attempts < max_attempts
        status: PluggyWebhookStatus = "retry" if retry else "dead"
        available_at = (
            _timestamp(moment + timedelta(seconds=min(retry_after_seconds or 0, 86_400)))
            if retry
            else now_text
        )
        outcome: Literal["retry_wait", "dead"] = "retry_wait" if retry else "dead"
        with closing(self._connect()) as connection, _write_transaction(connection):
            self._require_active_lease(connection, event, now_text)
            cursor = connection.execute(
                """
                UPDATE pluggy_webhook_events SET status=?,available_at=?,
                    lease_owner=NULL,lease_expires_at=NULL,last_error=?
                WHERE id=? AND status='processing' AND lease_owner=? AND attempts=?
                    AND lease_expires_at > ?
                """,
                (
                    status,
                    available_at,
                    error,
                    event.id,
                    event.lease_owner,
                    event.attempts,
                    now_text,
                ),
            )
            if cursor.rowcount != 1:
                raise PluggyWebhookLeaseLost("A lease do evento expirou")
            self._finish_attempt(connection, event, outcome, error, moment)
        return status

    def attempt_history(self, event_row_id: str) -> list[dict[str, object]]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                """
                SELECT attempt_no,worker_id,claimed_at,finished_at,outcome,error_code
                FROM pluggy_webhook_attempts WHERE event_row_id=? ORDER BY attempt_no
                """,
                (event_row_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def _require_active_lease(
        connection: sqlite3.Connection,
        event: PluggyWebhookEvent,
        now_text: str,
    ) -> None:
        if event.status != "processing" or event.lease_owner is None:
            raise PluggyWebhookLeaseLost("O evento não possui lease de execução")
        row = connection.execute(
            """
            SELECT 1 FROM pluggy_webhook_events
            WHERE id=? AND status='processing' AND lease_owner=? AND attempts=?
                AND lease_expires_at > ?
            """,
            (event.id, event.lease_owner, event.attempts, now_text),
        ).fetchone()
        if row is None:
            raise PluggyWebhookLeaseLost("A lease do evento expirou ou foi substituída")

    @staticmethod
    def _finish_attempt(
        connection: sqlite3.Connection,
        event: PluggyWebhookEvent,
        outcome: Literal["succeeded", "retry_wait", "dead", "lease_expired"],
        error_code: str | None,
        moment: datetime,
    ) -> None:
        cursor = connection.execute(
            """
            UPDATE pluggy_webhook_attempts SET finished_at=?,outcome=?,error_code=?
            WHERE event_row_id=? AND attempt_no=? AND worker_id=? AND outcome='running'
            """,
            (
                _timestamp(moment),
                outcome,
                error_code,
                event.id,
                event.attempts,
                event.lease_owner,
            ),
        )
        if cursor.rowcount != 1:
            raise PluggyWebhookLeaseLost("O histórico da tentativa não corresponde à lease")
