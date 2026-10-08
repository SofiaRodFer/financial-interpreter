"""Durable, owner-scoped jobs for approved Drive file moves."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from ...connectors.google_drive import normalize_drive_folder_reference
from ...connectors.google_drive_blob_store import DriveStoredBlob
from ...connectors.google_drive_folder_organizer import (
    DriveFolderConflict,
    DriveFolderOperationError,
    GoogleDriveFolderOrganizer,
    normalize_folder_path,
)
from ...infrastructure.job_store import Job
from ...infrastructure.worker import (
    JobExecutionContext,
    PermanentJobError,
    RetryableJobError,
)

_PLAN_HASH = re.compile(r"^[0-9a-f]{64}$")
_CONNECTION_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_BLOB_NAME = re.compile(r"^[^/\\\x00-\x1f\x7f]{1,255}$")
_YEAR = re.compile(r"^20\d{2}$")
_MONTH = re.compile(r"^(0[1-9]|1[0-2])$")
_CATEGORIES = {"Contas", "Notas fiscais", "Outros"}
_MAX_APPROVAL_AGE = timedelta(hours=24)


@dataclass(frozen=True)
class ApprovedDriveMove:
    """One immutable file move captured from an approved plan snapshot."""

    plan_id: str
    plan_item_id: str
    approval_id: str
    approved_by: str
    approved_at: datetime
    approval_expires_at: datetime
    document_id: str
    document_revision: int
    target_id: str
    drive_connection_id: str
    root_folder_id: str
    expected_source_folder_id: str
    target_path: tuple[str, ...]
    blob: DriveStoredBlob

    def __post_init__(self) -> None:
        for name in ("plan_id", "plan_item_id", "approval_id", "approved_by"):
            object.__setattr__(self, name, _uuid_text(getattr(self, name), name))
        if not isinstance(self.document_id, str) or not self.document_id.strip():
            raise ValueError("document_id é obrigatório")
        if len(self.document_id) > 200 or any(
            ord(char) < 32 for char in self.document_id
        ):
            raise ValueError("document_id é inválido")
        if (
            not isinstance(self.document_revision, int)
            or isinstance(self.document_revision, bool)
            or self.document_revision < 1
        ):
            raise ValueError("document_revision precisa ser positivo")
        if not isinstance(self.target_id, str) or not re.fullmatch(
            r"[A-Za-z0-9._:-]{1,128}", self.target_id
        ):
            raise ValueError("target_id é inválido")
        if not isinstance(
            self.drive_connection_id, str
        ) or not _CONNECTION_ID.fullmatch(self.drive_connection_id):
            raise ValueError("drive_connection_id é inválido")
        object.__setattr__(
            self,
            "root_folder_id",
            normalize_drive_folder_reference(self.root_folder_id),
        )
        object.__setattr__(
            self,
            "expected_source_folder_id",
            normalize_drive_folder_reference(self.expected_source_folder_id),
        )
        object.__setattr__(self, "target_path", _target_path(self.target_path))
        approved_at = _timestamp(self.approved_at, "approved_at")
        expires_at = _timestamp(self.approval_expires_at, "approval_expires_at")
        if expires_at <= approved_at or expires_at - approved_at > _MAX_APPROVAL_AGE:
            raise ValueError("A aprovação precisa expirar em até 24 horas")
        object.__setattr__(self, "approved_at", approved_at)
        object.__setattr__(self, "approval_expires_at", expires_at)
        _validate_blob(self.blob)

    @property
    def idempotency_key(self) -> str:
        return f"drive-move:{self.plan_id}:{self.plan_item_id}"

    @property
    def plan_hash(self) -> str:
        encoded = json.dumps(
            self._snapshot(), ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def to_payload(self) -> dict[str, object]:
        return {**self._snapshot(), "plan_hash": self.plan_hash}

    def _snapshot(self) -> dict[str, object]:
        return {
            "schema_version": 2,
            "plan_id": self.plan_id,
            "plan_item_id": self.plan_item_id,
            "approval_id": self.approval_id,
            "approved_by": self.approved_by,
            "approved_at": self.approved_at.isoformat(timespec="seconds"),
            "approval_expires_at": self.approval_expires_at.isoformat(
                timespec="seconds"
            ),
            "document_id": self.document_id,
            "document_revision": self.document_revision,
            "target_id": self.target_id,
            "drive_connection_id": self.drive_connection_id,
            "root_folder_id": self.root_folder_id,
            "expected_source_folder_id": self.expected_source_folder_id,
            "target_path": list(self.target_path),
            "blob": {
                "storage_key": self.blob.storage_key,
                "sha256": self.blob.sha256,
                "size_bytes": self.blob.size_bytes,
                "detected_mime": self.blob.detected_mime,
                "name": self.blob.name,
            },
        }

    @classmethod
    def from_job(cls, job: Job) -> ApprovedDriveMove:
        if job.kind != "execute_plan":
            raise ValueError("O job não é uma operação de execução de plano")
        payload = job.payload
        if not isinstance(payload, dict):
            raise ValueError("O payload persistido não é um objeto")
        expected_keys = {
            "schema_version",
            "plan_id",
            "plan_item_id",
            "approval_id",
            "approved_by",
            "approved_at",
            "approval_expires_at",
            "document_id",
            "document_revision",
            "target_id",
            "drive_connection_id",
            "root_folder_id",
            "expected_source_folder_id",
            "target_path",
            "blob",
            "plan_hash",
        }
        if set(payload) != expected_keys or payload.get("schema_version") != 2:
            raise ValueError("O payload do plano não corresponde ao schema suportado")
        blob_payload = payload.get("blob")
        if not isinstance(blob_payload, dict) or set(blob_payload) != {
            "storage_key",
            "sha256",
            "size_bytes",
            "detected_mime",
            "name",
        }:
            raise ValueError("O blob do plano é inválido")
        blob = DriveStoredBlob(
            sha256=_required_string(blob_payload, "sha256"),
            size_bytes=_required_int(blob_payload, "size_bytes"),
            detected_mime=_required_string(blob_payload, "detected_mime"),
            storage_key=_required_string(blob_payload, "storage_key"),
            file_id=_file_id_from_storage_key(
                _required_string(blob_payload, "storage_key")
            ),
            name=_required_string(blob_payload, "name"),
            created=False,
        )
        target_path = payload.get("target_path")
        if not isinstance(target_path, list) or any(
            not isinstance(segment, str) for segment in target_path
        ):
            raise ValueError("target_path precisa ser uma lista de pastas")
        command = cls(
            plan_id=_required_string(payload, "plan_id"),
            plan_item_id=_required_string(payload, "plan_item_id"),
            approval_id=_required_string(payload, "approval_id"),
            approved_by=_required_string(payload, "approved_by"),
            approved_at=_required_datetime(payload, "approved_at"),
            approval_expires_at=_required_datetime(payload, "approval_expires_at"),
            document_id=_required_string(payload, "document_id"),
            document_revision=_required_int(payload, "document_revision"),
            target_id=_required_string(payload, "target_id"),
            drive_connection_id=_required_string(payload, "drive_connection_id"),
            root_folder_id=_required_string(payload, "root_folder_id"),
            expected_source_folder_id=_required_string(
                payload, "expected_source_folder_id"
            ),
            target_path=tuple(target_path),
            blob=blob,
        )
        if (
            not isinstance(payload.get("plan_hash"), str)
            or payload["plan_hash"] != command.plan_hash
            or job.idempotency_key != command.idempotency_key
        ):
            raise ValueError("O hash ou a chave de idempotência do plano divergem")
        return command


class DriveMoveJobHandler:
    """Execute one approved move with owner-scoped connection resolution.

    The injected providers must be composed for the trusted owner associated
    with this worker. Owner IDs and credentials never come from the job payload.
    """

    def __init__(
        self,
        *,
        owner_id: UUID | str,
        target_for_owner: Callable[[UUID, str], Any],
        approval_is_current: Callable[[UUID, ApprovedDriveMove], bool],
        authorize_write: Callable[[UUID, ApprovedDriveMove], bool],
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        try:
            self.owner_id = UUID(str(owner_id))
        except (AttributeError, TypeError, ValueError):
            raise ValueError("owner_id precisa ser um UUID válido") from None
        self.target_for_owner = target_for_owner
        self.approval_is_current = approval_is_current
        self.authorize_write = authorize_write
        self.clock = clock

    def __call__(self, job: Job, context: JobExecutionContext) -> None:
        try:
            command = ApprovedDriveMove.from_job(job)
        except (TypeError, ValueError):
            raise PermanentJobError("invalid_drive_move_plan") from None
        if command.approved_by != str(self.owner_id):
            raise PermanentJobError("drive_move_approval_owner_mismatch")
        if not self.approval_is_current(self.owner_id, command):
            raise PermanentJobError("drive_move_approval_missing_or_stale")

        try:
            target = self.target_for_owner(self.owner_id, command.target_id)
            resolved_root = normalize_drive_folder_reference(target.root_folder_id)
        except Exception:  # noqa: BLE001 - do not expose Vault/Google SDK details.
            raise PermanentJobError("drive_connection_or_root_unavailable") from None
        if (
            target.target_id != command.target_id
            or target.connection_id != command.drive_connection_id
            or target.category != command.target_path[0]
            or target.folder_label != command.target_path[1]
            or target.period_layout != "YYYY/MM"
        ):
            raise PermanentJobError("drive_target_changed_since_approval")
        if resolved_root != command.root_folder_id:
            raise PermanentJobError("drive_root_changed_since_approval")

        try:
            organizer = GoogleDriveFolderOrganizer(target.drive_resource, resolved_root)
            destination = organizer.find_path(command.target_path)
            metadata = organizer.verify_blob(command.blob)
            current_parent = metadata["parents"][0]
            if destination is not None and current_parent == destination.folder_id:
                return
            if current_parent != command.expected_source_folder_id:
                raise PermanentJobError("drive_move_source_changed_since_approval")

            def assert_write_allowed() -> None:
                context.assert_lease()
                if not self.authorize_write(self.owner_id, command):
                    raise PermanentJobError("drive_move_approval_expired_or_stale")

            assert_write_allowed()
            destination = destination or organizer.ensure_path(
                command.target_path, before_write=assert_write_allowed
            )
            organizer.move_blob(
                command.blob,
                destination,
                expected_source_folder_id=command.expected_source_folder_id,
                before_write=assert_write_allowed,
            )
        except ValueError:
            raise PermanentJobError("invalid_drive_move_path") from None
        except DriveFolderConflict:
            raise PermanentJobError("drive_move_conflict") from None
        except DriveFolderOperationError:
            raise RetryableJobError("drive_move_unconfirmed") from None


def _validate_blob(blob: DriveStoredBlob) -> None:
    if not isinstance(blob, DriveStoredBlob):
        raise TypeError("blob precisa ser uma referência Drive verificada")
    if not _PLAN_HASH.fullmatch(blob.sha256):
        raise ValueError("O hash do blob precisa ser SHA-256 hexadecimal")
    if (
        not isinstance(blob.size_bytes, int)
        or isinstance(blob.size_bytes, bool)
        or blob.size_bytes < 1
    ):
        raise ValueError("O tamanho do blob precisa ser positivo")
    if not isinstance(blob.detected_mime, str) or not blob.detected_mime:
        raise ValueError("O MIME detectado é obrigatório")
    if not isinstance(blob.name, str) or not _BLOB_NAME.fullmatch(blob.name):
        raise ValueError("O nome do blob é inválido")
    if blob.file_id != _file_id_from_storage_key(blob.storage_key):
        raise ValueError("O ID e a chave de armazenamento do blob divergem")


def _target_path(segments: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    path = normalize_folder_path(segments)
    if (
        len(path) != 4
        or path[0] not in _CATEGORIES
        or not _YEAR.fullmatch(path[2])
        or not _MONTH.fullmatch(path[3])
    ):
        raise ValueError("O destino precisa seguir Categoria/Pasta/AAAA/MM")
    return path


def _file_id_from_storage_key(storage_key: str) -> str:
    if not isinstance(storage_key, str) or not storage_key.startswith("gdrive:"):
        raise ValueError("O blob do plano não referencia um arquivo Drive")
    file_id = storage_key.removeprefix("gdrive:")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", file_id):
        raise ValueError("O ID do blob Drive é inválido")
    return file_id


def _uuid_text(value: str, name: str) -> str:
    try:
        normalized = str(UUID(value))
    except (AttributeError, TypeError, ValueError):
        raise ValueError(f"{name} precisa ser um UUID") from None
    if normalized != value.casefold():
        raise ValueError(f"{name} precisa estar normalizado")
    return normalized


def _timestamp(value: datetime, name: str) -> datetime:
    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise ValueError(f"{name} precisa ter timezone")
    return value.astimezone(UTC).replace(microsecond=0)


def _required_string(payload: dict[str, object], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str):
        raise ValueError(f"{key} precisa ser texto")
    return value


def _required_int(payload: dict[str, object], key: str) -> int:
    value = payload.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"{key} precisa ser inteiro")
    return value


def _required_datetime(payload: dict[str, object], key: str) -> datetime:
    value = _required_string(payload, key)
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{key} precisa ser ISO 8601") from None
    return _timestamp(parsed, key)


__all__ = [
    "ApprovedDriveMove",
    "DriveMoveJobHandler",
]
