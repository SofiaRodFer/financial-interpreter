from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID


class AuthenticationError(Exception):
    """An access token could not be verified as an authenticated user."""


@dataclass(frozen=True)
class AuthenticatedPrincipal:
    """Identity established by the server-side token verifier."""

    owner_id: UUID


class AccessTokenVerifier(Protocol):
    def verify(self, access_token: str) -> AuthenticatedPrincipal: ...


class APIAuthenticationMiddleware:
    """Require a verified Supabase user for every API request."""

    def __init__(self, app: Any, verifier: AccessTokenVerifier) -> None:
        self._app = app
        self._verifier = verifier

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http" or not self._is_api_path(scope):
            await self._app(scope, receive, send)
            return

        token = self._bearer_token(scope)
        if token is None:
            await self._unauthorized(send)
            return

        try:
            principal = await asyncio.to_thread(self._verifier.verify, token)
        except Exception:
            # Auth and network errors deliberately share the same public response.
            await self._unauthorized(send)
            return

        state = scope.setdefault("state", {})
        state["principal"] = principal
        await self._app(scope, receive, send)

    @staticmethod
    def _is_api_path(scope: dict[str, Any]) -> bool:
        path = scope.get("path", "")
        return path == "/api" or path.startswith("/api/")

    @staticmethod
    def _bearer_token(scope: dict[str, Any]) -> str | None:
        values = [
            value
            for name, value in scope.get("headers", ())
            if name.lower() == b"authorization"
        ]
        if len(values) != 1:
            return None
        authorization = values[0].decode("latin-1")
        scheme, separator, value = authorization.partition(" ")
        if not separator or scheme.casefold() != "bearer" or not value:
            return None
        if value.strip() != value or any(character.isspace() for character in value):
            return None
        return value

    @staticmethod
    async def _unauthorized(send: Callable[..., Any]) -> None:
        body = json.dumps({"detail": "Not authenticated"}).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode("ascii")),
                    (b"www-authenticate", b"Bearer"),
                    (b"cache-control", b"no-store"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
