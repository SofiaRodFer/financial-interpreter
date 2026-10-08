"""Fila SQLite durável com chave de idempotência e leases com fencing."""

from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Collection, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol
from uuid import uuid4

from .database import DocumentsDatabase

JobKind = Literal[
    "ingest_remote",
    "extract",
    "classify",
    "scan_drive",
    "build_plan",
    "execute_plan",
    "reconcile_operation",
    "poll_inbox",
    "link_pending_receipts",
    "backup",
]
JobStatus = Literal[
    "queued",
    "running",
    "succeeded",
    "retry_wait",
    "needs_attention",
    "failed",
    "cancelled",
]

_JOB_KINDS = frozenset(
    {
        "ingest_remote",
        "extract",
        "classify",
        "scan_drive",
        "build_plan",
        "execute_plan",
        "reconcile_operation",
        "poll_inbox",
        "link_pending_receipts",
        "backup",
    }
)
_MAX_PAYLOAD_BYTES = 256_000
_MAX_ERROR_CODE_LENGTH = 120
_FORBIDDEN_PAYLOAD_KEY_PARTS = frozenset(
    {"password", "secret", "token", "authorization", "cookie", "private_key"}
)


def _validate_payload_keys(value: object, path: str = "payload") -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if not isinstance(key, str):
                raise TypeError(f"{path} deve usar chaves textuais")
            normalized = key.casefold().replace("-", "_")
            if any(part in normalized for part in _FORBIDDEN_PAYLOAD_KEY_PARTS):
                raise ValueError(f"{path} não pode persistir credenciais ou segredos")
            _validate_payload_keys(child, f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _validate_payload_keys(child, f"{path}[{index}]")


class JobStoreError(RuntimeError):
    """Erro de estado ou de persistência da fila documental."""


class JobIdempotencyConflict(JobStoreError):
    """Uma chave existente foi reutilizada com tipo ou payload diferente."""


class JobLeaseLost(JobStoreError):
    """O worker não possui mais a lease vigente dessa tentativa."""


@dataclass(frozen=True)
class Job:
    id: str
    kind: JobKind
    payload: dict[str, object]
    idempotency_key: str
    status: JobStatus
    attempts: int
    retry_cycle: int
    next_run_at: datetime
    lease_owner: str | None
    lease_until: datetime | None
    created_at: datetime
    last_error: str | None


class JobStorePort(Protocol):
    """Contrato compartilhado pelos adaptadores local e hospedado da fila."""

    def enqueue(
        self,
        kind: JobKind,
        payload: dict[str, object],
        idempotency_key: str,
        *,
        now: datetime | None = None,
    ) -> tuple[Job, bool]: ...

    def get(self, job_id: str) -> Job | None: ...

    def claim(
        self,
        worker_id: str,
        *,
        now: datetime | None = None,
        lease_seconds: int = 60,
        max_attempts: int = 5,
        job_kinds: Collection[JobKind] | None = None,
    ) -> Job | None: ...

    def heartbeat(
        self,
        job: Job,
        *,
        now: datetime | None = None,
        lease_seconds: int = 60,
    ) -> bool: ...

    def succeed(self, job: Job, *, now: datetime | None = None) -> None: ...

    def fail(
        self,
        job: Job,
        error_code: str,
        *,
        retryable: bool,
        retry_after_seconds: float | None = None,
        now: datetime | None = None,
        max_attempts: int = 5,
    ) -> JobStatus: ...

    def cancel(self, job_id: str) -> bool: ...

    def retry_manual(
        self,
        job_id: str,
        *,
        actor: str,
        expected_status: Literal["needs_attention", "failed"],
        now: datetime | None = None,
    ) -> Job: ...


def _now_utc(value: datetime | None = None) -> datetime:
    result = value or datetime.now(UTC)
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("O horário do job precisa ter timezone")
    return result.astimezone(UTC)


def _timestamp(value: datetime) -> str:
    return _now_utc(value).isoformat(timespec="microseconds")


def _parse_timestamp(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value is not None else None


def _safe_error_code(value: str | None) -> str | None:
    if value is None:
        return None
    safe = "".join(char if char.isalnum() or char in "_.:-" else "_" for char in value)
    return safe[:_MAX_ERROR_CODE_LENGTH] or "unknown_error"


def _serialize_payload(payload: dict[str, object]) -> str:
    _validate_payload_keys(payload)
    payload_json = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    if len(payload_json.encode("utf-8")) > _MAX_PAYLOAD_BYTES:
        raise ValueError(f"O payload do job ultrapassa {_MAX_PAYLOAD_BYTES} bytes")
    return payload_json


def _validated_job_kinds(
    job_kinds: Collection[JobKind] | None,
) -> frozenset[JobKind] | None:
    if job_kinds is None:
        return None
    if isinstance(job_kinds, (str, bytes)):
        raise TypeError("job_kinds deve ser uma coleção de tipos de job")
    selected = frozenset(job_kinds)
    if not selected <= _JOB_KINDS:
        raise ValueError("job_kinds contém um tipo de job não permitido")
    return selected


@contextmanager
def _write_transaction(database: DocumentsDatabase) -> Iterator[sqlite3.Connection]:
    connection = database.connect()
    try:
        connection.execute("BEGIN IMMEDIATE")
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _from_row(row: sqlite3.Row) -> Job:
    payload = json.loads(row["payload_json"])
    if not isinstance(payload, dict):
        raise JobStoreError("Payload persistido de job não é um objeto JSON")
    return Job(
        id=str(row["id"]),
        kind=row["kind"],
        payload=payload,
        idempotency_key=str(row["idempotency_key"]),
        status=row["status"],
        attempts=int(row["attempts"]),
        retry_cycle=int(row["retry_cycle"]),
        next_run_at=datetime.fromisoformat(row["next_run_at"]),
        lease_owner=row["lease_owner"],
        lease_until=_parse_timestamp(row["lease_until"]),
        created_at=datetime.fromisoformat(row["created_at"]),
        last_error=row["last_error"],
    )


class JobStore:
    """Persistência das tarefas; não cria worker nem chama serviços externos."""

    def __init__(self, database: DocumentsDatabase) -> None:
        self.database = database

    def enqueue(
        self,
        kind: JobKind,
        payload: dict[str, object],
        idempotency_key: str,
        *,
        now: datetime | None = None,
    ) -> tuple[Job, bool]:
        if kind not in _JOB_KINDS:
            raise ValueError(f"Tipo de job não permitido: {kind}")
        if not isinstance(payload, dict):
            raise TypeError("O payload do job deve ser um objeto")
        key = idempotency_key.strip()
        if not key or len(key) > 240:
            raise ValueError("idempotency_key deve ter de 1 a 240 caracteres")
        payload_json = _serialize_payload(payload)

        moment = _now_utc(now)
        with _write_transaction(self.database) as connection:
            connection.execute(
                """
                INSERT INTO jobs(
                    id,kind,payload_json,idempotency_key,status,attempts,retry_cycle,
                    next_run_at,created_at
                ) VALUES(?,?,?,?,?,?,?,?,?)
                ON CONFLICT(idempotency_key) DO NOTHING
                """,
                (
                    str(uuid4()),
                    kind,
                    payload_json,
                    key,
                    "queued",
                    0,
                    0,
                    _timestamp(moment),
                    _timestamp(moment),
                ),
            )
            created = connection.execute("SELECT changes()").fetchone()[0] == 1
            row = connection.execute(
                "SELECT * FROM jobs WHERE idempotency_key=?", (key,)
            ).fetchone()
            if row is None:
                raise JobStoreError("Job não foi persistido")
            existing = _from_row(row)
            if not created and (existing.kind != kind or row["payload_json"] != payload_json):
                raise JobIdempotencyConflict(
                    "A chave de idempotência já foi usada com outro tipo ou payload"
                )
            return existing, created

    def get(self, job_id: str) -> Job | None:
        with closing(self.database.connect()) as connection:
            row = connection.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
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

        kind_filter = ""
        parameters: list[object] = [now_text, now_text]
        if selected_kinds is not None:
            placeholders = ",".join("?" for _ in selected_kinds)
            kind_filter = f" AND kind IN ({placeholders})"
            parameters.extend(sorted(selected_kinds))

        with _write_transaction(self.database) as connection:
            rows = connection.execute(
                f"""
                SELECT * FROM jobs
                WHERE ((
                    status IN ('queued','retry_wait') AND next_run_at <= ?
                ) OR (
                    status='running' AND lease_until IS NOT NULL AND lease_until <= ?
                ))
                {kind_filter}
                ORDER BY next_run_at, created_at, id
                LIMIT 50
                """,
                parameters,
            ).fetchall()
            for row in rows:
                current = _from_row(row)
                if current.attempts >= max_attempts:
                    if current.status == "running":
                        self._expire_attempt(connection, current, now_text)
                    connection.execute(
                        """
                        UPDATE jobs SET status='needs_attention',lease_owner=NULL,
                            lease_until=NULL,last_error=COALESCE(last_error,'attempts_exhausted')
                        WHERE id=? AND attempts=?
                        """,
                        (current.id, current.attempts),
                    )
                    continue
                if current.status == "running":
                    self._expire_attempt(connection, current, now_text)
                cursor = connection.execute(
                    """
                    UPDATE jobs SET status='running',attempts=attempts+1,
                        lease_owner=?,lease_until=?
                    WHERE id=? AND attempts=? AND (
                        (status IN ('queued','retry_wait') AND next_run_at <= ?) OR
                        (status='running' AND lease_until IS NOT NULL AND lease_until <= ?)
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
                if cursor.rowcount == 1:
                    attempt_no = current.attempts + 1
                    connection.execute(
                        """
                        INSERT INTO job_attempts(
                            id,job_id,retry_cycle,attempt_no,worker_id,claimed_at,outcome
                        ) VALUES(?,?,?,?,?,?,'running')
                        """,
                        (
                            str(uuid4()),
                            current.id,
                            current.retry_cycle,
                            attempt_no,
                            worker_id,
                            now_text,
                        ),
                    )
                    claimed = connection.execute(
                        "SELECT * FROM jobs WHERE id=?", (current.id,)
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
        with _write_transaction(self.database) as connection:
            cursor = connection.execute(
                """
                UPDATE jobs SET lease_until=?
                WHERE id=? AND status='running' AND lease_owner=? AND attempts=?
                    AND lease_until > ?
                """,
                (
                    _timestamp(moment + timedelta(seconds=lease_seconds)),
                    job.id,
                    job.lease_owner,
                    job.attempts,
                    _timestamp(moment),
                ),
            )
            return cursor.rowcount == 1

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
        """Encerra a tentativa vigente em retry_wait, needs_attention ou failed."""
        if max_attempts < 1:
            raise ValueError("max_attempts precisa ser positivo")
        if retry_after_seconds is not None and not math.isfinite(retry_after_seconds):
            raise ValueError("retry_after_seconds precisa ser finito")
        if job.lease_owner is None or job.status != "running":
            raise JobLeaseLost("Job não possui lease de execução")
        moment = _now_utc(now)
        if retryable and job.attempts < max_attempts:
            status: JobStatus = "retry_wait"
            delay = 0.0 if retry_after_seconds is None else max(
                0.0, min(retry_after_seconds, 3_600.0)
            )
            next_run = moment + timedelta(seconds=delay)
        else:
            status = "needs_attention" if retryable else "failed"
            next_run = moment
        safe_code = _safe_error_code(error_code)
        with _write_transaction(self.database) as connection:
            cursor = connection.execute(
                """
                UPDATE jobs SET status=?,last_error=?,next_run_at=?,
                    lease_owner=NULL,lease_until=NULL
                WHERE id=? AND status='running' AND lease_owner=? AND attempts=?
                    AND lease_until > ?
                """,
                (
                    status,
                    safe_code,
                    _timestamp(next_run),
                    job.id,
                    job.lease_owner,
                    job.attempts,
                    _timestamp(moment),
                ),
            )
            if cursor.rowcount != 1:
                raise JobLeaseLost("A lease expirou ou foi substituída antes do retry")
            self._finish_attempt(connection, job, status, safe_code, moment)
        return status

    def cancel(self, job_id: str) -> bool:
        """Cancela job que ainda não foi reivindicado; job em voo é reconciliado."""
        with _write_transaction(self.database) as connection:
            cursor = connection.execute(
                """
                UPDATE jobs SET status='cancelled'
                WHERE id=? AND status IN ('queued','retry_wait')
                """,
                (job_id,),
            )
            return cursor.rowcount == 1

    def retry_manual(
        self,
        job_id: str,
        *,
        actor: str,
        expected_status: Literal["needs_attention", "failed"],
        now: datetime | None = None,
    ) -> Job:
        """Agenda outro ciclo explícito e conserva todas as tentativas anteriores."""
        if not actor.strip() or len(actor) > 200:
            raise ValueError("actor é obrigatório e deve ter até 200 caracteres")
        moment = _now_utc(now)
        with _write_transaction(self.database) as connection:
            row = connection.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if row is None:
                raise JobStoreError("Job não encontrado")
            current = _from_row(row)
            if current.status != expected_status:
                raise JobStoreError("O estado do job mudou; atualize antes de tentar novamente")
            cycle = current.retry_cycle + 1
            cursor = connection.execute(
                """
                UPDATE jobs SET status='queued',attempts=0,retry_cycle=?,
                    next_run_at=?,lease_owner=NULL,lease_until=NULL,last_error=NULL
                WHERE id=? AND status=? AND retry_cycle=?
                """,
                (
                    cycle,
                    _timestamp(moment),
                    job_id,
                    expected_status,
                    current.retry_cycle,
                ),
            )
            if cursor.rowcount != 1:
                raise JobStoreError("O job foi alterado por outro processo; atualize e tente de novo")
            connection.execute(
                """
                INSERT INTO audit_events(
                    id,entity_type,entity_id,event_type,metadata_json,created_at,actor
                ) VALUES(?,?,?,?,?,?,?)
                """,
                (
                    str(uuid4()),
                    "job",
                    job_id,
                    "manual_retry_requested",
                    json.dumps(
                        {"previous_cycle": current.retry_cycle, "new_cycle": cycle},
                        separators=(",", ":"),
                    ),
                    _timestamp(moment),
                    actor.strip(),
                ),
            )
            updated = connection.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if updated is None:
                raise JobStoreError("Job desapareceu ao registrar a retentativa")
            return _from_row(updated)

    @staticmethod
    def _expire_attempt(
        connection: sqlite3.Connection,
        job: Job,
        finished_at: str,
    ) -> None:
        cursor = connection.execute(
            """
            UPDATE job_attempts SET finished_at=?,outcome='lease_expired',
                error_code='lease_expired'
            WHERE job_id=? AND retry_cycle=? AND attempt_no=? AND worker_id=? AND outcome='running'
            """,
            (finished_at, job.id, job.retry_cycle, job.attempts, job.lease_owner),
        )
        if cursor.rowcount != 1:
            raise JobStoreError("Job expirado não tem tentativa em execução correspondente")

    @staticmethod
    def _finish_attempt(
        connection: sqlite3.Connection,
        job: Job,
        outcome: Literal["succeeded", "retry_wait", "needs_attention", "failed"],
        error_code: str | None,
        moment: datetime,
    ) -> None:
        cursor = connection.execute(
            """
            UPDATE job_attempts SET finished_at=?,outcome=?,error_code=?
            WHERE job_id=? AND retry_cycle=? AND attempt_no=? AND worker_id=? AND outcome='running'
            """,
            (
                _timestamp(moment),
                outcome,
                error_code,
                job.id,
                job.retry_cycle,
                job.attempts,
                job.lease_owner,
            ),
        )
        if cursor.rowcount != 1:
            raise JobLeaseLost("O histórico desta tentativa não corresponde à lease")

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
        with _write_transaction(self.database) as connection:
            cursor = connection.execute(
                """
                UPDATE jobs SET status=?,last_error=?,lease_owner=NULL,lease_until=NULL
                WHERE id=? AND status='running' AND lease_owner=? AND attempts=?
                    AND lease_until > ?
                """,
                (
                    status,
                    _safe_error_code(error_code),
                    job.id,
                    job.lease_owner,
                    job.attempts,
                    _timestamp(moment),
                ),
            )
            if cursor.rowcount != 1:
                raise JobLeaseLost("A lease expirou ou foi substituída antes da conclusão")
            self._finish_attempt(connection, job, status, _safe_error_code(error_code), moment)


__all__ = [
    "Job",
    "JobIdempotencyConflict",
    "JobKind",
    "JobLeaseLost",
    "JobStatus",
    "JobStore",
    "JobStoreError",
    "JobStorePort",
]
