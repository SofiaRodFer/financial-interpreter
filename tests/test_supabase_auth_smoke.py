import base64
import json
import stat
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from financial_interpreter.infrastructure.supabase_auth_smoke import (
    SupabaseAuthSmokeError,
    verify_test_account,
)


class FakeResponse:
    status = 200

    def __init__(self, payload):
        self.payload = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def read(self, _limit):
        return self.payload


class FakeOpener:
    def __init__(self, token_payload, user_id):
        self.token_payload = token_payload
        self.user_id = str(user_id)
        self.calls = []

    def open(self, request, timeout):
        self.calls.append((request, timeout))
        if request.full_url.endswith("/auth/v1/token?grant_type=password"):
            return FakeResponse(self.token_payload)
        return FakeResponse({"id": self.user_id})


class SupabaseAuthSmokeTests(unittest.TestCase):
    def test_synthetic_password_login_then_auth_user_verification(self):
        owner_id = uuid4()
        auth_url = "https://synthetic.supabase.co"
        issuer = f"{auth_url}/auth/v1"
        token = _jwt(
            {
                "iss": issuer,
                "aud": "authenticated",
                "role": "authenticated",
                "sub": str(owner_id),
                "exp": (datetime.now(UTC) + timedelta(minutes=5)).timestamp(),
            }
        )
        opener = FakeOpener({"access_token": token}, owner_id)

        with TemporaryDirectory() as directory:
            env_file = Path(directory) / ".env.postgres-test"
            _write_env(env_file, auth_url=auth_url, issuer=issuer)
            verify_test_account(env_file, opener=opener)

        self.assertEqual(len(opener.calls), 2)
        login_request, timeout = opener.calls[0]
        self.assertEqual(timeout, 10)
        self.assertEqual(
            login_request.get_header("Apikey"), "synthetic-publishable-key"
        )
        self.assertEqual(
            json.loads(login_request.data.decode("utf-8")),
            {
                "email": "fi-auth-test@example.com",
                "password": "synthetic-test-password",
            },
        )
        self.assertIn("/auth/v1/user", opener.calls[1][0].full_url)
        self.assertEqual(
            opener.calls[1][0].get_header("Authorization"),
            f"Bearer {token}",
        )

    def test_refuses_test_env_file_with_broad_permissions_before_network(self):
        opener = FakeOpener({}, uuid4())
        with TemporaryDirectory() as directory:
            env_file = Path(directory) / ".env.postgres-test"
            _write_env(env_file)
            env_file.chmod(0o644)
            with self.assertRaisesRegex(SupabaseAuthSmokeError, "permissions 0600"):
                verify_test_account(env_file, opener=opener)
        self.assertEqual(opener.calls, [])

    def test_refuses_non_example_identity_before_network(self):
        opener = FakeOpener({}, uuid4())
        with TemporaryDirectory() as directory:
            env_file = Path(directory) / ".env.postgres-test"
            _write_env(env_file, email="real@example.net")
            with self.assertRaisesRegex(SupabaseAuthSmokeError, "@example.com"):
                verify_test_account(env_file, opener=opener)
        self.assertEqual(opener.calls, [])

    def test_hides_remote_error_details(self):
        class FailingOpener:
            def open(self, _request, timeout):
                raise RuntimeError("remote response exposed synthetic-test-password")

        with TemporaryDirectory() as directory:
            env_file = Path(directory) / ".env.postgres-test"
            _write_env(env_file)
            with self.assertRaises(SupabaseAuthSmokeError) as raised:
                verify_test_account(env_file, opener=FailingOpener())
        self.assertNotIn("synthetic-test-password", str(raised.exception))


def _write_env(
    path: Path,
    *,
    auth_url: str = "https://synthetic.supabase.co",
    issuer: str | None = None,
    email: str = "fi-auth-test@example.com",
) -> None:
    path.write_text(
        "\n".join(
            (
                f"SUPABASE_AUTH_URL={auth_url}",
                f"SUPABASE_AUTH_ISSUER={issuer or f'{auth_url}/auth/v1'}",
                "SUPABASE_AUTH_PUBLISHABLE_KEY=synthetic-publishable-key",
                f"SUPABASE_TEST_AUTH_EMAIL={email}",
                "SUPABASE_TEST_AUTH_PASSWORD=synthetic-test-password",
                "",
            )
        ),
        encoding="utf-8",
    )
    path.chmod(stat.S_IRUSR | stat.S_IWUSR)


def _jwt(claims: dict[str, object]) -> str:
    encoded = base64.urlsafe_b64encode(json.dumps(claims).encode("utf-8"))
    return f"e30.{encoded.decode('ascii').rstrip('=')}.signature"
