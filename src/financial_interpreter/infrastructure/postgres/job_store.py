"""PostgreSQL adapter for the durable document job queue."""

from __future__ import annotations

import json
import math
from collections.abc import Collection
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Literal
from uuid import UUID, uuid4

from ..job_store import (
    _JOB_KINDS,
    Job,
    JobIdempotencyConflict,
    JobKind,
    JobLeaseLost,
    JobStatus,
    JobStoreError,
    _now_utc,
    _safe_error_code,
    _serialize_payload,
    _timestamp,
    _validated_job_kinds,
)
from .session import PostgresDatabase

if TYPE_CHECKING:
    from psycopg import Connection

_JOB_COLUMNS = """
    id, kind, payload_json, idempotency_key, status, attempts, retry_cycle,
    next_run_at, lease_owner, lease_until, created_at, last_error
"""


def _parse_timestamp(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value is not None else None


def _from_row(row: tuple[object, ...]) -> Job:
    payload_value = row[2]
    payload = (
        json.loads(payload_value) if isinstance(payload_value, str) else payload_value
    )
    if not isinstance(payload, dict):
        raise JobStoreError("Payload persistido de job não é um objeto JSON")
    return Job(
        id=str(row[0]),
        kind=row[1],  # type: ignore[arg-type]
        payload=payload,
        idempotency_key=str(row[3]),
        status=row[4],  # type: ignore[arg-type]
        attempts=int(row[5]),
        retry_cycle=int(row[6]),
        next_run_at=datetime.fromisoformat(str(row[7])),
        lease_owner=row[8],  # type: ignore[arg-type]
        lease_until=_parse_timestamp(row[9]),
        created_at=datetime.fromisoformat(str(row[10])),
        last_error=row[11],  # type: ignore[arg-type]
    )


class PostgresJobStore:
    """Persist jobs under one trusted owner using the ``fi_app`` RLS scope.

    Resolve ``owner_id`` from the authenticated server principal before building
    this adapter. The value is never accepted from a job payload or HTTP body.
    """

    def __init__(self, database: PostgresDatabase, owner_id: UUID | str) -> None:
        try:
            self.owner_id = UUID(str(owner_id))
        except (AttributeError, TypeError, ValueError):
            raise ValueError("owner_id must be a valid UUID") from None
        self.database = database

    def enqueue(
        self,
        kind: JobKind,
        payload: dict[str, object],
        idempotency_key: str,
        *,
        now: datetime | None = None,
    ) -> tuple[Job, bool]:
        with self.database.owner_transaction(self.owner_id) as connection:
            return self.enqueue_in_transaction(
                connection, kind, payload, idempotency_key, now=now
            )

    def enqueue_in_transaction(
        self,
        connection: Connection,
        kind: JobKind,
        payload: dict[str, object],
        idempotency_key: str,
        *,
        now: datetime | None = None,
    ) -> tuple[Job, bool]:
        """Insert a job into a caller-owned transaction scoped to this owner.

        Call only inside ``database.owner_transaction(self.owner_id)`` so the
        job can commit atomically with the domain decision that created it.
        """
        if kind not in _JOB_KINDS:
            raise ValueError(f"Tipo de job não permitido: {kind}")
        if not isinstance(payload, dict):
            raise TypeError("O payload do job deve ser um objeto")
        key = idempotency_key.strip()
        if not key or len(key) > 240:
            raise ValueError("idempotency_key deve ter de 1 a 240 caracteres")
        payload_json = _serialize_payload(payload)
        moment = _now_utc(now)

        inserted = connection.execute(
            f"""
            INSERT INTO docstore.jobs(
                owner_id, id, kind, payload_json, idempotency_key, status,
                attempts, retry_cycle, next_run_at, created_at
            ) VALUES (%s, %s, %s, %s::jsonb, %s, 'queued', 0, 0, %s, %s)
            ON CONFLICT (owner_id, idempotency_key) DO NOTHING
            RETURNING {_JOB_COLUMNS}
            """,
            (
                self.owner_id,
                str(uuid4()),
                kind,
                payload_json,
                key,
                _timestamp(moment),
                _timestamp(moment),
            ),
        ).fetchone()
        if inserted is not None:
            return _from_row(inserted), True

        existing_row = connection.execute(
            f"""SELECT {_JOB_COLUMNS} FROM docstore.jobs
                WHERE owner_id=%s AND idempotency_key=%s""",
            (self.owner_id, key),
        ).fetchone()
        if existing_row is None:
            raise JobStoreError("Job não foi persistido")
        existing = _from_row(existing_row)
        if existing.kind != kind or existing.payload != payload:
            raise JobIdempotencyConflict(
                "A chave de idempotência já foi usada com outro tipo ou payload"
            )
        return existing, False

    def get(self, job_id: str) -> Job | None:
        with self.database.owner_transaction(self.owner_id) as connection:
            row = connection.execute(
                f"""SELECT {_JOB_COLUMNS} FROM docstore.jobs
                    WHERE owner_id=%s AND id=%s""",
                (self.owner_id, job_id),
            ).fetchone()
        return _from_row(row) if row is not None else None

    def claim(
        self,
        worker_id: str,
        *,
        now: datetime | None = None,
        lease_seconds: int = 60,
        max_attempts: int = 5,
        job_kinds: Collection[JobKind] | None = None,
    ) -> Job | None:
        if not worker_id or len(worker_id) > 200:
            raise ValueError("worker_id é obrigatório e deve ter até 200 caracteres")
        if lease_seconds < 1 or lease_seconds > 3_600:
            raise ValueError("lease_seconds precisa estar entre 1 e 3600")
        if max_attempts < 1:
            raise ValueError("max_attempts precisa ser positivo")
        selected_kinds = _validated_job_kinds(job_kinds)
        if selected_kinds == frozenset():
            return None
        moment = _now_utc(now)
        now_text = _timestamp(moment)
        lease_until = _timestamp(moment + timedelta(seconds=lease_seconds))

        with self.database.owner_transaction(self.owner_id) as connection:
            kind_filter = " AND kind = ANY(%s)" if selected_kinds is not None else ""
            parameters: list[object] = [self.owner_id, now_text, now_text]
            if selected_kinds is not None:
                parameters.append(sorted(selected_kinds))

            for _ in range(50):
                row = connection.execute(
                    f"""SELECT {_JOB_COLUMNS} FROM docstore.jobs
                        WHERE owner_id=%s AND ((
                            (status IN ('queued','retry_wait') AND next_run_at <= %s) OR
                            (status='running' AND lease_until IS NOT NULL AND lease_until <= %s)
                        )){kind_filter}
                        ORDER BY next_run_at, created_at, id
                        LIMIT 1 FOR UPDATE SKIP LOCKED""",
                    parameters,
                ).fetchone()
                if row is None:
                    return None
                current = _from_row(row)
                if current.attempts >= max_attempts:
                    if current.status == "running":
                        self._expire_attempt(connection, current, now_text)
                    result = connection.execute(
                        """UPDATE docstore.jobs SET status='needs_attention',
                               lease_owner=NULL, lease_until=NULL,
                               last_error=COALESCE(last_error,'attempts_exhausted')
                           WHERE owner_id=%s AND id=%s AND attempts=%s""",
                        (self.owner_id, current.id, current.attempts),
                    )
                    if result.rowcount != 1:
                        raise JobStoreError("Job mudou durante a reivindicação")
                    continue

                if current.status == "running":
                    self._expire_attempt(connection, current, now_text)
                result = connection.execute(
                    """UPDATE docstore.jobs SET status='running', attempts=attempts+1,
                           lease_owner=%s, lease_until=%s
                       WHERE owner_id=%s AND id=%s AND attempts=%s AND (
                           (status IN ('queued','retry_wait') AND next_run_at <= %s) OR
                           (status='running' AND lease_until IS NOT NULL AND lease_until <= %s)
                       )""",
                    (
                        worker_id,
                        lease_until,
                        self.owner_id,
                        current.id,
                        current.attempts,
                        now_text,
                        now_text,
                    ),
                )
                if result.rowcount != 1:
                    continue
                attempt_no = current.attempts + 1
                connection.execute(
                    """INSERT INTO docstore.job_attempts(
                           owner_id, id, job_id, retry_cycle, attempt_no, worker_id,
                           claimed_at, outcome
                       ) VALUES (%s,%s,%s,%s,%s,%s,%s,'running')""",
                    (
                        self.owner_id,
                        str(uuid4()),
                        current.id,
                        current.retry_cycle,
                        attempt_no,
                        worker_id,
                        now_text,
                    ),
                )
                claimed = connection.execute(
                    f"""SELECT {_JOB_COLUMNS} FROM docstore.jobs
                        WHERE owner_id=%s AND id=%s""",
                    (self.owner_id, current.id),
                ).fetchone()
                if claimed is None:
                    raise JobStoreError("Job reivindicado desapareceu do banco")
                return _from_row(claimed)
        return None

    def heartbeat(
        self,
        job: Job,
        *,
        now: datetime | None = None,
        lease_seconds: int = 60,
    ) -> bool:
        if lease_seconds < 1 or lease_seconds > 3_600:
            raise ValueError("lease_seconds precisa estar entre 1 e 3600")
        if job.lease_owner is None or job.status != "running":
            return False
        moment = _now_utc(now)
        with self.database.owner_transaction(self.owner_id) as connection:
            result = connection.execute(
                """UPDATE docstore.jobs SET lease_until=%s
                   WHERE owner_id=%s AND id=%s AND status='running'
                     AND lease_owner=%s AND attempts=%s AND lease_until > %s""",
                (
                    _timestamp(moment + timedelta(seconds=lease_seconds)),
                    self.owner_id,
                    job.id,
                    job.lease_owner,
                    job.attempts,
                    _timestamp(moment),
                ),
            )
            return result.rowcount == 1

    def succeed(self, job: Job, *, now: datetime | None = None) -> None:
        self._finish(job, "succeeded", None, now=now)

    def fail(
        self,
        job: Job,
        error_code: str,
        *,
        retryable: bool,
        retry_after_seconds: float | None = None,
        now: datetime | None = None,
        max_attempts: int = 5,
    ) -> JobStatus:
        if max_attempts < 1:
            raise ValueError("max_attempts precisa ser positivo")
        if retry_after_seconds is not None and not math.isfinite(retry_after_seconds):
            raise ValueError("retry_after_seconds precisa ser finito")
        if job.lease_owner is None or job.status != "running":
            raise JobLeaseLost("Job não possui lease de execução")
        moment = _now_utc(now)
        if retryable and job.attempts < max_attempts:
            status: JobStatus = "retry_wait"
            delay = (
                0.0
                if retry_after_seconds is None
                else max(0.0, min(retry_after_seconds, 3_600.0))
            )
            next_run = moment + timedelta(seconds=delay)
        else:
            status = "needs_attention" if retryable else "failed"
            next_run = moment
        safe_code = _safe_error_code(error_code)
        with self.database.owner_transaction(self.owner_id) as connection:
            result = connection.execute(
                """UPDATE docstore.jobs SET status=%s, last_error=%s,
                       next_run_at=%s, lease_owner=NULL, lease_until=NULL
                   WHERE owner_id=%s AND id=%s AND status='running'
                     AND lease_owner=%s AND attempts=%s AND lease_until > %s""",
                (
                    status,
                    safe_code,
                    _timestamp(next_run),
                    self.owner_id,
                    job.id,
                    job.lease_owner,
                    job.attempts,
                    _timestamp(moment),
                ),
            )
            if result.rowcount != 1:
                raise JobLeaseLost("A lease expirou ou foi substituída antes do retry")
            self._finish_attempt(connection, job, status, safe_code, moment)
        return status

    def cancel(self, job_id: str) -> bool:
        with self.database.owner_transaction(self.owner_id) as connection:
            result = connection.execute(
                """UPDATE docstore.jobs SET status='cancelled'
                   WHERE owner_id=%s AND id=%s AND status IN ('queued','retry_wait')""",
                (self.owner_id, job_id),
            )
            return result.rowcount == 1

    def retry_manual(
        self,
        job_id: str,
        *,
        actor: str,
        expected_status: Literal["needs_attention", "failed"],
        now: datetime | None = None,
    ) -> Job:
        if not actor.strip() or len(actor) > 200:
            raise ValueError("actor é obrigatório e deve ter até 200 caracteres")
        moment = _now_utc(now)
        with self.database.owner_transaction(self.owner_id) as connection:
            row = connection.execute(
                f"""SELECT {_JOB_COLUMNS} FROM docstore.jobs
                    WHERE owner_id=%s AND id=%s FOR UPDATE""",
                (self.owner_id, job_id),
            ).fetchone()
            if row is None:
                raise JobStoreError("Job não encontrado")
            current = _from_row(row)
            if current.status != expected_status:
                raise JobStoreError(
                    "O estado do job mudou; atualize antes de tentar novamente"
                )
            cycle = current.retry_cycle + 1
            result = connection.execute(
                """UPDATE docstore.jobs SET status='queued', attempts=0,
                       retry_cycle=%s, next_run_at=%s, lease_owner=NULL,
                       lease_until=NULL, last_error=NULL
                   WHERE owner_id=%s AND id=%s AND status=%s AND retry_cycle=%s""",
                (
                    cycle,
                    _timestamp(moment),
                    self.owner_id,
                    job_id,
                    expected_status,
                    current.retry_cycle,
                ),
            )
            if result.rowcount != 1:
                raise JobStoreError(
                    "O job foi alterado por outro processo; atualize e tente de novo"
                )
            metadata = json.dumps(
                {"previous_cycle": current.retry_cycle, "new_cycle": cycle},
                separators=(",", ":"),
            )
            connection.execute(
                """INSERT INTO docstore.audit_events(
                       owner_id, id, entity_type, entity_id, event_type,
                       metadata_json, created_at, actor
                   ) VALUES (%s,%s,'job',%s,'manual_retry_requested',%s::jsonb,%s,%s)""",
                (
                    self.owner_id,
                    str(uuid4()),
                    job_id,
                    metadata,
                    _timestamp(moment),
                    actor.strip(),
                ),
            )
            updated = connection.execute(
                f"""SELECT {_JOB_COLUMNS} FROM docstore.jobs
                    WHERE owner_id=%s AND id=%s""",
                (self.owner_id, job_id),
            ).fetchone()
            if updated is None:
                raise JobStoreError("Job desapareceu ao registrar a retentativa")
            return _from_row(updated)

    def _finish(
        self,
        job: Job,
        status: Literal["succeeded"],
        error_code: str | None,
        *,
        now: datetime | None,
    ) -> None:
        if job.lease_owner is None or job.status != "running":
            raise JobLeaseLost("Job não possui lease de execução")
        moment = _now_utc(now)
        safe_code = _safe_error_code(error_code)
        with self.database.owner_transaction(self.owner_id) as connection:
            result = connection.execute(
                """UPDATE docstore.jobs SET status=%s, last_error=%s,
                       lease_owner=NULL, lease_until=NULL
                   WHERE owner_id=%s AND id=%s AND status='running'
                     AND lease_owner=%s AND attempts=%s AND lease_until > %s""",
                (
                    status,
                    safe_code,
                    self.owner_id,
                    job.id,
                    job.lease_owner,
                    job.attempts,
                    _timestamp(moment),
                ),
            )
            if result.rowcount != 1:
                raise JobLeaseLost(
                    "A lease expirou ou foi substituída antes da conclusão"
                )
            self._finish_attempt(connection, job, status, safe_code, moment)

    def _expire_attempt(self, connection, job: Job, finished_at: str) -> None:
        result = connection.execute(
            """UPDATE docstore.job_attempts SET finished_at=%s,
                   outcome='lease_expired', error_code='lease_expired'
               WHERE owner_id=%s AND job_id=%s AND retry_cycle=%s
                 AND attempt_no=%s AND worker_id=%s AND outcome='running'""",
            (
                finished_at,
                self.owner_id,
                job.id,
                job.retry_cycle,
                job.attempts,
                job.lease_owner,
            ),
        )
        if result.rowcount != 1:
            raise JobStoreError(
                "Job expirado não tem tentativa em execução correspondente"
            )

    def _finish_attempt(
        self,
        connection,
        job: Job,
        outcome: Literal["succeeded", "retry_wait", "needs_attention", "failed"],
        error_code: str | None,
        moment: datetime,
    ) -> None:
        result = connection.execute(
            """UPDATE docstore.job_attempts SET finished_at=%s,
                   outcome=%s, error_code=%s
               WHERE owner_id=%s AND job_id=%s AND retry_cycle=%s
                 AND attempt_no=%s AND worker_id=%s AND outcome='running'""",
            (
                _timestamp(moment),
                outcome,
                error_code,
                self.owner_id,
                job.id,
                job.retry_cycle,
                job.attempts,
                job.lease_owner,
            ),
        )
        if result.rowcount != 1:
            raise JobLeaseLost("O histórico desta tentativa não corresponde à lease")


__all__ = ["PostgresJobStore"]
