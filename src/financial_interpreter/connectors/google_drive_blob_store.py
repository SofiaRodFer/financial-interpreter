"""Content-addressed document blobs stored below one configured Drive root."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, BinaryIO
from uuid import UUID

from googleapiclient.http import MediaIoBaseUpload

from ..infrastructure.file_store import (
    DEFAULT_MAX_BYTES,
    BlobIntegrityError,
    BlobStoreError,
    DocumentBlobStore,
    detect_supported_mime,
)
from .google_drive import normalize_drive_folder_reference

_BLOB_HASH_PROPERTY = "financialInterpreterBlobSha256"
_TEST_MARKER_PROPERTY = "financialInterpreterDriveTestRun"
_FIELDS = "id,name,mimeType,parents,size,trashed,appProperties,capabilities(canDownload)"
_LIST_FIELDS = f"nextPageToken,files({_FIELDS})"
_FILE_ID = re.compile(r"^[A-Za-z0-9_-]{1,256}$")
_TEST_NAME = re.compile(r"^financial-interpreter-drive-test-([0-9a-f-]{36})\.pdf$")
_MIME_SUFFIX = {
    "application/pdf": ".pdf",
    "application/xml": ".xml",
    "image/png": ".png",
    "image/jpeg": ".jpg",
}


@dataclass(frozen=True)
class DriveStoredBlob:
    sha256: str
    size_bytes: int
    detected_mime: str
    storage_key: str
    file_id: str
    name: str
    created: bool


class GoogleDriveBlobStore:
    """Drive adapter whose reads and writes are confined to a fixed folder ID.

    Normal uploads use a content-addressed name and app property. The optional
    ``test_run_id`` path exists only for the synthetic integration proof and
    can be reversibly trashed only while its run marker and root still match.
    """

    def __init__(
        self,
        drive_resource: Any,
        root_folder_id: str,
        *,
        max_bytes: int = DEFAULT_MAX_BYTES,
    ) -> None:
        if max_bytes <= 0:
            raise ValueError("max_bytes deve ser positivo")
        self._drive = drive_resource
        self.root_folder_id = normalize_drive_folder_reference(root_folder_id)
        self.max_bytes = max_bytes

    def put(
        self, source: BinaryIO, *, test_run_id: str | None = None
    ) -> DriveStoredBlob:
        safe_test_id = _normalize_test_run_id(test_run_id) if test_run_id else None
        self._require_writable_root()
        with TemporaryDirectory(prefix="financial-interpreter-drive-stage-") as staging:
            staged = DocumentBlobStore(
                Path(staging) / "blobs", max_bytes=self.max_bytes
            ).put(source)
            if safe_test_id and staged.detected_mime != "application/pdf":
                raise BlobIntegrityError("A prova sintética aceita somente PDF")
            existing = self._find_by_digest(staged.sha256, safe_test_id)
            if existing:
                if len(existing) != 1:
                    raise BlobStoreError(
                        "Há mais de um arquivo Drive com a mesma chave idempotente"
                    )
                reference = self._reference(existing[0], staged.sha256, staged.size_bytes)
                with self.open_verified(
                    reference.storage_key, reference.sha256, reference.size_bytes
                ):
                    pass
                return replace(reference, created=False)

            name = (
                f"financial-interpreter-drive-test-{safe_test_id}.pdf"
                if safe_test_id
                else f"document-{staged.sha256}{_MIME_SUFFIX[staged.detected_mime]}"
            )
            app_properties = {_BLOB_HASH_PROPERTY: staged.sha256}
            if safe_test_id:
                app_properties[_TEST_MARKER_PROPERTY] = safe_test_id
            try:
                with staged.path.open("rb") as content:
                    metadata = (
                        self._drive.files()
                        .create(
                            body={
                                "name": name,
                                "mimeType": staged.detected_mime,
                                "parents": [self.root_folder_id],
                                "appProperties": app_properties,
                            },
                            media_body=MediaIoBaseUpload(
                                content,
                                mimetype=staged.detected_mime,
                                chunksize=1024 * 1024,
                                resumable=True,
                            ),
                            supportsAllDrives=True,
                            fields=_FIELDS,
                        )
                        .execute()
                    )
            except Exception as error:
                # The request may have succeeded while its response was lost.
                reconciled = self._find_by_digest(staged.sha256, safe_test_id)
                if len(reconciled) == 1:
                    reference = self._reference(
                        reconciled[0], staged.sha256, staged.size_bytes
                    )
                    with self.open_verified(
                        reference.storage_key,
                        reference.sha256,
                        reference.size_bytes,
                    ):
                        pass
                    return replace(reference, created=False)
                raise BlobStoreError(
                    "Não foi possível confirmar a gravação do arquivo no Drive"
                ) from error

            if not isinstance(metadata, Mapping) or not self._matches_blob(
                metadata,
                staged.sha256,
                staged.size_bytes,
                staged.detected_mime,
                safe_test_id,
            ):
                raise BlobIntegrityError(
                    "O Drive não confirmou a localização e os metadados esperados do arquivo"
                )
            reference = self._reference(metadata, staged.sha256, staged.size_bytes)
            with self.open_verified(
                reference.storage_key, reference.sha256, reference.size_bytes
            ):
                pass
            return reference

    def open_verified(
        self, storage_key: str, expected_sha256: str, expected_size: int
    ) -> BinaryIO:
        file_id = _file_id_from_key(storage_key)
        if not re.fullmatch(r"[0-9a-f]{64}", expected_sha256) or not (
            0 < expected_size <= self.max_bytes
        ):
            raise BlobIntegrityError("A referência do blob Drive é inválida")
        metadata = self._get_file(file_id)
        if not self._matches_blob(
            metadata,
            expected_sha256,
            expected_size,
            str(metadata.get("mimeType") or ""),
            None,
        ):
            raise BlobIntegrityError(
                "O arquivo Drive não corresponde à raiz ou ao hash registrados"
            )
        capabilities = metadata.get("capabilities")
        if not isinstance(capabilities, Mapping) or capabilities.get("canDownload") is not True:
            raise BlobStoreError("A conta conectada não pode baixar o arquivo desta pasta")
        try:
            content = self._drive.files().get_media(
                fileId=file_id, supportsAllDrives=True
            ).execute()
        except Exception as error:
            raise BlobStoreError("Não foi possível ler o arquivo pelo ID do Drive") from error
        if not isinstance(content, bytes):
            raise BlobIntegrityError("O Drive retornou bytes em formato inválido")
        if len(content) != expected_size or hashlib.sha256(content).hexdigest() != expected_sha256:
            raise BlobIntegrityError("O conteúdo baixado do Drive falhou na verificação de integridade")
        try:
            actual_mime = detect_supported_mime(content[:16_384])
        except BlobStoreError as error:
            raise BlobIntegrityError("O conteúdo baixado do Drive não é um formato aceito") from error
        if actual_mime != metadata.get("mimeType"):
            raise BlobIntegrityError("O MIME detectado diverge dos metadados do Drive")
        return BytesIO(content)

    def find_test_artifacts(self, run_id: str) -> list[dict[str, Any]]:
        safe_run_id = _normalize_test_run_id(run_id)
        query = (
            f"'{self.root_folder_id}' in parents and appProperties has "
            f"{{ key='{_TEST_MARKER_PROPERTY}' and value='{safe_run_id}' }}"
        )
        items = self._list(query)
        return [
            _public_metadata(item)
            for item in items
            if _matches_test_artifact(item, self.root_folder_id, safe_run_id)
        ]

    def get_test_artifact(self, file_id: str, run_id: str) -> dict[str, Any]:
        safe_run_id = _normalize_test_run_id(run_id)
        metadata = self._get_file(_normalize_file_id(file_id))
        if not _matches_test_artifact(metadata, self.root_folder_id, safe_run_id):
            raise BlobIntegrityError("O item não corresponde à prova sintética desta pasta")
        return _public_metadata(metadata)

    def trash_test_artifact(self, file_id: str, run_id: str) -> dict[str, Any]:
        safe_run_id = _normalize_test_run_id(run_id)
        safe_file_id = _normalize_file_id(file_id)
        metadata = self._get_file(safe_file_id)
        if not _matches_test_artifact(
            metadata, self.root_folder_id, safe_run_id, allow_trashed=True
        ):
            raise BlobIntegrityError("O app recusou alterar um item fora da prova sintética")
        if metadata.get("trashed") is True:
            return _public_metadata(metadata)
        digest = str(metadata.get("appProperties", {}).get(_BLOB_HASH_PROPERTY) or "")
        size = _integer(metadata.get("size"))
        with self.open_verified(f"gdrive:{safe_file_id}", digest, size):
            pass
        try:
            result = (
                self._drive.files()
                .update(
                    fileId=safe_file_id,
                    body={"trashed": True},
                    supportsAllDrives=True,
                    fields=_FIELDS,
                )
                .execute()
            )
        except Exception as error:
            raise BlobStoreError("Não foi possível enviar o arquivo sintético à lixeira") from error
        if not isinstance(result, Mapping) or not _matches_test_artifact(
            result, self.root_folder_id, safe_run_id, allow_trashed=True
        ) or result.get("trashed") is not True:
            raise BlobIntegrityError("O Drive não confirmou o envio reversível à lixeira")
        return _public_metadata(result)

    def _require_writable_root(self) -> None:
        try:
            root = (
                self._drive.files()
                .get(
                    fileId=self.root_folder_id,
                    supportsAllDrives=True,
                    fields="id,mimeType,trashed,capabilities(canAddChildren)",
                )
                .execute()
            )
        except Exception as error:
            raise BlobStoreError("Não foi possível validar a pasta configurada do Drive") from error
        capabilities = root.get("capabilities", {}) if isinstance(root, Mapping) else {}
        if (
            not isinstance(root, Mapping)
            or root.get("id") != self.root_folder_id
            or root.get("mimeType") != "application/vnd.google-apps.folder"
            or root.get("trashed") is True
            or capabilities.get("canAddChildren") is not True
        ):
            raise BlobStoreError("A pasta fixa do Drive não está disponível para gravação")

    def _find_by_digest(
        self, digest: str, test_run_id: str | None
    ) -> list[Mapping[str, Any]]:
        query = (
            f"'{self.root_folder_id}' in parents and trashed = false and appProperties has "
            f"{{ key='{_BLOB_HASH_PROPERTY}' and value='{digest}' }}"
        )
        if test_run_id:
            query += (
                f" and appProperties has {{ key='{_TEST_MARKER_PROPERTY}' "
                f"and value='{test_run_id}' }}"
            )
        return [
            item
            for item in self._list(query)
            if isinstance(item, Mapping)
            and _normalize_candidate_id(item.get("id"))
            and item.get("trashed") is not True
            and isinstance(item.get("parents"), list)
            and self.root_folder_id in item["parents"]
            and isinstance(item.get("appProperties"), Mapping)
            and item["appProperties"].get(_BLOB_HASH_PROPERTY) == digest
            and (
                item["appProperties"].get(_TEST_MARKER_PROPERTY) == test_run_id
                if test_run_id
                else _TEST_MARKER_PROPERTY not in item["appProperties"]
            )
        ]

    def _list(self, query: str) -> list[Mapping[str, Any]]:
        page_token: str | None = None
        items: list[Mapping[str, Any]] = []
        try:
            while True:
                page = (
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
                page_items = page.get("files", [])
                if not isinstance(page_items, list):
                    raise BlobStoreError("O Drive retornou uma lista inválida de arquivos")
                items.extend(item for item in page_items if isinstance(item, Mapping))
                page_token = page.get("nextPageToken")
                if not page_token:
                    return items
        except BlobStoreError:
            raise
        except Exception as error:
            raise BlobStoreError("Não foi possível reconciliar o arquivo na pasta fixa") from error

    def _get_file(self, file_id: str) -> Mapping[str, Any]:
        try:
            metadata = (
                self._drive.files()
                .get(fileId=file_id, supportsAllDrives=True, fields=_FIELDS)
                .execute()
            )
        except Exception as error:
            raise BlobStoreError("Não foi possível verificar o arquivo pelo ID do Drive") from error
        if not isinstance(metadata, Mapping):
            raise BlobIntegrityError("O Drive retornou metadados inválidos")
        return metadata

    def _matches_blob(
        self,
        metadata: Mapping[str, Any],
        digest: str,
        size: int,
        mime_type: str,
        test_run_id: str | None,
    ) -> bool:
        app_properties = metadata.get("appProperties")
        parents = metadata.get("parents")
        test_marker = (
            app_properties.get(_TEST_MARKER_PROPERTY)
            if isinstance(app_properties, Mapping)
            else None
        )
        expected_name = (
            f"financial-interpreter-drive-test-{test_marker}.pdf"
            if test_marker
            else f"document-{digest}{_MIME_SUFFIX.get(mime_type, '')}"
        )
        return bool(
            _normalize_file_id(str(metadata.get("id") or ""))
            and metadata.get("trashed") is not True
            and metadata.get("name") == expected_name
            and metadata.get("mimeType") == mime_type
            and _integer(metadata.get("size")) == size
            and isinstance(parents, list)
            and self.root_folder_id in parents
            and isinstance(app_properties, Mapping)
            and app_properties.get(_BLOB_HASH_PROPERTY) == digest
            and (
                test_run_id is None
                or test_marker == test_run_id
            )
        )

    def _reference(
        self, metadata: Mapping[str, Any], digest: str, size: int
    ) -> DriveStoredBlob:
        file_id = _normalize_file_id(str(metadata.get("id") or ""))
        mime_type = str(metadata.get("mimeType") or "")
        if mime_type not in _MIME_SUFFIX:
            raise BlobIntegrityError("O Drive retornou um tipo de arquivo inesperado")
        return DriveStoredBlob(
            sha256=digest,
            size_bytes=size,
            detected_mime=mime_type,
            storage_key=f"gdrive:{file_id}",
            file_id=file_id,
            name=str(metadata.get("name") or ""),
            created=True,
        )


def _normalize_test_run_id(value: str) -> str:
    try:
        normalized = str(UUID(value))
    except (TypeError, ValueError, AttributeError) as error:
        raise ValueError("O identificador da prova Drive deve ser um UUID") from error
    if normalized != value.casefold():
        raise ValueError("O identificador da prova Drive deve estar normalizado")
    return normalized


def _normalize_file_id(value: str) -> str:
    if not _FILE_ID.fullmatch(value):
        raise BlobIntegrityError("O ID do arquivo Drive contém caracteres inválidos")
    return value


def _normalize_candidate_id(value: Any) -> str | None:
    if not isinstance(value, str) or not _FILE_ID.fullmatch(value):
        return None
    return value


def _file_id_from_key(storage_key: str) -> str:
    if not isinstance(storage_key, str) or not storage_key.startswith("gdrive:"):
        raise BlobIntegrityError("A chave de armazenamento Drive é inválida")
    return _normalize_file_id(storage_key.removeprefix("gdrive:"))


def _integer(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return -1


def _matches_test_artifact(
    metadata: Mapping[str, Any],
    root_folder_id: str,
    run_id: str,
    *,
    allow_trashed: bool = False,
) -> bool:
    name = metadata.get("name")
    app_properties = metadata.get("appProperties")
    parents = metadata.get("parents")
    match = _TEST_NAME.fullmatch(name) if isinstance(name, str) else None
    return bool(
        metadata.get("id")
        and metadata.get("mimeType") == "application/pdf"
        and (allow_trashed or metadata.get("trashed") is not True)
        and isinstance(parents, list)
        and root_folder_id in parents
        and isinstance(app_properties, Mapping)
        and app_properties.get(_TEST_MARKER_PROPERTY) == run_id
        and match
        and match.group(1) == run_id
    )


def _public_metadata(metadata: Mapping[str, Any]) -> dict[str, Any]:
    size = _integer(metadata.get("size"))
    return {
        "id": str(metadata["id"]),
        "name": str(metadata["name"]),
        "mime_type": str(metadata["mimeType"]),
        "size_bytes": size if size >= 0 else None,
        "parents": [str(parent) for parent in metadata.get("parents", [])],
        "trashed": bool(metadata.get("trashed", False)),
    }


__all__ = ["DriveStoredBlob", "GoogleDriveBlobStore"]
