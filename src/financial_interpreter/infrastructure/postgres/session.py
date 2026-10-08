"""Small transaction boundary for the hosted PostgreSQL adapters."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

if TYPE_CHECKING:
    from psycopg import Connection


class PostgresConnectionError(RuntimeError):
    """Connection failure without a DSN, password, or provider detail."""


class PostgresDatabase:
    """Open tenant-scoped transactions for a separately authenticated runtime.

    The connection string is intentionally private and omitted from ``repr``.
    Each scope assumes the restricted ``fi_app`` role and sets the authenticated
    owner locally inside the same transaction, so neither setting leaks across
    requests when the connection strategy later changes to a pool.
    """

    __slots__ = ("__connect_timeout", "__connection_string", "__sslrootcert")

    def __init__(
        self,
        connection_string: str,
        *,
        connect_timeout: int = 5,
        sslrootcert: str | None = None,
    ) -> None:
        if not connection_string or not connection_string.strip():
            raise ValueError("A PostgreSQL connection string is required")
        if connect_timeout < 1:
            raise ValueError("connect_timeout must be positive")

        try:
            parsed_connection_string = urlsplit(connection_string)
            ssl_modes = parse_qs(parsed_connection_string.query).get("sslmode", [])
            valid_uri = (
                parsed_connection_string.scheme in {"postgres", "postgresql"}
                and parsed_connection_string.hostname is not None
                and bool(parsed_connection_string.username)
                and bool(parsed_connection_string.password)
                and parsed_connection_string.path not in {"", "/"}
                and parsed_connection_string.port is not None
                and not parsed_connection_string.fragment
            )
        except ValueError:
            raise ValueError("Invalid PostgreSQL connection string") from None

        if not valid_uri:
            raise ValueError("Invalid PostgreSQL connection string") from None

        if ssl_modes != ["verify-full"]:
            raise ValueError("PostgreSQL connections require sslmode=verify-full")

        if sslrootcert and not Path(sslrootcert).is_file():
            raise ValueError("O certificado CA PostgreSQL configurado não existe")
        self.__sslrootcert = sslrootcert
        self.__connection_string = connection_string
        self.__connect_timeout = connect_timeout

    def __repr__(self) -> str:
        return "PostgresDatabase(role='fi_app', connection_string='<redacted>')"

    @contextmanager
    def owner_transaction(self, owner_id: UUID | str) -> Iterator[Connection[Any]]:
        """Yield an RLS-scoped transaction for a trusted authenticated owner.

        Callers must resolve ``owner_id`` from the server-side auth principal;
        never pass an owner identifier directly from an HTTP request.
        """
        try:
            authenticated_owner_id = UUID(str(owner_id))
        except (AttributeError, TypeError, ValueError):
            raise ValueError("owner_id must be a valid UUID") from None

        try:
            import psycopg
        except ImportError as exc:  # pragma: no cover - depends on installation extra
            raise RuntimeError(
                "PostgreSQL support is optional; install financial-interpreter[postgres]"
            ) from exc

        try:
            connection = psycopg.connect(
                self.__connection_string,
                connect_timeout=self.__connect_timeout,
                **({"sslrootcert": self.__sslrootcert} if self.__sslrootcert else {}),
            )
        except psycopg.Error:
            raise PostgresConnectionError(
                "PostgreSQL connection failed; connection details were redacted"
            ) from None

        with connection:
            connection.execute("SET LOCAL ROLE fi_app")
            connection.execute(
                "SELECT set_config('app.owner_id', %s, true)",
                (str(authenticated_owner_id),),
            )
            yield connection
