from __future__ import annotations

import base64
import binascii
import json
import math
import time
from collections.abc import Mapping
from http.client import HTTPException as HTTPClientException
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import UUID

from ..modules.authentication import AuthenticatedPrincipal, AuthenticationError

_MAX_TOKEN_LENGTH = 16_384
_MAX_USER_RESPONSE_BYTES = 65_536


class _RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class SupabaseAccessTokenVerifier:
    """Verify JWT claims locally and ask Supabase Auth to verify its signature.

    The Auth ``/user`` endpoint is used instead of handling signing secrets in
    this application. It supports projects using either asymmetric keys or the
    legacy shared-key signing configuration without exposing that signing key.
    """

    __slots__ = ("__allowed_owner", "__auth_url", "__issuer", "__opener", "__publishable_key", "__timeout")

    def __init__(
        self,
        auth_url: str,
        publishable_key: str,
        *,
        issuer: str | None = None,
        allowed_owner_id: str | None = None,
        timeout: float = 5.0,
        opener: Any | None = None,
    ) -> None:
        normalized_url = auth_url.rstrip("/")
        try:
            parsed = urlsplit(normalized_url)
            valid_url = (
                parsed.scheme == "https"
                and bool(parsed.hostname)
                and parsed.username is None
                and parsed.password is None
                and parsed.path in {"", "/"}
                and not parsed.query
                and not parsed.fragment
            )
        except ValueError:
            valid_url = False
        if not valid_url:
            raise ValueError("Supabase Auth URL must be an HTTPS project URL")
        if not publishable_key or not publishable_key.strip():
            raise ValueError("Supabase publishable key is required")
        if timeout <= 0:
            raise ValueError("Auth timeout must be positive")

        expected_issuer = issuer or f"{normalized_url}/auth/v1"
        issuer_parts = urlsplit(expected_issuer)
        if (
            issuer_parts.scheme != "https"
            or not issuer_parts.hostname
            or issuer_parts.username is not None
            or issuer_parts.password is not None
            or issuer_parts.query
            or issuer_parts.fragment
        ):
            raise ValueError("Supabase Auth issuer must be an HTTPS URL")

        self.__allowed_owner = UUID(allowed_owner_id) if allowed_owner_id else None
        self.__auth_url = normalized_url
        self.__issuer = expected_issuer.rstrip("/")
        self.__publishable_key = publishable_key
        self.__timeout = timeout
        self.__opener = opener or build_opener(_RejectRedirects())

    def verify(self, access_token: str) -> AuthenticatedPrincipal:
        if not access_token or len(access_token) > _MAX_TOKEN_LENGTH:
            raise AuthenticationError("Invalid access token")
        claims = self._decode_claims(access_token)
        subject = self._validate_claims(claims)
        user = self._load_authenticated_user(access_token)
        authenticated_user_id = self._user_id(user)
        if authenticated_user_id != subject:
            raise AuthenticationError("Token subject does not match authenticated user")
        if self.__allowed_owner is not None and subject != self.__allowed_owner:
            raise AuthenticationError("Account is not authorized for this application")
        return AuthenticatedPrincipal(owner_id=subject)

    @staticmethod
    def _decode_claims(access_token: str) -> Mapping[str, Any]:
        parts = access_token.split(".")
        if len(parts) != 3 or any(not part for part in parts):
            raise AuthenticationError("Invalid access token")
        try:
            encoded_claims = parts[1].encode("ascii")
            payload = base64.b64decode(
                encoded_claims + b"=" * (-len(encoded_claims) % 4),
                altchars=b"-_",
                validate=True,
            )
            claims = json.loads(payload)
        except (binascii.Error, UnicodeEncodeError, ValueError, json.JSONDecodeError):
            raise AuthenticationError("Invalid access token") from None
        if not isinstance(claims, dict):
            raise AuthenticationError("Invalid access token")
        return claims

    def _validate_claims(self, claims: Mapping[str, Any]) -> UUID:
        if claims.get("iss") != self.__issuer:
            raise AuthenticationError("Invalid token issuer")
        audience = claims.get("aud")
        if not (
            audience == "authenticated"
            or isinstance(audience, list)
            and "authenticated" in audience
        ):
            raise AuthenticationError("Invalid token audience")
        if claims.get("role") != "authenticated":
            raise AuthenticationError("Invalid token role")

        expiration = claims.get("exp")
        if (
            isinstance(expiration, bool)
            or not isinstance(expiration, (int, float))
            or not math.isfinite(expiration)
        ):
            raise AuthenticationError("Invalid token expiration")
        if expiration <= time.time():
            raise AuthenticationError("Expired access token")

        not_before = claims.get("nbf")
        if not_before is not None:
            if (
                isinstance(not_before, bool)
                or not isinstance(not_before, (int, float))
                or not math.isfinite(not_before)
            ):
                raise AuthenticationError("Invalid token activation time")
            if not_before > time.time():
                raise AuthenticationError("Access token is not active")

        try:
            return UUID(str(claims.get("sub")))
        except (AttributeError, TypeError, ValueError):
            raise AuthenticationError("Invalid token subject") from None

    def _load_authenticated_user(self, access_token: str) -> Mapping[str, Any]:
        request = Request(
            f"{self.__auth_url}/auth/v1/user",
            headers={
                "apikey": self.__publishable_key,
                "Authorization": f"Bearer {access_token}",
                "Accept": "application/json",
            },
            method="GET",
        )
        try:
            with self.__opener.open(request, timeout=self.__timeout) as response:
                if getattr(response, "status", 200) != 200:
                    raise AuthenticationError("Supabase rejected the access token")
                payload = response.read(_MAX_USER_RESPONSE_BYTES + 1)
        except AuthenticationError:
            raise
        except (HTTPError, URLError, TimeoutError, OSError, HTTPClientException):
            raise AuthenticationError("Supabase Auth verification failed") from None

        if len(payload) > _MAX_USER_RESPONSE_BYTES:
            raise AuthenticationError("Invalid Supabase Auth response")
        try:
            user = json.loads(payload)
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise AuthenticationError("Invalid Supabase Auth response") from None
        if not isinstance(user, dict):
            raise AuthenticationError("Invalid Supabase Auth response")
        remote_audience = user.get("aud")
        if remote_audience is not None and remote_audience != "authenticated":
            raise AuthenticationError("Invalid Supabase Auth audience")
        remote_role = user.get("role")
        if remote_role is not None and remote_role != "authenticated":
            raise AuthenticationError("Invalid Supabase Auth role")
        return user

    @staticmethod
    def _user_id(user: Mapping[str, Any]) -> UUID:
        try:
            return UUID(str(user.get("id")))
        except (AttributeError, TypeError, ValueError):
            raise AuthenticationError("Invalid Supabase Auth user") from None
