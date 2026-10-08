"""Explicit smoke check for the synthetic Supabase Auth account."""

from __future__ import annotations

import json
import stat
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from dotenv import dotenv_values

from .supabase_auth import SupabaseAccessTokenVerifier

_ENV_PATH = Path(".env.postgres-test")
_MAX_AUTH_RESPONSE_BYTES = 65_536


class SupabaseAuthSmokeError(RuntimeError):
    """The synthetic Supabase Auth smoke check could not complete safely."""


class _RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def verify_test_account(
    env_path: str | Path = _ENV_PATH, *, opener: Any = None
) -> None:
    """Sign in with the synthetic test account and verify its access token.

    This helper deliberately prints no email, password, JWT, or owner ID. It
    accepts only a reserved ``@example.com`` identity and refuses a test env
    file readable by group/other users.
    """
    path = Path(env_path)
    try:
        if not path.is_file() or stat.S_IMODE(path.stat().st_mode) != 0o600:
            raise SupabaseAuthSmokeError(
                "The test environment file must exist with permissions 0600"
            )
        values = dotenv_values(path)
    except SupabaseAuthSmokeError:
        raise
    except OSError:
        raise SupabaseAuthSmokeError(
            "Could not read the test environment file"
        ) from None

    auth_url = _required(values, "SUPABASE_AUTH_URL").rstrip("/")
    publishable_key = _required(values, "SUPABASE_AUTH_PUBLISHABLE_KEY")
    email = _required(values, "SUPABASE_TEST_AUTH_EMAIL")
    password = _required(values, "SUPABASE_TEST_AUTH_PASSWORD")
    if not email.casefold().endswith("@example.com"):
        raise SupabaseAuthSmokeError("The Auth smoke account must use @example.com")

    try:
        parsed = urlsplit(auth_url)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            raise SupabaseAuthSmokeError("The configured Auth URL is invalid")
        client = opener or build_opener(_RejectRedirects())
        verifier = SupabaseAccessTokenVerifier(
            auth_url,
            publishable_key,
            issuer=values.get("SUPABASE_AUTH_ISSUER") or None,
            opener=client,
        )
        request = Request(
            f"{auth_url}/auth/v1/token?grant_type=password",
            data=json.dumps({"email": email, "password": password}).encode("utf-8"),
            headers={
                "apikey": publishable_key,
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with client.open(request, timeout=10) as response:
            if response.status != 200:
                raise SupabaseAuthSmokeError("Supabase sign-in did not succeed")
            body = response.read(_MAX_AUTH_RESPONSE_BYTES + 1)
        if len(body) > _MAX_AUTH_RESPONSE_BYTES:
            raise SupabaseAuthSmokeError("Supabase Auth response was too large")
        payload = json.loads(body)
        access_token = (
            payload.get("access_token") if isinstance(payload, dict) else None
        )
        if not isinstance(access_token, str) or not access_token:
            raise SupabaseAuthSmokeError("Supabase did not return an access token")
        verifier.verify(access_token)
    except SupabaseAuthSmokeError:
        raise
    except Exception:
        raise SupabaseAuthSmokeError(
            "Supabase Auth verification failed; check the synthetic account and project settings"
        ) from None


def _required(values: dict[str, str | None], key: str) -> str:
    value = values.get(key)
    if not isinstance(value, str) or not value.strip():
        raise SupabaseAuthSmokeError(f"Missing {key} in the test environment file")
    return value.strip()


def main() -> None:
    try:
        verify_test_account()
    except SupabaseAuthSmokeError as error:
        print(str(error))
        raise SystemExit(1) from None
    print("Supabase Auth verification passed for the synthetic test account")


if __name__ == "__main__":
    main()
