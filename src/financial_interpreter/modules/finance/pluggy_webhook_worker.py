"""Explicit worker for the financial Pluggy inbox; importing never starts it."""

from __future__ import annotations

import logging
import math
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from random import SystemRandom
from typing import Protocol

from .pluggy_webhooks import PluggyWebhookEvent, PluggyWebhookLeaseLost

_LOGGER = logging.getLogger(__name__)
_RANDOM = SystemRandom()


class RetryablePluggyWebhookError(Exception):
    """A transient provider or persistence failure with a safe error code."""

    def __init__(self, code: str, retry_after_seconds: float | None = None) -> None:
        super().__init__(code)
        if retry_after_seconds is not None and (
            not math.isfinite(retry_after_seconds) or retry_after_seconds < 0
        ):
            raise ValueError("retry_after_seconds precisa ser finito e não negativo")
        self.code = code
        self.retry_after_seconds = retry_after_seconds


class PermanentPluggyWebhookError(Exception):
    """The event needs a configuration or data correction before replay."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class PluggyWebhookWorkerRepository(Protocol):
    def claim(
        self,
        worker_id: str,
        *,
        now: datetime | None = None,
        lease_seconds: int = 60,
        max_attempts: int = 5,
    ) -> PluggyWebhookEvent | None: ...

    def heartbeat(
        self,
        event: PluggyWebhookEvent,
        *,
        now: datetime | None = None,
        lease_seconds: int = 60,
    ) -> bool: ...

    def complete(
        self,
        event: PluggyWebhookEvent,
        *,
        now: datetime | None = None,
    ) -> None: ...

    def fail(
        self,
        event: PluggyWebhookEvent,
        error_code: str,
        *,
        retryable: bool,
        retry_after_seconds: float | None = None,
        now: datetime | None = None,
        max_attempts: int = 5,
    ) -> str: ...


PluggyWebhookHandler = Callable[
    [PluggyWebhookEvent, "PluggyWebhookExecutionContext"], None
]


class PluggyWebhookExecutionContext:
    def __init__(
        self,
        repository: PluggyWebhookWorkerRepository,
        event: PluggyWebhookEvent,
        lost_lease: threading.Event,
        *,
        lease_seconds: int,
        clock: Callable[[], datetime],
    ) -> None:
        self.event = event
        self._repository = repository
        self._lost_lease = lost_lease
        self._lease_seconds = lease_seconds
        self._clock = clock

    @property
    def lease_lost(self) -> bool:
        return self._lost_lease.is_set()

    def assert_lease(self) -> None:
        if self.lease_lost:
            raise PluggyWebhookLeaseLost("O worker perdeu a lease do evento")
        if not self._repository.heartbeat(
            self.event,
            now=self._clock(),
            lease_seconds=self._lease_seconds,
        ):
            self._lost_lease.set()
            raise PluggyWebhookLeaseLost("O worker já não possui a lease do evento")


class PluggyWebhookWorker:
    """Runs injected processors with a fenced, automatically renewed lease."""

    def __init__(
        self,
        repository: PluggyWebhookWorkerRepository,
        handler: PluggyWebhookHandler,
        *,
        worker_id: str,
        lease_seconds: int = 120,
        heartbeat_seconds: int = 30,
        max_attempts: int = 5,
        idle_seconds: float = 2.0,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        if not worker_id.strip() or len(worker_id) > 200:
            raise ValueError("worker_id precisa ter de 1 a 200 caracteres")
        if (
            lease_seconds < 2
            or lease_seconds > 3_600
            or heartbeat_seconds < 1
            or heartbeat_seconds >= lease_seconds
        ):
            raise ValueError("Heartbeat precisa ser positivo e menor que a lease")
        if idle_seconds <= 0 or max_attempts < 1:
            raise ValueError("Configuração de espera/tentativas inválida")
        self.repository = repository
        self.handler = handler
        self.worker_id = worker_id
        self.lease_seconds = lease_seconds
        self.heartbeat_seconds = heartbeat_seconds
        self.max_attempts = max_attempts
        self.idle_seconds = idle_seconds
        self.clock = clock
        self._stop = threading.Event()

    def run_once(self) -> bool:
        event = self.repository.claim(
            self.worker_id,
            now=self.clock(),
            lease_seconds=self.lease_seconds,
            max_attempts=self.max_attempts,
        )
        if event is None:
            return False

        lost_lease = threading.Event()
        heartbeat_stop = threading.Event()
        context = PluggyWebhookExecutionContext(
            self.repository,
            event,
            lost_lease,
            lease_seconds=self.lease_seconds,
            clock=self.clock,
        )

        def maintain_lease() -> None:
            while not heartbeat_stop.wait(self.heartbeat_seconds):
                try:
                    if not self.repository.heartbeat(
                        event,
                        now=self.clock(),
                        lease_seconds=self.lease_seconds,
                    ):
                        lost_lease.set()
                        return
                except Exception as error:  # noqa: BLE001 - ownership is uncertain after any heartbeat error.
                    lost_lease.set()
                    _LOGGER.warning(
                        "Falha ao renovar lease Pluggy; event_row_id=%s error_type=%s",
                        event.id,
                        type(error).__name__,
                    )
                    return

        heartbeat = threading.Thread(
            target=maintain_lease,
            name=f"pluggy-webhook-lease-{event.id[:8]}",
            daemon=True,
        )
        heartbeat.start()
        try:
            context.assert_lease()
            self.handler(event, context)
            context.assert_lease()
            self.repository.complete(event, now=self.clock())
        except RetryablePluggyWebhookError as error:
            self._fail(event, error.code, True, error.retry_after_seconds)
        except PermanentPluggyWebhookError as error:
            self._fail(event, error.code, False, None)
        except PluggyWebhookLeaseLost:
            _LOGGER.warning(
                "Evento interrompido após perda da lease; event_row_id=%s", event.id
            )
        except Exception as error:  # noqa: BLE001 - never persist or log provider exception text.
            code = f"handler_error:{type(error).__name__}"
            _LOGGER.error(
                "Processador Pluggy falhou; event_row_id=%s error_code=%s",
                event.id,
                code,
            )
            self._fail(event, code, True, None)
        finally:
            heartbeat_stop.set()
            heartbeat.join(timeout=self.heartbeat_seconds + 1)
        return True

    def run_forever(self) -> None:
        """Starts polling only when the composition explicitly calls this method."""
        self._stop.clear()
        while not self._stop.is_set():
            if not self.run_once():
                self._stop.wait(self.idle_seconds)

    def stop(self) -> None:
        """Stops new claims; the active handler finishes or loses its lease."""
        self._stop.set()

    def _fail(
        self,
        event: PluggyWebhookEvent,
        code: str,
        retryable: bool,
        retry_after_seconds: float | None,
    ) -> None:
        ceiling = min(2 ** (event.attempts - 1), 300)
        delay = (
            retry_after_seconds
            if retry_after_seconds is not None
            else ceiling * _RANDOM.uniform(0.5, 1.0)
        )
        try:
            self.repository.fail(
                event,
                code,
                retryable=retryable,
                retry_after_seconds=delay,
                now=self.clock(),
                max_attempts=self.max_attempts,
            )
        except PluggyWebhookLeaseLost:
            _LOGGER.warning(
                "Falha Pluggy não gravada porque a lease venceu; event_row_id=%s",
                event.id,
            )
        except Exception as error:  # noqa: BLE001 - expired lease permits safe redelivery later.
            _LOGGER.warning(
                "Falha Pluggy não persistida; event_row_id=%s error_type=%s",
                event.id,
                type(error).__name__,
            )
