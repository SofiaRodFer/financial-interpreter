from __future__ import annotations

import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from financial_interpreter.connectors.google_drive import (
    GOOGLE_DRIVE_FULL_SCOPE,
    GOOGLE_DRIVE_METADATA_READONLY_SCOPE,
    GOOGLE_DRIVE_TEST_TOKEN_KEY,
    GOOGLE_DRIVE_TEST_WRITE_TOKEN_KEY,
    GoogleDriveOAuthProvider,
    GoogleDriveReadOnlyClient,
    normalize_drive_folder_reference,
)
from financial_interpreter.infrastructure.database import DocumentsDatabase
from financial_interpreter.infrastructure.keychain import MemorySecretStore
from financial_interpreter.modules.documents.drive_routes import (
    create_drive_test_router,
)
from financial_interpreter.modules.documents.drive_test_service import DriveTestService


class _Request:
    def __init__(self, response: dict[str, Any]) -> None:
        self.response = response

    def execute(self) -> dict[str, Any]:
        return self.response


class _Files:
    def __init__(self) -> None:
        self.get_calls: list[dict[str, Any]] = []
        self.list_calls: list[dict[str, Any]] = []

    def get(self, **kwargs: Any) -> _Request:
        self.get_calls.append(kwargs)
        return _Request(
            {
                "id": kwargs["fileId"],
                "name": "Documentos de teste",
                "mimeType": "application/vnd.google-apps.folder",
                "trashed": False,
                "capabilities": {"canListChildren": True},
            }
        )

    def list(self, **kwargs: Any) -> _Request:
        self.list_calls.append(kwargs)
        root_id = kwargs["q"].split("'", 2)[1]
        return _Request(
            {
                "files": [
                    {
                        "id": "file-a",
                        "name": "a.pdf",
                        "mimeType": "application/pdf",
                        "parents": [root_id],
                    },
                    {
                        "id": "other",
                        "name": "fora.pdf",
                        "mimeType": "application/pdf",
                        "parents": ["different-root"],
                    },
                ],
                "nextPageToken": "next-page",
            }
        )


class _About:
    def get(self, **kwargs: Any) -> _Request:
        return _Request(
            {
                "user": {
                    "emailAddress": "drive-test@example.com",
                    "permissionId": "subject-1",
                }
            }
        )


class _Drive:
    def __init__(self) -> None:
        self.files_resource = _Files()

    def about(self) -> _About:
        return _About()

    def files(self) -> _Files:
        return self.files_resource


class _FakeClient:
    def __init__(
        self,
        email: str = "drive-test@example.com",
        *,
        can_list_children: bool = True,
        can_add_children: bool = True,
    ) -> None:
        self.email = email
        self.can_list_children = can_list_children
        self.can_add_children = can_add_children
        self.folder_ids: list[str] = []
        self.list_calls: list[tuple[str, str | None]] = []
        self.created_synthetic: dict[str, Any] | None = None
        self.trashed_synthetic = False
        self.organization_check: dict[str, Any] | None = None
        self.synthetic_files = self

    def account_identity(self) -> dict[str, str]:
        return {"email": self.email, "subject_id": "subject-1"}

    def get_folder(self, folder_id: str) -> dict[str, Any]:
        self.folder_ids.append(folder_id)
        return {
            "id": folder_id,
            "name": "Documentos de teste",
            "mimeType": "application/vnd.google-apps.folder",
            "trashed": False,
            "capabilities": {
                "canListChildren": self.can_list_children,
                "canAddChildren": self.can_add_children,
            },
        }

    def list_children(
        self, folder_id: str, page_token: str | None = None
    ) -> dict[str, Any]:
        self.list_calls.append((folder_id, page_token))
        return {
            "files": [
                {
                    "id": "file-a",
                    "name": "a.pdf",
                    "mimeType": "application/pdf",
                    "size": "42",
                }
            ],
            "nextPageToken": None,
        }

    def create_test_artifact(self, folder_id: str, run_id: str) -> dict[str, Any]:
        self.created_synthetic = {
            "id": "synthetic-test-id",
            "name": f"financial-interpreter-drive-test-{run_id}.pdf",
            "parents": [folder_id],
        }
        return self.created_synthetic

    def verify_test_artifact(
        self, folder_id: str, file_id: str, run_id: str
    ) -> dict[str, Any]:
        assert self.created_synthetic is not None
        assert folder_id in self.created_synthetic["parents"]
        assert file_id == self.created_synthetic["id"]
        assert run_id in self.created_synthetic["name"]
        return self.created_synthetic

    def verify_test_artifact_content(
        self, folder_id: str, file_id: str, run_id: str
    ) -> dict[str, Any]:
        self.verify_test_artifact(folder_id, file_id, run_id)
        return {
            "content_sha256": "a" * 64,
            "content_size_bytes": 256,
            "content_verified": True,
        }

    def verify_test_folder_roundtrip(
        self, folder_id: str, file_id: str, run_id: str
    ) -> dict[str, Any]:
        self.verify_test_artifact(folder_id, file_id, run_id)
        self.organization_check = {
            "id": file_id,
            "relative_path": ["Contas", "Energia sintetica", "2026", "09"],
            "moved_and_verified": True,
            "restored_to_root": True,
        }
        return self.organization_check

    def find_test_artifacts(self, folder_id: str, run_id: str) -> list[dict[str, Any]]:
        if (
            self.created_synthetic
            and folder_id in self.created_synthetic["parents"]
            and run_id in self.created_synthetic["name"]
        ):
            return [self.created_synthetic]
        return []

    def trash_test_artifact(
        self, folder_id: str, file_id: str, run_id: str
    ) -> dict[str, Any]:
        self.verify_test_artifact(folder_id, file_id, run_id)
        self.trashed_synthetic = True
        return {**self.created_synthetic, "trashed": True}


class _FakeOAuth:
    def __init__(self, client: _FakeClient) -> None:
        self.client = client
        self.allow_interactive: list[bool] = []
        self.force_interactive: list[bool] = []
        self.authorize_options: list[dict[str, Any]] = []

    def authorize(
        self,
        _path: str | Path,
        *,
        allow_interactive: bool = True,
        force_interactive: bool = False,
        **options: Any,
    ):
        self.allow_interactive.append(allow_interactive)
        self.force_interactive.append(force_interactive)
        self.authorize_options.append(options)
        return '{"token":"synthetic"}', self.client


class GoogleDriveConnectorTests(unittest.TestCase):
    def test_folder_reference_accepts_id_and_drive_folder_url_only(self):
        self.assertEqual(normalize_drive_folder_reference("Abc_123-z"), "Abc_123-z")
        self.assertEqual(
            normalize_drive_folder_reference(
                "https://drive.google.com/drive/folders/Abc_123-z?usp=sharing"
            ),
            "Abc_123-z",
        )
        for invalid in (
            "",
            "https://evil.example/folders/abc",
            "http://drive.google.com/drive/folders/abc",
            "https://drive.google.com/file/d/abc/view",
            "contains/slash",
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                normalize_drive_folder_reference(invalid)

    def test_drive_adapter_lists_direct_children_with_fixed_safe_query(self):
        drive = _Drive()
        client = GoogleDriveReadOnlyClient(drive)

        identity = client.account_identity()
        root = client.get_folder("root-id")
        listing = client.list_children("root-id", "page-2")

        self.assertEqual(
            identity, {"email": "drive-test@example.com", "subject_id": "subject-1"}
        )
        self.assertTrue(root["capabilities"]["canListChildren"])
        self.assertEqual([item["id"] for item in listing["files"]], ["file-a"])
        self.assertEqual(listing["nextPageToken"], "next-page")
        get_call = drive.files_resource.get_calls[0]
        self.assertEqual(get_call["fileId"], "root-id")
        self.assertTrue(get_call["supportsAllDrives"])
        list_call = drive.files_resource.list_calls[0]
        self.assertEqual(list_call["q"], "'root-id' in parents and trashed = false")
        self.assertEqual(list_call["pageToken"], "page-2")
        self.assertTrue(list_call["supportsAllDrives"])
        self.assertTrue(list_call["includeItemsFromAllDrives"])
        self.assertNotIn("alt", list_call)

    def test_oauth_uses_metadata_only_scope_and_forced_account_selection(self):
        with TemporaryDirectory() as directory:
            client_file = Path(directory) / "oauth-client.json"
            client_file.write_text('{"installed":{"client_id":"synthetic"}}')
            secrets = MemorySecretStore()
            secrets.set(GOOGLE_DRIVE_TEST_TOKEN_KEY, "stale-token")
            scopes_seen: list[list[str]] = []
            credential_factory_calls: list[bool] = []
            flow_instances: list[Any] = []

            class Credentials:
                valid = True
                expired = False
                refresh_token = None

                def to_json(self) -> str:
                    return '{"token":"new"}'

            class Flow:
                def run_local_server(self, **kwargs: Any) -> Credentials:
                    self.run_kwargs = kwargs
                    return Credentials()

            def flow_factory(_path: str, *, scopes: list[str]) -> Flow:
                scopes_seen.append(scopes)
                flow = Flow()
                flow_instances.append(flow)
                return flow

            def credential_factory(*_args: Any, **_kwargs: Any) -> Credentials:
                credential_factory_calls.append(True)
                return Credentials()

            provider = GoogleDriveOAuthProvider(
                secrets,
                flow_factory=flow_factory,
                credential_factory=credential_factory,
                drive_builder=lambda *_args, **_kwargs: _Drive(),
            )
            token, _client = provider.authorize(client_file, force_interactive=True)

            self.assertEqual(scopes_seen, [[GOOGLE_DRIVE_METADATA_READONLY_SCOPE]])
            self.assertEqual(credential_factory_calls, [])
            self.assertEqual(token, '{"token":"new"}')
            self.assertEqual(flow_instances[0].run_kwargs["prompt"], "select_account")
            self.assertEqual(flow_instances[0].run_kwargs["access_type"], "offline")
            self.assertEqual(secrets.get(GOOGLE_DRIVE_TEST_TOKEN_KEY), "stale-token")

    def test_oauth_uses_separate_full_drive_token_when_requested(self):
        with TemporaryDirectory() as directory:
            client_file = Path(directory) / "oauth-client.json"
            client_file.write_text('{"installed":{"client_id":"synthetic"}}')
            secrets = MemorySecretStore()
            secrets.set(GOOGLE_DRIVE_TEST_TOKEN_KEY, "read-only-token")
            scopes_seen: list[list[str]] = []

            class Credentials:
                valid = True
                expired = False
                refresh_token = None

                def to_json(self) -> str:
                    return '{"token":"write"}'

            class Flow:
                def run_local_server(self, **_kwargs: Any) -> Credentials:
                    return Credentials()

            provider = GoogleDriveOAuthProvider(
                secrets,
                flow_factory=lambda _path, *, scopes: (
                    scopes_seen.append(scopes) or Flow()
                ),
                drive_builder=lambda *_args, **_kwargs: _Drive(),
            )
            token, _client = provider.authorize(
                client_file,
                scopes=[GOOGLE_DRIVE_FULL_SCOPE],
                token_key=GOOGLE_DRIVE_TEST_WRITE_TOKEN_KEY,
                force_interactive=True,
            )

            self.assertEqual(scopes_seen, [[GOOGLE_DRIVE_FULL_SCOPE]])
            self.assertEqual(token, '{"token":"write"}')
            self.assertEqual(
                secrets.get(GOOGLE_DRIVE_TEST_TOKEN_KEY), "read-only-token"
            )
            self.assertIsNone(secrets.get(GOOGLE_DRIVE_TEST_WRITE_TOKEN_KEY))


class DriveTestServiceTests(unittest.TestCase):
    def _service(
        self,
        directory: str,
        client: _FakeClient,
        expected_email: str | None = None,
    ):
        credentials_file = Path(directory) / "desktop-client.json"
        credentials_file.write_text('{"installed":{"client_id":"synthetic"}}')
        database = DocumentsDatabase(Path(directory) / "financial.sqlite3")
        database.apply_migrations()
        secrets = MemorySecretStore()
        oauth = _FakeOAuth(client)
        service = DriveTestService(
            database,
            secrets,
            lambda: credentials_file,
            oauth,
            expected_email=lambda: expected_email,
        )
        return service, database, secrets, oauth

    def test_status_returns_normalized_expected_account_for_form_prefill(self):
        with TemporaryDirectory() as directory:
            service, _database, _secrets, _oauth = self._service(
                directory,
                _FakeClient(),
                " Drive-Test@Example.com ",
            )

            self.assertEqual(
                service.status()["expected_email"], "drive-test@example.com"
            )

    def _wait(self, service: DriveTestService, operation_id: str) -> dict[str, Any]:
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            attempt = service.get_attempt(operation_id)
            if attempt and attempt["status"] in {"succeeded", "failed"}:
                return attempt
            time.sleep(0.01)
        self.fail("A tentativa de conexão não terminou")

    def test_connect_persists_only_expected_account_and_lists_from_saved_root(self):
        with TemporaryDirectory() as directory:
            client = _FakeClient()
            service, _database, secrets, oauth = self._service(directory, client)
            result = service.start_connection(
                expected_email="drive-test@example.com",
                folder_reference="https://drive.google.com/drive/folders/test-root",
                expected_revision=0,
            )

            attempt = self._wait(service, result["operation_id"])
            self.assertEqual(attempt["status"], "succeeded")
            self.assertEqual(attempt["result"]["direct_children_checked"], 1)
            self.assertEqual(
                service.status()["account_email"], "drive-test@example.com"
            )
            self.assertEqual(service.status()["root_folder_id"], "test-root")
            self.assertEqual(
                secrets.get("google-drive-test-oauth-token"), '{"token":"synthetic"}'
            )

            listed = service.list_children(page_token="safe-next-page")
            self.assertEqual(listed["root_name"], "Documentos de teste")
            self.assertEqual(listed["items"][0]["size_bytes"], 42)
            self.assertEqual(client.list_calls[-1], ("test-root", "safe-next-page"))
            self.assertEqual(client.folder_ids[-1], "test-root")
            self.assertEqual(oauth.allow_interactive, [True, False])
            self.assertEqual(oauth.force_interactive, [True, False])

    def test_synthetic_file_test_creates_verifies_and_trashes_in_fixed_root(self):
        with TemporaryDirectory() as directory:
            client = _FakeClient()
            service, _database, secrets, oauth = self._service(directory, client)
            connect = service.start_connection(
                expected_email="drive-test@example.com",
                folder_reference="test-root",
                expected_revision=0,
            )
            self.assertEqual(
                self._wait(service, connect["operation_id"])["status"], "succeeded"
            )

            operation = service.start_synthetic_file_test(
                expected_revision=service.status()["revision"],
                confirm_write_scope=True,
                confirm_synthetic_file=True,
            )
            attempt = self._wait(service, operation["operation_id"])

            self.assertEqual(attempt["status"], "succeeded")
            self.assertTrue(attempt["result"]["trashed"])
            self.assertTrue(attempt["result"]["synthetic_content_verified"])
            self.assertTrue(attempt["result"]["synthetic_moved_and_verified"])
            self.assertTrue(attempt["result"]["synthetic_restored_to_root"])
            self.assertEqual(
                attempt["result"]["synthetic_organization_path"],
                ["Contas", "Energia sintetica", "2026", "09"],
            )
            self.assertEqual(len(attempt["result"]["synthetic_content_sha256"]), 64)
            self.assertEqual(client.created_synthetic["parents"], ["test-root"])
            self.assertTrue(client.trashed_synthetic)
            self.assertEqual(
                oauth.authorize_options[-1]["scopes"], [GOOGLE_DRIVE_FULL_SCOPE]
            )
            self.assertEqual(
                oauth.authorize_options[-1]["token_key"],
                GOOGLE_DRIVE_TEST_WRITE_TOKEN_KEY,
            )
            self.assertTrue(oauth.allow_interactive[-1])
            self.assertEqual(
                secrets.get(GOOGLE_DRIVE_TEST_WRITE_TOKEN_KEY), '{"token":"synthetic"}'
            )

    def test_synthetic_file_test_reuses_existing_write_authorization_without_prompt(
        self,
    ):
        with TemporaryDirectory() as directory:
            client = _FakeClient()
            service, _database, secrets, oauth = self._service(directory, client)
            connect = service.start_connection(
                expected_email="drive-test@example.com",
                folder_reference="test-root",
                expected_revision=0,
            )
            self.assertEqual(
                self._wait(service, connect["operation_id"])["status"], "succeeded"
            )
            secrets.set(GOOGLE_DRIVE_TEST_WRITE_TOKEN_KEY, '{"token":"existing"}')

            operation = service.start_synthetic_file_test(
                expected_revision=service.status()["revision"],
                confirm_write_scope=True,
                confirm_synthetic_file=True,
            )
            attempt = self._wait(service, operation["operation_id"])

            self.assertEqual(attempt["status"], "succeeded")
            self.assertFalse(oauth.allow_interactive[-1])

    def test_synthetic_file_test_requires_confirmations_and_folder_write_capability(
        self,
    ):
        with TemporaryDirectory() as directory:
            client = _FakeClient(can_add_children=False)
            service, _database, secrets, _oauth = self._service(directory, client)
            with self.assertRaisesRegex(ValueError, "Confirme"):
                service.start_synthetic_file_test(
                    expected_revision=0,
                    confirm_write_scope=True,
                    confirm_synthetic_file=False,
                )
            self.assertIsNone(client.created_synthetic)

            connect = service.start_connection(
                expected_email="drive-test@example.com",
                folder_reference="test-root",
                expected_revision=0,
            )
            self.assertEqual(
                self._wait(service, connect["operation_id"])["status"], "succeeded"
            )
            operation = service.start_synthetic_file_test(
                expected_revision=service.status()["revision"],
                confirm_write_scope=True,
                confirm_synthetic_file=True,
            )
            attempt = self._wait(service, operation["operation_id"])
            self.assertEqual(attempt["status"], "failed")
            self.assertIn("não pode adicionar", attempt["message"])
            self.assertIsNone(client.created_synthetic)
            self.assertIsNone(secrets.get(GOOGLE_DRIVE_TEST_WRITE_TOKEN_KEY))

    def test_mismatched_google_account_never_stores_token_or_connection(self):
        with TemporaryDirectory() as directory:
            service, database, secrets, _oauth = self._service(
                directory, _FakeClient("personal@example.com")
            )
            operation = service.start_connection(
                expected_email="drive-test@example.com",
                folder_reference="test-root",
                expected_revision=0,
            )
            attempt = self._wait(service, operation["operation_id"])
            self.assertEqual(attempt["status"], "failed")
            self.assertIn("não corresponde", attempt["message"])
            self.assertIsNone(secrets.get("google-drive-test-oauth-token"))
            with database.connect() as connection:
                self.assertEqual(
                    connection.execute(
                        "SELECT COUNT(*) FROM google_connections"
                    ).fetchone()[0],
                    0,
                )

    def test_inaccessible_folder_never_stores_token_or_connection(self):
        with TemporaryDirectory() as directory:
            service, database, secrets, _oauth = self._service(
                directory, _FakeClient(can_list_children=False)
            )
            operation = service.start_connection(
                expected_email="drive-test@example.com",
                folder_reference="test-root",
                expected_revision=0,
            )
            attempt = self._wait(service, operation["operation_id"])
            self.assertEqual(attempt["status"], "failed")
            self.assertIn("raiz informada", attempt["message"])
            self.assertIsNone(secrets.get("google-drive-test-oauth-token"))
            with database.connect() as connection:
                self.assertEqual(
                    connection.execute(
                        "SELECT COUNT(*) FROM google_connections"
                    ).fetchone()[0],
                    0,
                )

    def test_keychain_failure_does_not_leave_a_connected_database_record(self):
        with TemporaryDirectory() as directory:
            credentials_file = Path(directory) / "desktop-client.json"
            credentials_file.write_text('{"installed":{"client_id":"synthetic"}}')
            database = DocumentsDatabase(Path(directory) / "financial.sqlite3")
            database.apply_migrations()

            class FailingSecretStore(MemorySecretStore):
                def set(self, _key: str, _value: str) -> None:
                    raise OSError("synthetic Keychain failure")

            service = DriveTestService(
                database,
                FailingSecretStore(),
                lambda: credentials_file,
                _FakeOAuth(_FakeClient()),
            )
            operation = service.start_connection(
                expected_email="drive-test@example.com",
                folder_reference="test-root",
                expected_revision=0,
            )
            attempt = self._wait(service, operation["operation_id"])

            self.assertEqual(attempt["status"], "failed")
            self.assertIn("Keychain", attempt["message"])
            with database.connect() as connection:
                self.assertEqual(
                    connection.execute(
                        "SELECT COUNT(*) FROM google_connections"
                    ).fetchone()[0],
                    0,
                )

    def test_connection_rejects_stale_configuration_revision(self):
        with TemporaryDirectory() as directory:
            service, _database, _secrets, _oauth = self._service(
                directory, _FakeClient()
            )
            with self.assertRaisesRegex(RuntimeError, "mudou"):
                service.start_connection(
                    expected_email="drive-test@example.com",
                    folder_reference="test-root",
                    expected_revision=1,
                )


class DriveTestRouteTests(unittest.TestCase):
    def test_synthetic_file_route_checks_same_origin_and_sets_no_store(self):
        calls: list[dict[str, Any]] = []

        class Service:
            def start_synthetic_file_test(self, **kwargs: Any) -> dict[str, str]:
                calls.append(kwargs)
                return {"operation_id": "synthetic-operation", "status": "authorizing"}

        app = FastAPI()
        app.include_router(create_drive_test_router(Service()))
        client = TestClient(app)
        payload = {
            "expected_revision": 2,
            "confirm_write_scope": True,
            "confirm_synthetic_file": True,
        }

        denied = client.post(
            "/api/documents/drive-test/synthetic-file-test",
            json=payload,
            headers={"origin": "https://attacker.example"},
        )
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(calls, [])

        allowed = client.post(
            "/api/documents/drive-test/synthetic-file-test",
            json=payload,
            headers={"origin": "http://testserver"},
        )
        self.assertEqual(allowed.status_code, 202)
        self.assertEqual(allowed.headers["cache-control"], "no-store")
        self.assertTrue(calls[0]["confirm_write_scope"])
        self.assertTrue(calls[0]["confirm_synthetic_file"])


if __name__ == "__main__":
    unittest.main()
