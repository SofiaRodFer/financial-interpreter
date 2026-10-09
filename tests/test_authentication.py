import asyncio
import base64
import io
import json
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import UUID

from financial_interpreter.api.app import create_app
from financial_interpreter.bootstrap.settings import Settings
from financial_interpreter.infrastructure.keychain import MemorySecretStore
from financial_interpreter.infrastructure.supabase_auth import (
    SupabaseAccessTokenVerifier,
)
from financial_interpreter.modules.authentication import (
    APIAuthenticationMiddleware,
    AuthenticatedPrincipal,
    AuthenticationError,
)

OWNER_ID = UUID("b4df7e3f-1c25-4c55-94f8-c4ea3db14a19")


def token_with_claims(**overrides):
    claims = {
        "iss": "https://synthetic-project.supabase.co/auth/v1",
        "aud": "authenticated",
        "role": "authenticated",
        "sub": str(OWNER_ID),
        "exp": int(time.time()) + 600,
    }
    claims.update(overrides)

    def encode(value):
        return (
            base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()
        )

    return (
        f"{encode({'alg': 'ES256', 'typ': 'JWT'})}.{encode(claims)}.synthetic-signature"
    )


class _Response(io.BytesIO):
    def __init__(self, value, *, status=200):
        super().__init__(json.dumps(value).encode())
        self.status = status


class _AuthOpener:
    def __init__(self, value, *, status=200):
        self.response = _Response(value, status=status)
        self.requests = []
        self.timeout = None

    def open(self, request, *, timeout):
        self.requests.append(request)
        self.timeout = timeout
        return self.response


class SupabaseAccessTokenVerifierTests(unittest.TestCase):
    def verifier(self, response=None, *, status=200, opener=None):
        return SupabaseAccessTokenVerifier(
            "https://synthetic-project.supabase.co",
            "synthetic-publishable-key",
            opener=opener
            or _AuthOpener(
                response or {"id": str(OWNER_ID), "aud": "authenticated"}, status=status
            ),
        )

    def test_checks_claims_then_asks_supabase_to_verify_signature(self):
        opener = _AuthOpener(
            {"id": str(OWNER_ID), "aud": "authenticated", "role": "authenticated"}
        )
        verifier = self.verifier(opener=opener)

        principal = verifier.verify(token_with_claims())

        self.assertEqual(principal, AuthenticatedPrincipal(owner_id=OWNER_ID))
        self.assertEqual(len(opener.requests), 1)
        request = opener.requests[0]
        self.assertEqual(
            request.full_url, "https://synthetic-project.supabase.co/auth/v1/user"
        )
        self.assertTrue(request.get_header("Authorization").startswith("Bearer "))
        self.assertEqual(request.get_header("Apikey"), "synthetic-publishable-key")
        self.assertEqual(opener.timeout, 5.0)

    def test_personal_mode_rejects_a_different_verified_account(self):
        for allowed, accepted in [(str(OWNER_ID), True),
                                  ("f81e9c8a-0774-48a3-9887-3cb4b4882cc4", False)]:
            opener = _AuthOpener({"id": str(OWNER_ID)})
            verifier = SupabaseAccessTokenVerifier(
                "https://synthetic-project.supabase.co", "synthetic-key",
                allowed_owner_id=allowed, opener=opener)
            if accepted:
                self.assertEqual(verifier.verify(token_with_claims()).owner_id, OWNER_ID)
            else:
                with self.assertRaises(AuthenticationError):
                    verifier.verify(token_with_claims())
            self.assertEqual(len(opener.requests), 1)

    def test_rejects_claims_before_network_verification(self):
        cases = (
            {"iss": "https://attacker.invalid/auth/v1"},
            {"aud": "anon"},
            {"role": "service_role"},
            {"sub": "not-a-uuid"},
            {"exp": int(time.time()) - 1},
        )
        for claims in cases:
            with self.subTest(claims=claims):
                opener = _AuthOpener({"id": str(OWNER_ID)})
                with self.assertRaises(AuthenticationError):
                    self.verifier(opener=opener).verify(token_with_claims(**claims))
                self.assertEqual(opener.requests, [])

    def test_requires_remote_user_to_match_verified_subject(self):
        other_user_id = "f81e9c8a-0774-48a3-9887-3cb4b4882cc4"
        with self.assertRaises(AuthenticationError):
            self.verifier({"id": other_user_id}).verify(token_with_claims())

    def test_rejects_auth_failures_without_returning_provider_body(self):
        with self.assertRaises(AuthenticationError):
            self.verifier({"message": "synthetic provider error"}, status=401).verify(
                token_with_claims()
            )

    def test_requires_https_project_url_and_nonempty_publishable_key(self):
        with self.assertRaises(ValueError):
            SupabaseAccessTokenVerifier("http://project.supabase.co", "synthetic-key")
        with self.assertRaises(ValueError):
            SupabaseAccessTokenVerifier("https://project.supabase.co", " ")


class _TokenVerifier:
    def verify(self, token):
        if token != "valid-synthetic-token":
            raise AuthenticationError("invalid")
        return AuthenticatedPrincipal(owner_id=OWNER_ID)


class APIAuthenticationMiddlewareTests(unittest.TestCase):
    def call(self, *, path="/api/private", authorization=None):
        calls = []
        messages = []

        async def downstream(scope, _receive, send):
            calls.append(scope.get("state", {}).get("principal"))
            await send({"type": "http.response.start", "status": 204, "headers": []})
            await send({"type": "http.response.body", "body": b""})

        scope = {"type": "http", "path": path, "headers": [], "state": {}}
        if authorization is not None:
            scope["headers"].append((b"authorization", authorization.encode("ascii")))

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            messages.append(message)

        asyncio.run(
            APIAuthenticationMiddleware(downstream, _TokenVerifier())(
                scope, receive, send
            )
        )
        return messages, calls

    def test_protects_api_paths_and_sets_only_verified_principal_on_scope(self):
        messages, calls = self.call(authorization="Bearer valid-synthetic-token")
        self.assertEqual(messages[0]["status"], 204)
        self.assertEqual(calls, [AuthenticatedPrincipal(owner_id=OWNER_ID)])

    def test_rejects_missing_malformed_and_invalid_bearer_tokens(self):
        for authorization in (
            None,
            "Basic credentials",
            "Bearer ",
            "Bearer invalid-token",
        ):
            with self.subTest(authorization=authorization):
                messages, calls = self.call(authorization=authorization)
                self.assertEqual(messages[0]["status"], 401)
                self.assertEqual(
                    messages[0]["headers"][0], (b"content-type", b"application/json")
                )
                self.assertEqual(calls, [])

    def test_rejects_duplicate_authorization_headers(self):
        scope = {
            "headers": [
                (b"authorization", b"Bearer valid-synthetic-token"),
                (b"authorization", b"Bearer another-token"),
            ]
        }
        self.assertIsNone(APIAuthenticationMiddleware._bearer_token(scope))

    def test_does_not_authenticate_non_api_assets(self):
        messages, calls = self.call(path="/static/app.js")
        self.assertEqual(messages[0]["status"], 204)
        self.assertEqual(calls, [None])

    def test_create_app_installs_authentication_middleware_when_configured(self):
        with TemporaryDirectory() as directory:
            settings = Settings(database_path=Path(directory) / "synthetic.sqlite3")
            with patch(
                "financial_interpreter.api.app.Settings.from_env", return_value=settings
            ):
                app = create_app(
                    secret_store=MemorySecretStore(),
                    auth_verifier=_TokenVerifier(),
                )

        self.assertTrue(
            any(item.cls is APIAuthenticationMiddleware for item in app.user_middleware)
        )
