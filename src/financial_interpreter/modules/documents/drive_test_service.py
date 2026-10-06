"""Prova Drive somente leitura: conta dedicada, raiz fixa e nenhum download."""

from __future__ import annotations

import re
import sqlite3
import threading
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from ...connectors.google_drive import (
    GOOGLE_DRIVE_METADATA_READONLY_SCOPE,
    GOOGLE_DRIVE_TEST_TOKEN_KEY,
    DriveAccessError,
    DriveAuthorizationError,
    GoogleDriveOAuthProvider,
    normalize_drive_folder_reference,
)
from ...infrastructure.database import DocumentsDatabase
from ...secrets import SecretStore

_CONNECTION_ID = "google-drive-test-account"
_ROOT_ID = "google-drive-test-root"
_EXPECTED_EMAIL = re.compile(r"^[^\s@]{1,128}@[^\s@]{1,128}$")


class DriveTestNotReady(RuntimeError):
    """Schema, cliente OAuth ou conexão ainda não está pronta."""


class DriveTestConflict(RuntimeError):
    """A configuração mudou durante a conexão ou outra tentativa está ativa."""


class DriveTestService:
    def __init__(
        self,
        database: DocumentsDatabase,
        secrets: SecretStore,
        credentials_file: Callable[[], str | Path],
        oauth_provider: Any | None = None,
        expected_email: Callable[[], str | None] | None = None,
    ) -> None:
        self.database = database
        self.secrets = secrets
        self.credentials_file = credentials_file
        self.oauth_provider = oauth_provider or GoogleDriveOAuthProvider(secrets)
        self.expected_email = expected_email or (lambda: None)
        self._lock = threading.Lock()
        self._attempts: dict[str, dict[str, Any]] = {}

    def is_ready(self) -> bool:
        if not self.database.path.is_file():
            return False
        try:
            with closing(
                sqlite3.connect(f"{self.database.path.as_uri()}?mode=ro", uri=True)
            ) as connection:
                tables = {
                    row[0]
                    for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
            return {"google_connections", "drive_roots"}.issubset(tables)
        except sqlite3.Error:
            return False

    def status(self) -> dict[str, Any]:
        client_file = Path(self.credentials_file()).expanduser()
        expected_email = self.expected_email()
        expected_email = expected_email.strip().casefold() if expected_email else None
        ready = self.is_ready()
        if not ready:
            return {
                "ready": False,
                "client_configured": client_file.is_file(),
                "connected": False,
                "expected_email": expected_email,
                "revision": 0,
                "scope": "read_only",
                "scope_url": GOOGLE_DRIVE_METADATA_READONLY_SCOPE,
                "message": "Execute financial-interpreter init-documents para preparar a conexão de teste.",
            }
        with closing(self.database.connect()) as connection:
            row = connection.execute(
                """SELECT c.display_email,c.status,c.revision,r.folder_id,r.display_name
                   FROM google_connections c LEFT JOIN drive_roots r
                     ON r.connection_id=c.id AND r.root_kind='test_archive' AND r.active=1
                   WHERE c.id=?""",
                (_CONNECTION_ID,),
            ).fetchone()
        if row is None:
            return {
                "ready": True,
                "client_configured": client_file.is_file(),
                "connected": False,
                "expected_email": expected_email,
                "revision": 0,
                "scope": "read_only",
                "scope_url": GOOGLE_DRIVE_METADATA_READONLY_SCOPE,
                "message": "Configure a conta e a pasta dedicada para iniciar a prova de leitura.",
            }
        token_available = bool(self.secrets.get(GOOGLE_DRIVE_TEST_TOKEN_KEY))
        connected = (
            row["status"] == "connected" and bool(row["folder_id"]) and token_available
        )
        return {
            "ready": True,
            "client_configured": client_file.is_file(),
            "connected": connected,
            "status": row["status"],
            "token_available": token_available,
            "expected_email": expected_email,
            "account_email": row["display_email"],
            "root_folder_id": row["folder_id"],
            "root_name": row["display_name"],
            "revision": int(row["revision"]),
            "scope": "read_only",
            "scope_url": GOOGLE_DRIVE_METADATA_READONLY_SCOPE,
            "message": "Conectado em modo somente leitura à raiz de teste." if connected else "Reconecte a conta de teste.",
        }

    def start_connection(
        self,
        *,
        expected_email: str,
        folder_reference: str,
        expected_revision: int,
    ) -> dict[str, str]:
        if not self.is_ready():
            raise DriveTestNotReady(
                "Atualize o acervo com financial-interpreter init-documents para habilitar o teste do Drive"
            )
        credentials_file = Path(self.credentials_file()).expanduser()
        if not credentials_file.is_file():
            raise DriveAuthorizationError(
                "Configure o caminho local do cliente OAuth Desktop em GOOGLE_DRIVE_TEST_CLIENT_FILE"
            )
        normalized_email = expected_email.strip().casefold()
        if not _EXPECTED_EMAIL.fullmatch(normalized_email):
            raise ValueError("Informe o e-mail exato da conta Google dedicada de teste")
        folder_id = normalize_drive_folder_reference(folder_reference)
        current = self.status()
        if current["revision"] != expected_revision:
            raise DriveTestConflict(
                "A configuração do Drive mudou; recarregue a página antes de conectar"
            )
        with self._lock:
            if any(item["status"] in {"authorizing", "verifying"} for item in self._attempts.values()):
                raise DriveTestConflict("Já existe uma tentativa de conexão em andamento")
            operation_id = str(uuid4())
            self._attempts[operation_id] = {
                "id": operation_id,
                "status": "authorizing",
                "message": "Aguardando a autorização da conta Google de teste…",
                "result": None,
            }
        worker = threading.Thread(
            target=self._run_connection,
            args=(operation_id, normalized_email, folder_id, expected_revision),
            name="drive-test-oauth",
            daemon=True,
        )
        worker.start()
        return {"operation_id": operation_id, "status": "authorizing"}

    def get_attempt(self, operation_id: str) -> dict[str, Any] | None:
        with self._lock:
            attempt = self._attempts.get(operation_id)
            return dict(attempt) if attempt else None

    def _run_connection(
        self,
        operation_id: str,
        expected_email: str,
        folder_id: str,
        expected_revision: int,
    ) -> None:
        try:
            self._set_attempt(
                operation_id,
                status="authorizing",
                message="Autorize a conta dedicada no navegador que será aberto…",
            )
            token_json, client = self.oauth_provider.authorize(
                self.credentials_file(), force_interactive=True
            )
            self._set_attempt(
                operation_id,
                status="verifying",
                message="Conferindo a conta, a pasta e a listagem somente leitura…",
            )
            identity = client.account_identity()
            account_email = identity["email"].strip().casefold()
            if account_email != expected_email:
                raise DriveAccessError(
                    "A conta autorizada não corresponde ao e-mail dedicado informado. Nenhum token foi salvo."
                )
            root = client.get_folder(folder_id)
            _validate_root(root, folder_id)
            children = client.list_children(folder_id)
            root_name = str(root.get("name") or "Pasta de teste")
            previous_token = self.secrets.get(GOOGLE_DRIVE_TEST_TOKEN_KEY)
            self._store_token(token_json)
            try:
                self._persist_connection(
                    identity=identity,
                    account_email=account_email,
                    folder_id=folder_id,
                    root_name=root_name,
                    expected_revision=expected_revision,
                )
            except Exception:
                # Não deixar metadados de conexão sem token nem substituir um
                # token funcional se a revisão local ficou obsoleta.
                if previous_token is None:
                    self.secrets.delete(GOOGLE_DRIVE_TEST_TOKEN_KEY)
                else:
                    self.secrets.set(GOOGLE_DRIVE_TEST_TOKEN_KEY, previous_token)
                raise
            result = {
                "account_email": account_email,
                "root_name": root_name,
                "root_folder_id": folder_id,
                "direct_children_checked": len(children["files"]),
                "read_only": True,
            }
            self._set_attempt(
                operation_id,
                status="succeeded",
                message="A conta e a raiz de teste foram verificadas. Nenhum arquivo foi alterado.",
                result=result,
            )
        except Exception as error:  # noqa: BLE001 - background job must return a safe terminal status.
            safe_message = str(error) if isinstance(error, (DriveTestConflict, DriveTestNotReady, DriveAuthorizationError, DriveAccessError, ValueError)) else "Falha ao verificar a conta ou a pasta de teste. Confira a autorização e as permissões."
            self._set_attempt(operation_id, status="failed", message=safe_message)

    def _persist_connection(
        self,
        *,
        identity: dict[str, str],
        account_email: str,
        folder_id: str,
        root_name: str,
        expected_revision: int,
    ) -> None:
        now = datetime.now(UTC).isoformat(timespec="seconds")
        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                current = connection.execute(
                    "SELECT revision FROM google_connections WHERE id=?",
                    (_CONNECTION_ID,),
                ).fetchone()
                actual_revision = int(current["revision"]) if current else 0
                if actual_revision != expected_revision:
                    raise DriveTestConflict(
                        "A configuração mudou durante a autorização. Recarregue e tente novamente."
                    )
                next_revision = actual_revision + 1
                if current:
                    connection.execute(
                        """UPDATE google_connections SET google_subject_id=?,display_email=?,
                           capability_mode='read_only_test',token_key_ref=?,status='connected',
                           revision=?,updated_at=? WHERE id=?""",
                        (
                            identity["subject_id"], account_email,
                            GOOGLE_DRIVE_TEST_TOKEN_KEY, next_revision, now, _CONNECTION_ID,
                        ),
                    )
                else:
                    connection.execute(
                        """INSERT INTO google_connections
                           (id,google_subject_id,display_email,capability_mode,token_key_ref,
                            status,revision,created_at,updated_at)
                           VALUES(?,?,?,'read_only_test',?,'connected',1,?,?)""",
                        (
                            _CONNECTION_ID, identity["subject_id"], account_email,
                            GOOGLE_DRIVE_TEST_TOKEN_KEY, now, now,
                        ),
                    )
                root = connection.execute(
                    "SELECT revision FROM drive_roots WHERE id=?", (_ROOT_ID,)
                ).fetchone()
                root_revision = int(root["revision"]) + 1 if root else 1
                connection.execute(
                    """INSERT INTO drive_roots
                       (id,connection_id,folder_id,root_kind,display_name,active,revision,created_at,updated_at)
                       VALUES(?,?,?,'test_archive',?,1,?,?,?)
                       ON CONFLICT(id) DO UPDATE SET folder_id=excluded.folder_id,
                         display_name=excluded.display_name,active=1,revision=excluded.revision,
                         updated_at=excluded.updated_at""",
                    (
                        _ROOT_ID, _CONNECTION_ID, folder_id, root_name,
                        root_revision, now, now,
                    ),
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    def list_children(self, *, page_token: str | None = None) -> dict[str, Any]:
        if page_token is not None and len(page_token) > 2048:
            raise ValueError("O token da próxima página é longo demais")
        if not self.is_ready():
            raise DriveTestNotReady("A migração de conexão do Drive ainda não foi aplicada")
        with closing(self.database.connect()) as connection:
            row = connection.execute(
                """SELECT c.display_email,c.google_subject_id,c.status,r.folder_id,r.display_name
                   FROM google_connections c JOIN drive_roots r ON r.connection_id=c.id
                   WHERE c.id=? AND c.status='connected' AND r.root_kind='test_archive' AND r.active=1""",
                (_CONNECTION_ID,),
            ).fetchone()
        if row is None:
            raise DriveTestNotReady("Conecte primeiro a conta e a pasta de teste")
        token_json, client = self.oauth_provider.authorize(
            self.credentials_file(), allow_interactive=False
        )
        identity = client.account_identity()
        if (
            identity["email"].strip().casefold() != row["display_email"]
            or identity["subject_id"] != row["google_subject_id"]
        ):
            raise DriveAuthorizationError(
                "A identidade OAuth mudou. Reconecte a conta de teste antes de listar arquivos."
            )
        root = client.get_folder(row["folder_id"])
        _validate_root(root, row["folder_id"])
        listing = client.list_children(row["folder_id"], page_token)
        self._store_token(token_json)
        items = [_safe_child(item) for item in listing["files"]]
        return {
            "root_name": row["display_name"],
            "items": items,
            "next_page_token": listing.get("nextPageToken"),
        }

    def _store_token(self, token_json: str) -> None:
        try:
            self.secrets.set(GOOGLE_DRIVE_TEST_TOKEN_KEY, token_json)
        except Exception as error:  # noqa: BLE001 - hide OS Keychain details from HTTP/UI.
            raise DriveAuthorizationError(
                "Não foi possível guardar a autorização no Keychain deste Mac"
            ) from error

    def _set_attempt(
        self,
        operation_id: str,
        *,
        status: str,
        message: str,
        result: dict[str, Any] | None = None,
    ) -> None:
        with self._lock:
            attempt = self._attempts.get(operation_id)
            if attempt is not None:
                attempt.update(status=status, message=message, result=result)


def _validate_root(root: dict[str, Any], expected_folder_id: str) -> None:
    capabilities = root.get("capabilities")
    if (
        root.get("id") != expected_folder_id
        or root.get("mimeType") != "application/vnd.google-apps.folder"
        or root.get("trashed") is True
        or not isinstance(capabilities, dict)
        or capabilities.get("canListChildren") is not True
    ):
        raise DriveAccessError(
            "A raiz informada não é uma pasta de teste acessível para listagem"
        )


def _safe_child(item: dict[str, Any]) -> dict[str, Any]:
    size = item.get("size")
    try:
        size_bytes = int(size) if size is not None else None
    except (TypeError, ValueError):
        size_bytes = None
    return {
        "id": str(item.get("id") or ""),
        "name": str(item.get("name") or "Arquivo sem nome"),
        "mime_type": str(item.get("mimeType") or "application/octet-stream"),
        "size_bytes": size_bytes,
        "modified_time": item.get("modifiedTime"),
    }


__all__ = [
    "DriveTestConflict",
    "DriveTestNotReady",
    "DriveTestService",
]
