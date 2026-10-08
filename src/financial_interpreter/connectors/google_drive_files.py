"""Operações Drive mínimas para validar arquivos sintéticos reversíveis."""

from __future__ import annotations

import hashlib
from io import BytesIO
from typing import Any
from uuid import UUID

from .google_drive import GoogleDriveReadOnlyClient, normalize_drive_folder_reference
from .google_drive_blob_store import GoogleDriveBlobStore
from .google_drive_folder_organizer import (
    DriveFolderReference,
    GoogleDriveFolderOrganizer,
)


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
        try:
            stored = self._store(folder_id).put(
                BytesIO(_TEST_CONTENT), test_run_id=safe_run_id
            )
        except Exception as error:
            raise GoogleDriveFileOperationError(
                "Não foi possível criar ou reconciliar o arquivo sintético na pasta de teste"
            ) from error
        return {
            "id": stored.file_id,
            "name": stored.name,
            "mime_type": stored.detected_mime,
            "size_bytes": stored.size_bytes,
            "parents": [folder_id],
            "trashed": False,
        }

    def verify_test_artifact(
        self, folder_reference: str, file_id: str, run_id: str
    ) -> dict[str, Any]:
        folder_id = normalize_drive_folder_reference(folder_reference)
        safe_run_id = _normalize_run_id(run_id)
        try:
            metadata = self._store(folder_id).get_test_artifact(file_id, safe_run_id)
        except Exception as error:
            raise GoogleDriveFileOperationError(
                "O item não corresponde à prova sintética desta pasta"
            ) from error
        return metadata

    def verify_test_artifact_content(
        self, folder_reference: str, file_id: str, run_id: str
    ) -> dict[str, Any]:
        """Download only this run's synthetic PDF and verify its exact bytes."""
        metadata = self.verify_test_artifact(folder_reference, file_id, run_id)
        store = self._store(folder_reference)
        try:
            content_stream = store.open_verified(
                f"gdrive:{file_id}",
                hashlib.sha256(_TEST_CONTENT).hexdigest(),
                len(_TEST_CONTENT),
            )
            with content_stream:
                content = content_stream.read()
        except Exception as error:
            raise GoogleDriveFileOperationError(
                "Não foi possível baixar o PDF sintético para conferir os bytes"
            ) from error
        content_sha256 = hashlib.sha256(content).hexdigest()
        if content != _TEST_CONTENT:
            raise GoogleDriveFileOperationError(
                "Os bytes baixados do PDF sintético não correspondem ao conteúdo enviado"
            )
        return {
            **metadata,
            "content_sha256": content_sha256,
            "content_size_bytes": len(content),
            "content_verified": True,
        }

    def verify_test_folder_roundtrip(
        self, folder_reference: str, file_id: str, run_id: str
    ) -> dict[str, Any]:
        """Move this run's PDF through a synthetic hierarchy and restore it."""
        folder_id = normalize_drive_folder_reference(folder_reference)
        safe_run_id = _normalize_run_id(run_id)
        root_store = self._store(folder_id)
        organizer = GoogleDriveFolderOrganizer(self._drive, folder_id)
        root_reference = DriveFolderReference(folder_id, folder_id, ())
        blob = None
        container = None
        cleanup_error = False
        try:
            blob = root_store.put(BytesIO(_TEST_CONTENT), test_run_id=safe_run_id)
            if blob.file_id != file_id:
                raise GoogleDriveFileOperationError(
                    "O blob reconciliado não corresponde ao arquivo da prova"
                )
            sandbox = f"financial-interpreter-organizer-test-{safe_run_id}"
            container = organizer.ensure_path((sandbox,), test_run_id=safe_run_id)
            destination = organizer.ensure_path(
                (sandbox, "Contas", "Energia sintetica", "2026", "09"),
                test_run_id=safe_run_id,
            )
            moved = organizer.move_blob(blob, destination)
            if moved.get("parents") != [destination.folder_id]:
                raise GoogleDriveFileOperationError(
                    "O arquivo sintético não chegou à pasta de competência"
                )
            target_store = self._store(destination.folder_id)
            target_content = target_store.open_verified(
                blob.storage_key, blob.sha256, blob.size_bytes
            )
            with target_content:
                if target_content.read() != _TEST_CONTENT:
                    raise GoogleDriveFileOperationError(
                        "O conteúdo sintético divergiu depois da movimentação"
                    )
            return {
                "id": blob.file_id,
                "relative_path": ["Contas", "Energia sintetica", "2026", "09"],
                "moved_and_verified": True,
                "restored_to_root": True,
            }
        except GoogleDriveFileOperationError:
            raise
        except Exception as error:
            raise GoogleDriveFileOperationError(
                "Não foi possível validar a hierarquia e movimentação sintética"
            ) from error
        finally:
            if blob is not None:
                try:
                    organizer.move_blob(blob, root_reference)
                except Exception:
                    cleanup_error = True
            if container is not None and not cleanup_error:
                try:
                    organizer.trash_test_container(container, safe_run_id)
                except Exception:
                    cleanup_error = True
            if cleanup_error:
                raise GoogleDriveFileOperationError(
                    "A prova falhou ao restaurar o arquivo ou enviar pastas sintéticas à lixeira"
                ) from None

    def find_test_artifacts(
        self, folder_reference: str, run_id: str
    ) -> list[dict[str, Any]]:
        """Reconcile a create timeout using this run's private app property."""
        folder_id = normalize_drive_folder_reference(folder_reference)
        safe_run_id = _normalize_run_id(run_id)
        try:
            return self._store(folder_id).find_test_artifacts(safe_run_id)
        except Exception as error:
            raise GoogleDriveFileOperationError(
                "Não foi possível reconciliar a criação do arquivo sintético"
            ) from error

    def trash_test_artifact(
        self, folder_reference: str, file_id: str, run_id: str
    ) -> dict[str, Any]:
        folder_id = normalize_drive_folder_reference(folder_reference)
        safe_run_id = _normalize_run_id(run_id)
        try:
            return self._store(folder_id).trash_test_artifact(file_id, safe_run_id)
        except Exception as error:
            raise GoogleDriveFileOperationError(
                "Não foi possível enviar o arquivo sintético à lixeira"
            ) from error

    def _store(self, folder_id: str) -> GoogleDriveBlobStore:
        return GoogleDriveBlobStore(self._drive, folder_id)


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
