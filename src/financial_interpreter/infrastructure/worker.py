"""Worker síncrono com claim persistido e renovação explícita de lease.

Este módulo não inicia threads ao importar. A aplicação deve construir e
iniciar o worker em uma fase de composição deliberada, posterior ao baseline.
"""

from __future__ import annotations

import logging
import math
import threading
from collections.abc import Callable, Collection, Mapping
from datetime import UTC, datetime
from random import SystemRandom
from typing import Protocol

from .job_store import (
    Job,
    JobKind,
    JobLeaseLost,
    JobStorePort,
    _validated_job_kinds,
)

_LOGGER = logging.getLogger(__name__)
_RANDOM = SystemRandom()


class JobHandler(Protocol):
    def __call__(self, job: Job, context: JobExecutionContext) -> None: ...


class RetryableJobError(Exception):
    """Erro transitório sem payload potencialmente sensível nos logs."""

    def __init__(self, code: str, retry_after_seconds: float | None = None) -> None:
        super().__init__(code)
        if retry_after_seconds is not None and not math.isfinite(retry_after_seconds):
            raise ValueError("retry_after_seconds precisa ser finito")
        self.code = code
        self.retry_after_seconds = retry_after_seconds


class PermanentJobError(Exception):
    """Erro de domínio que exige intervenção antes de tentar de novo."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class JobExecutionContext:
    def __init__(
        self,
        store: JobStorePort,
        job: Job,
        lost_lease: threading.Event,
        *,
        lease_seconds: int,
        clock: Callable[[], datetime],
    ) -> None:
        self._store = store
        self.job = job
        self._lost_lease = lost_lease
        self._lease_seconds = lease_seconds
        self._clock = clock

    @property
    def lease_lost(self) -> bool:
        return self._lost_lease.is_set()

    def assert_lease(self) -> None:
        """Chamar antes de cada mutação externa potencialmente irreversível."""
        if self.lease_lost:
            raise JobLeaseLost("Este worker perdeu a lease do job")
        if not self._store.heartbeat(
            self.job, now=self._clock(), lease_seconds=self._lease_seconds
        ):
            self._lost_lease.set()
            raise JobLeaseLost("Este worker não tem a lease vigente do job")

    def heartbeat(self, *, now: datetime | None = None, lease_seconds: int = 60) -> None:
        self.assert_lease()
        if not self._store.heartbeat(self.job, now=now, lease_seconds=lease_seconds):
            self._lost_lease.set()
            raise JobLeaseLost("A lease do job expirou ou foi reivindicada por outro worker")


class PersistedJobWorker:
    """Executa um job por vez; todas as ações ficam atrás de handlers injetados."""

    def __init__(
        self,
        store: JobStorePort,
        handlers: Mapping[JobKind, JobHandler],
        *,
        worker_id: str,
        lease_seconds: int = 60,
        heartbeat_seconds: int = 15,
        max_attempts: int = 5,
        idle_seconds: float = 2.0,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        job_kinds: Collection[JobKind] | None = None,
    ) -> None:
        if lease_seconds < 1 or heartbeat_seconds < 1 or heartbeat_seconds >= lease_seconds:
            raise ValueError("Heartbeat deve ser positivo e menor que a lease")
        if idle_seconds <= 0 or max_attempts < 1:
            raise ValueError("Configuração de espera/tentativas inválida")
        self.store = store
        self.handlers = dict(handlers)
        self.worker_id = worker_id
        self.lease_seconds = lease_seconds
        self.heartbeat_seconds = heartbeat_seconds
        self.max_attempts = max_attempts
        self.idle_seconds = idle_seconds
        self.clock = clock
        self.job_kinds = _validated_job_kinds(job_kinds)
        if self.job_kinds is not None and not self.job_kinds <= self.handlers.keys():
            raise ValueError("job_kinds precisa ter um handler registrado")
        self._stop = threading.Event()

    def run_once(self) -> bool:
        """Executa no máximo um job pronto. Retorna se houve job reivindicado."""
        claim_time = self.clock()
        if self.job_kinds is None:
            job = self.store.claim(
                self.worker_id,
                now=claim_time,
                lease_seconds=self.lease_seconds,
                max_attempts=self.max_attempts,
            )
        else:
            job = self.store.claim(
                self.worker_id,
                now=claim_time,
                lease_seconds=self.lease_seconds,
                max_attempts=self.max_attempts,
                job_kinds=self.job_kinds,
            )
        if job is None:
            return False
        handler = self.handlers.get(job.kind)
        if handler is None:
            try:
                self.store.fail(job, "handler_not_registered", retryable=False, now=self.clock())
            except JobLeaseLost:
                _LOGGER.warning("Job perdeu a lease ao rejeitar handler ausente; job_id=%s", job.id)
            return True

        lost_lease = threading.Event()
        heartbeat_stop = threading.Event()
        context = JobExecutionContext(
            self.store,
            job,
            lost_lease,
            lease_seconds=self.lease_seconds,
            clock=self.clock,
        )

        def maintain_lease() -> None:
            while not heartbeat_stop.wait(self.heartbeat_seconds):
                try:
                    if not self.store.heartbeat(
                        job, now=self.clock(), lease_seconds=self.lease_seconds
                    ):
                        lost_lease.set()
                        return
                except Exception as error:  # noqa: BLE001 - any heartbeat failure means lease ownership is uncertain.
                    lost_lease.set()
                    _LOGGER.warning(
                        "Falha ao renovar lease; job_id=%s error_type=%s",
                        job.id,
                        type(error).__name__,
                    )
                    return

        heartbeat = threading.Thread(
            target=maintain_lease,
            name=f"document-job-lease-{job.id[:8]}",
            daemon=True,
        )
        heartbeat.start()
        try:
            context.assert_lease()
            handler(job, context)
            context.assert_lease()
            self.store.succeed(job, now=self.clock())
        except RetryableJobError as error:
            self._fail(job, error.code, True, error.retry_after_seconds)
        except PermanentJobError as error:
            self._fail(job, error.code, False, None)
        except JobLeaseLost:
            _LOGGER.warning("Job interrompido após perder lease; job_id=%s", job.id)
        except Exception as error:  # noqa: BLE001 - handlers must persist retryable failures and sanitize messages.
            # Mensagem/traceback podem conter conteúdo financeiro; persistimos
            # apenas o nome estável do tipo de erro. O contexto fica no log
            # operacional sem imprimir a representação da exceção.
            error_code = f"handler_error:{type(error).__name__}"
            _LOGGER.error("Handler falhou; job_id=%s error_code=%s", job.id, error_code)
            self._fail(job, error_code, True, None)
        finally:
            heartbeat_stop.set()
            heartbeat.join(timeout=self.heartbeat_seconds + 1)
        return True

    def run_forever(self) -> None:
        """Loop explicitamente solicitado pela composição do app."""
        self._stop.clear()
        while not self._stop.is_set():
            if not self.run_once():
                self._stop.wait(self.idle_seconds)

    def stop(self) -> None:
        """Para de reivindicar novos jobs; job em voo encerra/reconcilia seu handler."""
        self._stop.set()

    def _fail(
        self,
        job: Job,
        code: str,
        retryable: bool,
        retry_after_seconds: float | None,
    ) -> None:
        ceiling = min(2 ** (job.attempts - 1), 300)
        delay = (
            retry_after_seconds
            if retry_after_seconds is not None
            else ceiling * _RANDOM.uniform(0.5, 1.0)
        )
        try:
            self.store.fail(
                job,
                code,
                retryable=retryable,
                retry_after_seconds=delay,
                now=self.clock(),
                max_attempts=self.max_attempts,
            )
        except JobLeaseLost:
            _LOGGER.warning("Resultado de job não gravado porque a lease venceu; job_id=%s", job.id)


__all__ = [
    "JobExecutionContext",
    "JobHandler",
    "PermanentJobError",
    "PersistedJobWorker",
    "RetryableJobError",
]
