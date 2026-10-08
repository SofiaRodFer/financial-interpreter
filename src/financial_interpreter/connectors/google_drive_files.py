"""Operações Drive mínimas para validar arquivos sintéticos reversíveis."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from io import BytesIO
from typing import Any
from uuid import UUID

from googleapiclient.http import MediaIoBaseUpload

from .google_drive import GoogleDriveReadOnlyClient, normalize_drive_folder_reference

_TEST_MARKER_PROPERTY = "financialInterpreterDriveTestRun"
_FIELDS = "id,name,mimeType,parents,size,trashed,appProperties"
_LIST_FIELDS = f"nextPageToken,files({_FIELDS})"
_TEST_NAME = re.compile(r"^financial-interpreter-drive-test-([0-9a-f-]{36})\.pdf$")


def _build_synthetic_pdf() -> bytes:
    objects = (
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 1 1] /Resources << >> >>",
    )
    content = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for object_number, body in enumerate(objects, start=1):
        offsets.append(len(content))
        content.extend(f"{object_number} 0 obj\n".encode())
        content.extend(body)
        content.extend(b"\nendobj\n")
    xref_offset = len(content)
    content.extend(f"xref\n0 {len(objects) + 1}\n".encode())
    content.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        content.extend(f"{offset:010} 00000 n \n".encode())
    content.extend(
        f"trailer\n<< /Root 1 0 R /Size {len(objects) + 1} >>\n"
        f"startxref\n{xref_offset}\n%%EOF\n".encode()
    )
    return bytes(content)


_TEST_CONTENT = _build_synthetic_pdf()


class GoogleDriveFileOperationError(RuntimeError):
    """Uma operação mínima de arquivo no Drive falhou."""


class GoogleDriveSyntheticFileClient:
    """Cria e envia à lixeira somente o artefato sintético criado por esta prova.

    Este adaptador não recebe bytes arbitrários e nunca exclui permanentemente.
    Antes de enviar algo à lixeira, exige que o item tenha o marcador interno,
    o nome derivado do identificador da prova e a pasta raiz esperada.
    """

    def __init__(self, drive_resource: Any) -> None:
        self._drive = drive_resource

    def create_test_artifact(
        self, folder_reference: str, run_id: str
    ) -> dict[str, Any]:
        folder_id = normalize_drive_folder_reference(folder_reference)
        safe_run_id = _normalize_run_id(run_id)
        name = f"financial-interpreter-drive-test-{safe_run_id}.pdf"
        try:
            result = (
                self._drive.files()
                .create(
                    body={
                        "name": name,
                        "mimeType": "application/pdf",
                        "parents": [folder_id],
                        "appProperties": {_TEST_MARKER_PROPERTY: safe_run_id},
                    },
                    media_body=MediaIoBaseUpload(
                        BytesIO(_TEST_CONTENT),
                        mimetype="application/pdf",
                        resumable=True,
                    ),
                    supportsAllDrives=True,
                    fields=_FIELDS,
                )
                .execute()
            )
        except Exception as error:
            raise GoogleDriveFileOperationError(
                "Não foi possível criar o arquivo sintético na pasta de teste"
            ) from error
        if not _matches_test_artifact(result, folder_id, safe_run_id):
            raise GoogleDriveFileOperationError(
                "O Drive não confirmou os metadados esperados do arquivo sintético"
            )
        return _public_metadata(result)

    def verify_test_artifact(
        self, folder_reference: str, file_id: str, run_id: str
    ) -> dict[str, Any]:
        folder_id = normalize_drive_folder_reference(folder_reference)
        safe_run_id = _normalize_run_id(run_id)
        safe_file_id = normalize_drive_folder_reference(file_id)
        metadata = self._get_file(safe_file_id)
        if not _matches_test_artifact(metadata, folder_id, safe_run_id):
            raise GoogleDriveFileOperationError(
                "O item não corresponde à prova sintética desta pasta"
            )
        return _public_metadata(metadata)

    def verify_test_artifact_content(
        self, folder_reference: str, file_id: str, run_id: str
    ) -> dict[str, Any]:
        """Download only this run's synthetic PDF and verify its exact bytes."""
        metadata = self.verify_test_artifact(folder_reference, file_id, run_id)
        safe_file_id = normalize_drive_folder_reference(file_id)
        try:
            content = self._drive.files().get_media(
                fileId=safe_file_id,
                supportsAllDrives=True,
            ).execute()
        except Exception as error:
            raise GoogleDriveFileOperationError(
                "Não foi possível baixar o PDF sintético para conferir os bytes"
            ) from error
        if not isinstance(content, bytes):
            raise GoogleDriveFileOperationError(
                "O Drive retornou conteúdo inválido para o PDF sintético"
            )
        content_sha256 = hashlib.sha256(content).hexdigest()
        expected_sha256 = hashlib.sha256(_TEST_CONTENT).hexdigest()
        if len(content) != len(_TEST_CONTENT) or content_sha256 != expected_sha256:
            raise GoogleDriveFileOperationError(
                "Os bytes baixados do PDF sintético não correspondem ao conteúdo enviado"
            )
        return {
            **metadata,
            "content_sha256": content_sha256,
            "content_size_bytes": len(content),
            "content_verified": True,
        }

    def find_test_artifacts(
        self, folder_reference: str, run_id: str
    ) -> list[dict[str, Any]]:
        """Reconcile a create timeout using this run's private app property."""
        folder_id = normalize_drive_folder_reference(folder_reference)
        safe_run_id = _normalize_run_id(run_id)
        query = (
            f"'{folder_id}' in parents and appProperties has "
            f"{{ key='{_TEST_MARKER_PROPERTY}' and value='{safe_run_id}' }}"
        )
        page_token: str | None = None
        found: dict[str, dict[str, Any]] = {}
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
                items = page.get("files", [])
                if not isinstance(items, list):
                    raise GoogleDriveFileOperationError(
                        "O Drive retornou uma lista inválida ao reconciliar o arquivo sintético"
                    )
                for item in items:
                    if isinstance(item, Mapping) and _matches_test_artifact(
                        item, folder_id, safe_run_id, allow_trashed=True
                    ):
                        found[str(item["id"])] = _public_metadata(item)
                page_token = page.get("nextPageToken")
                if not page_token:
                    break
        except GoogleDriveFileOperationError:
            raise
        except Exception as error:
            raise GoogleDriveFileOperationError(
                "Não foi possível reconciliar a criação do arquivo sintético"
            ) from error
        return list(found.values())

    def trash_test_artifact(
        self, folder_reference: str, file_id: str, run_id: str
    ) -> dict[str, Any]:
        folder_id = normalize_drive_folder_reference(folder_reference)
        safe_run_id = _normalize_run_id(run_id)
        safe_file_id = normalize_drive_folder_reference(file_id)
        metadata = self._get_file(safe_file_id)
        if not _matches_test_artifact(
            metadata, folder_id, safe_run_id, allow_trashed=True
        ):
            raise GoogleDriveFileOperationError(
                "O app recusou enviar à lixeira um item fora da prova sintética"
            )
        if metadata.get("trashed") is True:
            return _public_metadata(metadata)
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
            raise GoogleDriveFileOperationError(
                "Não foi possível enviar o arquivo sintético à lixeira"
            ) from error
        if not _matches_test_artifact(
            result, folder_id, safe_run_id, allow_trashed=True
        ) or not result.get("trashed"):
            raise GoogleDriveFileOperationError(
                "O Drive não confirmou que o arquivo sintético foi enviado à lixeira"
            )
        return _public_metadata(result)

    def _get_file(self, file_id: str) -> Mapping[str, Any]:
        try:
            metadata = (
                self._drive.files()
                .get(
                    fileId=file_id,
                    supportsAllDrives=True,
                    fields=_FIELDS,
                )
                .execute()
            )
        except Exception as error:
            raise GoogleDriveFileOperationError(
                "Não foi possível verificar o arquivo sintético no Drive"
            ) from error
        if not isinstance(metadata, Mapping):
            raise GoogleDriveFileOperationError(
                "O Drive retornou metadados inválidos para o arquivo sintético"
            )
        return metadata


def _normalize_run_id(value: str) -> str:
    try:
        normalized = str(UUID(value))
    except (TypeError, ValueError, AttributeError) as error:
        raise ValueError(
            "O identificador da prova sintética deve ser um UUID"
        ) from error
    if normalized != value.casefold():
        raise ValueError("O identificador da prova sintética deve estar normalizado")
    return normalized


def _matches_test_artifact(
    metadata: Mapping[str, Any],
    folder_id: str,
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
        and folder_id in parents
        and isinstance(app_properties, Mapping)
        and app_properties.get(_TEST_MARKER_PROPERTY) == run_id
        and match
        and match.group(1) == run_id
    )


def _public_metadata(metadata: Mapping[str, Any]) -> dict[str, Any]:
    size = metadata.get("size")
    return {
        "id": str(metadata["id"]),
        "name": str(metadata["name"]),
        "mime_type": str(metadata["mimeType"]),
        "size_bytes": int(size) if str(size or "").isdigit() else None,
        "parents": [str(item) for item in metadata.get("parents", [])],
        "trashed": bool(metadata.get("trashed", False)),
    }


class GoogleDriveTestClient(GoogleDriveReadOnlyClient):
    """Leitor da pasta mais operações limitadas ao PDF sintético da prova."""

    def __init__(self, drive_resource: Any) -> None:
        super().__init__(drive_resource)
        self.synthetic_files = GoogleDriveSyntheticFileClient(drive_resource)


__all__ = [
    "GoogleDriveFileOperationError",
    "GoogleDriveSyntheticFileClient",
    "GoogleDriveTestClient",
]
