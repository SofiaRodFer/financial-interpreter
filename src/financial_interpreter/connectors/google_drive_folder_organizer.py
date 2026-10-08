"""Resolve managed folder paths and move verified blobs under a fixed Drive root."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from .google_drive import normalize_drive_folder_reference
from .google_drive_blob_store import _BLOB_HASH_PROPERTY, DriveStoredBlob

_FOLDER_MIME = "application/vnd.google-apps.folder"
_FIELDS = "id,name,mimeType,parents,trashed,capabilities,appProperties,size"
_LIST_FIELDS = f"nextPageToken,files({_FIELDS})"
_MAX_PATH_DEPTH = 12
_MAX_FOLDER_NAME_LENGTH = 120
_TEST_CONTAINER_PROPERTY = "financialInterpreterFolderTestRun"


class DriveFolderOperationError(RuntimeError):
    """A folder or move operation failed or crossed its configured Drive root."""


class DriveFolderConflict(DriveFolderOperationError):
    """The Drive state no longer matches the approved operation snapshot."""


@dataclass(frozen=True)
class DriveFolderReference:
    root_folder_id: str
    folder_id: str
    relative_path: tuple[str, ...]
    test_container_id: str | None = None


class GoogleDriveFolderOrganizer:
    """Create deterministic child folders and move blobs only below one root."""

    def __init__(self, drive_resource: Any, root_folder_id: str) -> None:
        self._drive = drive_resource
        self.root_folder_id = normalize_drive_folder_reference(root_folder_id)

    def ensure_path(
        self,
        segments: tuple[str, ...] | list[str],
        *,
        test_run_id: str | None = None,
        before_write: Callable[[], None] | None = None,
    ) -> DriveFolderReference:
        normalized = normalize_folder_path(segments)
        safe_test_id = (
            _normalize_test_id(test_run_id) if test_run_id is not None else None
        )
        if safe_test_id is not None:
            expected_container = f"financial-interpreter-organizer-test-{safe_test_id}"
            if normalized[0] != expected_container:
                raise ValueError(
                    "A pasta raiz da prova não corresponde ao identificador"
                )
        self._require_folder(self.root_folder_id, require_add_children=True)
        parent_id = self.root_folder_id
        test_container_id: str | None = None
        for index, segment in enumerate(normalized):
            marker = (
                {"appProperties": {_TEST_CONTAINER_PROPERTY: safe_test_id}}
                if index == 0 and safe_test_id is not None
                else None
            )
            parent_id = self._ensure_child_folder(
                parent_id, segment, marker=marker, before_write=before_write
            )
            if index == 0 and safe_test_id is not None:
                test_container_id = parent_id
        return DriveFolderReference(
            self.root_folder_id, parent_id, normalized, test_container_id
        )

    def trash_test_container(
        self, container: DriveFolderReference, run_id: str
    ) -> dict[str, Any]:
        safe_run_id = _normalize_test_id(run_id)
        expected_name = f"financial-interpreter-organizer-test-{safe_run_id}"
        if (
            container.root_folder_id != self.root_folder_id
            or not container.relative_path
            or container.relative_path[0] != expected_name
            or container.test_container_id is None
        ):
            raise DriveFolderOperationError("A pasta não pertence à prova sintética")
        container_id = container.test_container_id
        metadata = self._get(container_id)
        app_properties = metadata.get("appProperties")
        if (
            metadata.get("name") != expected_name
            or metadata.get("parents") != [self.root_folder_id]
            or not isinstance(app_properties, Mapping)
            or app_properties.get(_TEST_CONTAINER_PROPERTY) != safe_run_id
        ):
            raise DriveFolderOperationError(
                "A pasta não corresponde ao marcador da prova"
            )
        if metadata.get("trashed") is True:
            return metadata
        capabilities = metadata.get("capabilities")
        if isinstance(capabilities, Mapping) and capabilities.get("canTrash") is False:
            raise DriveFolderOperationError(
                "A conta não pode enviar a pasta sintética à lixeira"
            )
        try:
            self._drive.files().update(
                fileId=container_id,
                body={"trashed": True},
                supportsAllDrives=True,
                fields=_FIELDS,
            ).execute()
        except Exception:
            after_error = self._get(container_id)
            if after_error.get("trashed") is not True:
                raise DriveFolderOperationError(
                    "Não foi possível enviar a pasta sintética à lixeira"
                ) from None
            return after_error
        trashed = self._get(container_id)
        if trashed.get("trashed") is not True:
            raise DriveFolderOperationError(
                "O Drive não confirmou a lixeira da pasta sintética"
            )
        return trashed

    def find_path(
        self, segments: tuple[str, ...] | list[str]
    ) -> DriveFolderReference | None:
        """Resolve an existing path without creating or changing Drive items."""
        normalized = normalize_folder_path(segments)
        parent_id = self.root_folder_id
        for segment in normalized:
            matches = self._list_child_folders(parent_id, segment)
            if not matches:
                return None
            if len(matches) != 1:
                raise DriveFolderConflict("Há pastas duplicadas no mesmo caminho")
            self._validate_folder(matches[0], parent_id)
            parent_id = str(matches[0]["id"])
        return DriveFolderReference(self.root_folder_id, parent_id, normalized)

    def verify_blob(self, blob: DriveStoredBlob) -> dict[str, Any]:
        """Read and validate a registered blob without changing its parent."""
        file_id = _file_id(blob.storage_key)
        metadata = self._get(file_id)
        parents = metadata.get("parents")
        if (
            metadata.get("id") != file_id
            or metadata.get("trashed") is True
            or metadata.get("mimeType") == _FOLDER_MIME
            or not isinstance(parents, list)
            or len(parents) != 1
        ):
            raise DriveFolderConflict(
                "O item não é um arquivo movível sob a raiz configurada"
            )
        if not self._folder_is_below_root(str(parents[0])):
            raise DriveFolderConflict("O arquivo está fora da raiz Drive configurada")
        app_properties = metadata.get("appProperties")
        if (
            not isinstance(app_properties, Mapping)
            or app_properties.get(_BLOB_HASH_PROPERTY) != blob.sha256
        ):
            raise DriveFolderConflict(
                "O arquivo não corresponde ao hash do blob registrado"
            )
        try:
            size = int(metadata.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        if metadata.get("name") != blob.name or size != blob.size_bytes:
            raise DriveFolderConflict(
                "Os metadados do arquivo não correspondem ao blob"
            )
        return metadata

    def verify_folder(self, folder_id: str) -> dict[str, Any]:
        """Read a folder's metadata only when it is the root or its descendant."""
        normalized_id = normalize_drive_folder_reference(folder_id)
        metadata = self._require_folder(normalized_id, require_add_children=False)
        if normalized_id != self.root_folder_id and not self._folder_is_below_root(
            normalized_id
        ):
            raise DriveFolderConflict("A pasta está fora da raiz Drive configurada")
        return metadata

    def move_blob(
        self,
        blob: DriveStoredBlob,
        destination: DriveFolderReference,
        *,
        expected_source_folder_id: str | None = None,
        before_write: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        if destination.root_folder_id != self.root_folder_id:
            raise DriveFolderConflict("O destino não pertence à raiz Drive configurada")
        if destination.relative_path:
            resolved_destination = self._resolve_existing_path(
                destination.relative_path
            )
        else:
            resolved_destination = self.root_folder_id
        if resolved_destination != destination.folder_id:
            raise DriveFolderConflict("O destino não corresponde ao caminho gerenciado")
        self._require_folder(resolved_destination, require_add_children=True)

        metadata = self.verify_blob(blob)
        file_id = _file_id(blob.storage_key)
        parents = metadata.get("parents")
        source_parent = str(parents[0])
        if destination.folder_id == file_id:
            raise DriveFolderConflict("Um arquivo não pode ser seu próprio destino")

        if source_parent == destination.folder_id:
            return dict(metadata)
        expected_source = (
            normalize_drive_folder_reference(expected_source_folder_id)
            if expected_source_folder_id is not None
            else None
        )
        if expected_source is not None and source_parent != expected_source:
            raise DriveFolderConflict(
                "O arquivo mudou de pasta desde a criação do plano"
            )
        capabilities = metadata.get("capabilities")
        if (
            not isinstance(capabilities, dict)
            or capabilities.get("canMoveItemWithinDrive") is not True
        ):
            raise DriveFolderOperationError(
                "A conta conectada não pode mover este arquivo"
            )
        self._require_folder(source_parent, require_add_children=False)

        if before_write is not None:
            before_write()
        try:
            moved = (
                self._drive.files()
                .update(
                    fileId=file_id,
                    addParents=destination.folder_id,
                    removeParents=source_parent,
                    supportsAllDrives=True,
                    fields=_FIELDS,
                )
                .execute()
            )
        except Exception:
            # The update may have succeeded while the response was lost. Read
            # back only the synthetic/ledger-owned file ID and reconcile state.
            moved = self._get(file_id)
            if moved.get("parents") != [destination.folder_id]:
                raise DriveFolderOperationError(
                    "O Drive não confirmou a movimentação; ela pode ser reconciliada por ID"
                ) from None

        confirmed = self._get(file_id)
        if (
            not isinstance(moved, dict)
            or moved.get("id") != file_id
            or moved.get("parents") != [destination.folder_id]
            or moved.get("trashed") is True
            or confirmed.get("id") != file_id
            or confirmed.get("parents") != [destination.folder_id]
            or confirmed.get("trashed") is True
        ):
            raise DriveFolderOperationError("O Drive não confirmou a pasta de destino")
        return confirmed

    def _ensure_child_folder(
        self,
        parent_id: str,
        name: str,
        *,
        marker: dict[str, Any] | None = None,
        before_write: Callable[[], None] | None = None,
    ) -> str:
        matches = self._list_child_folders(parent_id, name)
        if len(matches) > 1:
            raise DriveFolderOperationError("Há pastas duplicadas no mesmo caminho")
        if matches:
            folder = matches[0]
            self._validate_folder(folder, parent_id)
            if marker and folder.get("appProperties") != marker["appProperties"]:
                raise DriveFolderOperationError(
                    "A pasta sintética existente tem outro marcador"
                )
            return str(folder["id"])
        self._require_folder(parent_id, require_add_children=True)
        body: dict[str, Any] = {
            "name": name,
            "mimeType": _FOLDER_MIME,
            "parents": [parent_id],
        }
        if marker:
            body.update(marker)
        if before_write is not None:
            before_write()
        try:
            created = (
                self._drive.files()
                .create(
                    body=body,
                    supportsAllDrives=True,
                    fields=_FIELDS,
                )
                .execute()
            )
        except Exception:
            matches = self._list_child_folders(parent_id, name)
            if len(matches) == 1:
                self._validate_folder(matches[0], parent_id)
                if (
                    marker
                    and matches[0].get("appProperties") != marker["appProperties"]
                ):
                    raise DriveFolderOperationError(
                        "A pasta reconciliada tem outro marcador"
                    )
                return str(matches[0]["id"])
            raise DriveFolderOperationError(
                "Não foi possível criar ou reconciliar a pasta"
            ) from None
        if not isinstance(created, dict):
            raise DriveFolderOperationError(
                "O Drive retornou metadados de pasta inválidos"
            )
        self._validate_folder(created, parent_id)
        return str(created["id"])

    def _list_child_folders(self, parent_id: str, name: str) -> list[dict[str, Any]]:
        escaped_name = name.replace("\\", "\\\\").replace("'", "\\'")
        query = (
            f"'{parent_id}' in parents and name = '{escaped_name}' "
            f"and mimeType = '{_FOLDER_MIME}' and trashed = false"
        )
        page_token: str | None = None
        items: list[dict[str, Any]] = []
        try:
            while True:
                response = (
                    self._drive.files()
                    .list(
                        q=query,
                        pageSize=100,
                        pageToken=page_token,
                        fields=_LIST_FIELDS,
                        supportsAllDrives=True,
                        includeItemsFromAllDrives=True,
                        spaces="drive",
                    )
                    .execute()
                )
                files = response.get("files", [])
                if not isinstance(files, list):
                    raise DriveFolderOperationError(
                        "O Drive retornou uma lista inválida"
                    )
                items.extend(
                    item
                    for item in files
                    if isinstance(item, dict)
                    and item.get("name") == name
                    and item.get("mimeType") == _FOLDER_MIME
                    and item.get("trashed") is not True
                    and item.get("parents") == [parent_id]
                )
                page_token = response.get("nextPageToken")
                if not page_token:
                    return items
        except DriveFolderOperationError:
            raise
        except Exception:
            raise DriveFolderOperationError(
                "Não foi possível listar as pastas do caminho"
            ) from None

    def _folder_is_below_root(self, folder_id: str) -> bool:
        current_id = folder_id
        visited: set[str] = set()
        for _ in range(_MAX_PATH_DEPTH + 1):
            if current_id == self.root_folder_id:
                return True
            if current_id in visited:
                return False
            visited.add(current_id)
            metadata = self._get(current_id)
            if (
                metadata.get("mimeType") != _FOLDER_MIME
                or metadata.get("trashed") is True
            ):
                return False
            parents = metadata.get("parents")
            if not isinstance(parents, list) or len(parents) != 1:
                return False
            current_id = str(parents[0])
        return False

    def _resolve_existing_path(self, segments: tuple[str, ...]) -> str:
        if not segments or len(segments) > _MAX_PATH_DEPTH:
            raise DriveFolderOperationError("O caminho do destino não é válido")
        parent_id = self.root_folder_id
        for raw_segment in segments:
            segment = _normalize_segment(raw_segment)
            matches = self._list_child_folders(parent_id, segment)
            if len(matches) != 1:
                raise DriveFolderOperationError(
                    "O caminho do destino não é único ou não existe"
                )
            self._validate_folder(matches[0], parent_id)
            parent_id = str(matches[0]["id"])
        return parent_id

    def _require_folder(
        self, folder_id: str, *, require_add_children: bool
    ) -> dict[str, Any]:
        metadata = self._get(folder_id)
        if metadata.get("id") != folder_id or metadata.get("mimeType") != _FOLDER_MIME:
            raise DriveFolderOperationError("O item configurado não é uma pasta Drive")
        if metadata.get("trashed") is True:
            raise DriveFolderOperationError("A pasta configurada está na lixeira")
        if require_add_children:
            capabilities = metadata.get("capabilities")
            if (
                not isinstance(capabilities, dict)
                or capabilities.get("canAddChildren") is not True
            ):
                raise DriveFolderOperationError(
                    "A conta conectada não pode gravar nesta pasta"
                )
        return metadata

    def _validate_folder(self, metadata: dict[str, Any], parent_id: str) -> None:
        if (
            not metadata.get("id")
            or metadata.get("mimeType") != _FOLDER_MIME
            or metadata.get("trashed") is True
            or metadata.get("parents") != [parent_id]
        ):
            raise DriveFolderOperationError(
                "A pasta retornada não pertence ao caminho solicitado"
            )

    def _get(self, file_id: str) -> dict[str, Any]:
        try:
            metadata = (
                self._drive.files()
                .get(fileId=file_id, supportsAllDrives=True, fields=_FIELDS)
                .execute()
            )
        except Exception:
            raise DriveFolderOperationError(
                "Não foi possível verificar o item Drive pelo ID"
            ) from None
        if not isinstance(metadata, dict):
            raise DriveFolderOperationError("O Drive retornou metadados inválidos")
        return metadata


def _normalize_segment(value: str) -> str:
    if not isinstance(value, str):
        raise TypeError("Cada segmento do caminho precisa ser texto")
    segment = unicodedata.normalize("NFC", value).strip()
    if (
        not segment
        or segment in {".", ".."}
        or len(segment) > _MAX_FOLDER_NAME_LENGTH
        or "/" in segment
        or "\\" in segment
        or any(unicodedata.category(char).startswith("C") for char in segment)
    ):
        raise ValueError("O segmento do caminho Drive é inválido")
    return segment


def normalize_folder_path(segments: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    """Validate a nonempty path relative to the configured Drive root."""
    normalized = tuple(_normalize_segment(segment) for segment in segments)
    if not normalized or len(normalized) > _MAX_PATH_DEPTH:
        raise ValueError("O caminho deve ter de 1 a 12 pastas")
    return normalized


def _file_id(storage_key: str) -> str:
    if not isinstance(storage_key, str) or not storage_key.startswith("gdrive:"):
        raise DriveFolderOperationError("A referência de blob Drive é inválida")
    value = storage_key.removeprefix("gdrive:")
    if not re.fullmatch(r"[A-Za-z0-9_-]{5,256}", value):
        raise DriveFolderOperationError("A referência de blob Drive é inválida")
    return value


def _normalize_test_id(value: str) -> str:
    try:
        normalized = str(UUID(value))
    except (TypeError, ValueError, AttributeError):
        raise ValueError("O identificador da prova precisa ser um UUID") from None
    if normalized != value.casefold():
        raise ValueError("O identificador da prova deve estar normalizado")
    return normalized


__all__ = [
    "DriveFolderConflict",
    "DriveFolderOperationError",
    "DriveFolderReference",
    "GoogleDriveFolderOrganizer",
    "normalize_folder_path",
]
