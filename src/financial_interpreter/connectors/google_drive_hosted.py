"""Build a server-side Google Drive client from an OCI Vault OAuth grant."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

from .google_drive import (
    GOOGLE_DRIVE_FULL_SCOPE,
    GoogleDriveReadOnlyClient,
)


class GoogleDriveHostedAuthorizationError(RuntimeError):
    """The hosted OAuth grant is missing, stale, or belongs to another account."""


class GoogleDriveHostedClientFactory:
    """Validate a stored refresh grant before returning a Drive v3 resource."""

    def __init__(
        self,
        *,
        credentials_factory: Callable[..., Any] = Credentials.from_authorized_user_info,
        request_factory: Callable[[], Any] = GoogleAuthRequest,
        drive_builder: Callable[..., Any] = build,
        identity_client_factory: Callable[[Any], Any] = GoogleDriveReadOnlyClient,
    ) -> None:
        self._credentials_factory = credentials_factory
        self._request_factory = request_factory
        self._drive_builder = drive_builder
        self._identity_client_factory = identity_client_factory

    def create(
        self,
        token_json: str,
        *,
        expected_email: str,
        expected_subject_id: str,
    ) -> Any:
        try:
            token_info = json.loads(token_json)
            if not isinstance(token_info, dict):
                raise TypeError("OAuth token must be an object")
        except Exception:  # noqa: BLE001 - parsing errors must not expose credential data.
            raise GoogleDriveHostedAuthorizationError(
                "A credencial hospedada do Drive está inválida"
            ) from None

        stored_scopes = token_info.get("scopes", [])
        if isinstance(stored_scopes, str):
            stored_scopes = stored_scopes.split()
        if (
            not isinstance(stored_scopes, (list, tuple))
            or GOOGLE_DRIVE_FULL_SCOPE not in stored_scopes
        ):
            raise GoogleDriveHostedAuthorizationError(
                "A credencial hospedada não tem o escopo ou a identidade esperados"
            )

        try:
            credentials = self._credentials_factory(token_info)
        except Exception:  # noqa: BLE001 - token parsing errors must not expose credential data.
            raise GoogleDriveHostedAuthorizationError(
                "A credencial hospedada do Drive está inválida"
            ) from None

        if (
            not isinstance(expected_email, str)
            or "@" not in expected_email
            or not isinstance(expected_subject_id, str)
            or not expected_subject_id.strip()
            or not getattr(credentials, "refresh_token", None)
        ):
            raise GoogleDriveHostedAuthorizationError(
                "A credencial hospedada não tem o escopo ou a identidade esperados"
            )

        try:
            if not credentials.has_scopes([GOOGLE_DRIVE_FULL_SCOPE]):
                raise GoogleDriveHostedAuthorizationError(
                    "A credencial hospedada não tem o escopo ou a identidade esperados"
                )
            if credentials.expired:
                credentials.refresh(self._request_factory())
            if not credentials.valid:
                raise ValueError
            drive_resource = self._drive_builder(
                "drive", "v3", credentials=credentials, cache_discovery=False
            )
            identity = self._identity_client_factory(drive_resource).account_identity()
        except GoogleDriveHostedAuthorizationError:
            raise
        except Exception:  # noqa: BLE001 - Google SDK errors may contain request details.
            raise GoogleDriveHostedAuthorizationError(
                "Não foi possível validar a autorização hospedada do Drive"
            ) from None

        actual_email = identity.get("email") if isinstance(identity, dict) else None
        actual_subject_id = (
            identity.get("subject_id") if isinstance(identity, dict) else None
        )
        if (
            not isinstance(actual_email, str)
            or actual_email.strip().casefold() != expected_email.strip().casefold()
            or actual_subject_id != expected_subject_id
        ):
            raise GoogleDriveHostedAuthorizationError(
                "A autorização do Drive pertence a outra conta Google"
            )
        return drive_resource


__all__ = [
    "GoogleDriveHostedAuthorizationError",
    "GoogleDriveHostedClientFactory",
]
