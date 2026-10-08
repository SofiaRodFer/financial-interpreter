"""Adaptador de leitura do Drive para a prova isolada com conta de teste."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import unquote, urlsplit

from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

from financial_interpreter.infrastructure.keychain import SecretStore

GOOGLE_DRIVE_METADATA_READONLY_SCOPE = "https://www.googleapis.com/auth/drive.metadata.readonly"
GOOGLE_DRIVE_FULL_SCOPE = "https://www.googleapis.com/auth/drive"
GOOGLE_DRIVE_TEST_TOKEN_KEY = "google-drive-test-oauth-token"
GOOGLE_DRIVE_TEST_WRITE_TOKEN_KEY = "google-drive-test-write-oauth-token"
_FOLDER_ID = re.compile(r"^[A-Za-z0-9_-]{1,256}$")
_DRIVE_FIELDS = (
    "id,name,mimeType,trashed,driveId,webViewLink,"
    "capabilities(canListChildren,canAddChildren)"
)
_CHILD_FIELDS = (
    "nextPageToken,files(id,name,mimeType,size,modifiedTime,parents,webViewLink)"
)


class DriveAuthorizationError(RuntimeError):
    """A autorização do Google Drive não pode ser usada neste momento."""


class DriveAccessError(RuntimeError):
    """A pasta não pode ser lida com a conexão de teste atual."""


class DriveReadOnlyPort(Protocol):
    def account_identity(self) -> dict[str, str]: ...

    def get_folder(self, folder_id: str) -> dict[str, Any]: ...

    def list_children(
        self, folder_id: str, page_token: str | None = None
    ) -> dict[str, Any]: ...


class GoogleDriveReadOnlyClient:
    """Fachada estreita: metadados da raiz e filhos diretos, sem baixar bytes."""

    def __init__(self, drive_resource: Any) -> None:
        self._drive = drive_resource

    def account_identity(self) -> dict[str, str]:
        try:
            response = self._drive.about().get(
                fields="user(emailAddress,permissionId)"
            ).execute()
            user = response.get("user", {})
            email = user.get("emailAddress", "")
            subject_id = user.get("permissionId", "")
        except Exception as error:
            raise _safe_drive_error(error, "Não foi possível identificar a conta Google") from error
        if not isinstance(email, str) or "@" not in email:
            raise DriveAccessError("A API do Drive não informou o e-mail da conta conectada")
        if not isinstance(subject_id, str) or not subject_id:
            raise DriveAccessError("A API do Drive não informou o identificador da conta conectada")
        return {"email": email.strip().casefold(), "subject_id": subject_id}

    def get_folder(self, folder_id: str) -> dict[str, Any]:
        safe_id = normalize_drive_folder_reference(folder_id)
        try:
            return self._drive.files().get(
                fileId=safe_id,
                fields=_DRIVE_FIELDS,
                supportsAllDrives=True,
            ).execute()
        except Exception as error:
            raise _safe_drive_error(error, "Não foi possível ler a pasta de teste") from error

    def list_children(
        self, folder_id: str, page_token: str | None = None
    ) -> dict[str, Any]:
        safe_id = normalize_drive_folder_reference(folder_id)
        query = f"'{safe_id}' in parents and trashed = false"
        try:
            result = self._drive.files().list(
                q=query,
                pageSize=50,
                pageToken=page_token or None,
                orderBy="name",
                fields=_CHILD_FIELDS,
                supportsAllDrives=True,
                includeItemsFromAllDrives=True,
                spaces="drive",
            ).execute()
        except Exception as error:
            raise _safe_drive_error(error, "Não foi possível listar a pasta de teste") from error
        files = result.get("files", [])
        if not isinstance(files, list):
            raise DriveAccessError("A resposta do Drive não contém uma lista de arquivos válida")
        # Revalidar no cliente protege contra erro de consulta ou resposta inesperada.
        safe_files = [
            item for item in files
            if isinstance(item, dict) and safe_id in item.get("parents", [])
        ]
        return {
            "files": safe_files,
            "nextPageToken": result.get("nextPageToken"),
        }


class GoogleDriveOAuthProvider:
    """OAuth Desktop com token serializado somente no SecretStore do sistema."""

    def __init__(
        self,
        secrets: SecretStore,
        *,
        flow_factory: Callable[..., Any] = InstalledAppFlow.from_client_secrets_file,
        credential_factory: Callable[..., Credentials] = Credentials.from_authorized_user_info,
        drive_builder: Callable[..., Any] = build,
    ) -> None:
        self.secrets = secrets
        self.flow_factory = flow_factory
        self.credential_factory = credential_factory
        self.drive_builder = drive_builder

    def authorize(
        self,
        credentials_file: str | Path,
        *,
        allow_interactive: bool = True,
        force_interactive: bool = False,
        scopes: list[str] | None = None,
        token_key: str = GOOGLE_DRIVE_TEST_TOKEN_KEY,
        client_factory: Callable[[Any], Any] | None = None,
    ) -> tuple[str, GoogleDriveReadOnlyClient]:
        requested_scopes = scopes or [GOOGLE_DRIVE_METADATA_READONLY_SCOPE]
        if not requested_scopes or any(
            not scope.startswith("https://www.googleapis.com/auth/drive")
            for scope in requested_scopes
        ):
            raise ValueError("O provedor OAuth aceita somente escopos da API Google Drive")
        path = Path(credentials_file).expanduser().resolve()
        if not path.is_file():
            raise DriveAuthorizationError(
                "Arquivo de cliente OAuth Desktop não encontrado. Configure GOOGLE_DRIVE_TEST_CLIENT_FILE."
            )
        try:
            cached_token = (
                None
                if force_interactive
                else self.secrets.get(token_key)
            )
            credentials: Credentials | None = None
            if cached_token:
                try:
                    token_info = json.loads(cached_token)
                    credentials = self.credential_factory(
                        token_info, scopes=requested_scopes
                    )
                except (json.JSONDecodeError, TypeError, ValueError):
                    credentials = None
            if credentials is not None and not credentials.has_scopes(
                requested_scopes
            ):
                credentials = None
            if credentials is not None and credentials.expired and credentials.refresh_token:
                try:
                    credentials.refresh(GoogleAuthRequest())
                except Exception as error:
                    if not allow_interactive:
                        raise DriveAuthorizationError(
                            "A autorização expirou. Reconecte a conta de teste."
                        ) from error
                    credentials = None
            if credentials is None or not credentials.valid:
                if not allow_interactive:
                    raise DriveAuthorizationError(
                        "A conta de teste precisa ser reconectada antes de listar a pasta"
                    )
                flow = self.flow_factory(
                    str(path), scopes=requested_scopes
                )
                credentials = flow.run_local_server(
                    port=0,
                    open_browser=True,
                    timeout_seconds=300,
                    prompt="select_account",
                    access_type="offline",
                )
            if not credentials.valid:
                raise DriveAuthorizationError("O Google não concluiu uma autorização válida")
            drive = self.drive_builder(
                "drive", "v3", credentials=credentials, cache_discovery=False
            )
            factory = client_factory or GoogleDriveReadOnlyClient
            return credentials.to_json(), factory(drive)
        except DriveAuthorizationError:
            raise
        except Exception as error:
            raise DriveAuthorizationError(
                "Não foi possível autorizar o Drive. Confira o cliente OAuth Desktop e tente novamente."
            ) from error


def normalize_drive_folder_reference(value: str) -> str:
    """Aceita um ID ou link de pasta do Drive; rejeita outras URLs/hosts."""
    raw = value.strip()
    if not raw:
        raise ValueError("Informe o ID ou link da pasta de teste")
    if "://" not in raw:
        candidate = raw
    else:
        parsed = urlsplit(raw)
        if parsed.scheme != "https" or parsed.hostname not in {
            "drive.google.com", "www.drive.google.com"
        }:
            raise ValueError("Use um link https://drive.google.com/drive/folders/... ou cole o ID da pasta")
        path_parts = [unquote(part) for part in parsed.path.split("/") if part]
        try:
            folder_index = path_parts.index("folders")
            candidate = path_parts[folder_index + 1]
        except (ValueError, IndexError) as error:
            raise ValueError("O link não parece apontar para uma pasta do Google Drive") from error
    if not _FOLDER_ID.fullmatch(candidate):
        raise ValueError("O ID da pasta contém caracteres não permitidos")
    return candidate


def _safe_drive_error(error: Exception, fallback: str) -> DriveAccessError:
    status = getattr(getattr(error, "resp", None), "status", None)
    if status == 401:
        return DriveAccessError("A autorização expirou. Reconecte a conta de teste")
    if status == 403:
        return DriveAccessError("A conta de teste não tem permissão para ler esta pasta")
    if status == 404:
        return DriveAccessError("A pasta não existe ou não foi compartilhada com a conta de teste")
    return DriveAccessError(fallback)


__all__ = [
    "GOOGLE_DRIVE_FULL_SCOPE",
    "GOOGLE_DRIVE_METADATA_READONLY_SCOPE",
    "GOOGLE_DRIVE_TEST_TOKEN_KEY",
    "GOOGLE_DRIVE_TEST_WRITE_TOKEN_KEY",
    "DriveAccessError",
    "DriveAuthorizationError",
    "DriveReadOnlyPort",
    "GoogleDriveOAuthProvider",
    "GoogleDriveReadOnlyClient",
    "normalize_drive_folder_reference",
]
