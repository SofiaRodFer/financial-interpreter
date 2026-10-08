"""Immutable, owner-scoped snapshots shown before a Drive move is approved."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from ...connectors.google_drive import normalize_drive_folder_reference
from ...connectors.google_drive_blob_store import DriveStoredBlob
from ...connectors.google_drive_folder_organizer import normalize_folder_path
from .drive_move_jobs import ApprovedDriveMove

_MAX_PLAN_AGE = timedelta(hours=24)
_FILE_ID = re.compile(r"^[A-Za-z0-9_-]{1,256}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_YEAR = re.compile(r"^20\d{2}$")
_MONTH = re.compile(r"^(0[1-9]|1[0-2])$")
_CATEGORIES = {"Contas", "Notas fiscais", "Outros"}


@dataclass(frozen=True)
class DriveMovePlanItem:
    """One exact file, source, destination, and document revision in a preview."""

    plan_id: str
    plan_item_id: str
    created_by: str
    created_at: datetime
    expires_at: datetime
    document_id: str
    document_revision: int
    target_id: str
    drive_connection_id: str
    root_folder_id: str
    expected_source_folder_id: str
    target_path: tuple[str, ...]
    blob: DriveStoredBlob

    def __post_init__(self) -> None:
        for field in ("plan_id", "plan_item_id", "created_by"):
            object.__setattr__(self, field, _uuid_text(getattr(self, field), field))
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
        if not isinstance(self.drive_connection_id, str) or not re.fullmatch(
            r"[A-Za-z0-9._:-]{1,128}", self.drive_connection_id
        ):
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
        created_at = _timestamp(self.created_at)
        expires_at = _timestamp(self.expires_at)
        if expires_at <= created_at or expires_at - created_at > _MAX_PLAN_AGE:
            raise ValueError("O plano precisa expirar em até 24 horas")
        object.__setattr__(self, "created_at", created_at)
        object.__setattr__(self, "expires_at", expires_at)
        _validate_blob(self.blob)

    def snapshot(self) -> dict[str, object]:
        return {
            "schema_version": 2,
            "plan_id": self.plan_id,
            "plan_item_id": self.plan_item_id,
            "created_by": self.created_by,
            "created_at": self.created_at.isoformat(timespec="seconds"),
            "expires_at": self.expires_at.isoformat(timespec="seconds"),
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

    @property
    def plan_hash(self) -> str:
        encoded = json.dumps(
            self.snapshot(), ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def to_record(self) -> dict[str, object]:
        return {**self.snapshot(), "plan_hash": self.plan_hash}

    @classmethod
    def from_record(cls, value: object) -> DriveMovePlanItem:
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except json.JSONDecodeError as error:
                raise ValueError("O snapshot persistido do plano é inválido") from error
        expected = {
            "schema_version",
            "plan_id",
            "plan_item_id",
            "created_by",
            "created_at",
            "expires_at",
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
        if (
            not isinstance(value, dict)
            or set(value) != expected
            or value.get("schema_version") != 2
        ):
            raise ValueError("O snapshot persistido do plano não corresponde ao schema")
        blob_data = value.get("blob")
        if not isinstance(blob_data, dict) or set(blob_data) != {
            "storage_key",
            "sha256",
            "size_bytes",
            "detected_mime",
            "name",
        }:
            raise ValueError("O blob do plano é inválido")
        storage_key = _required_string(blob_data, "storage_key")
        if not storage_key.startswith("gdrive:"):
            raise ValueError("O blob do plano não referencia o Drive")
        file_id = storage_key.removeprefix("gdrive:")
        plan = cls(
            plan_id=_required_string(value, "plan_id"),
            plan_item_id=_required_string(value, "plan_item_id"),
            created_by=_required_string(value, "created_by"),
            created_at=_required_datetime(value, "created_at"),
            expires_at=_required_datetime(value, "expires_at"),
            document_id=_required_string(value, "document_id"),
            document_revision=_required_int(value, "document_revision"),
            target_id=_required_string(value, "target_id"),
            drive_connection_id=_required_string(value, "drive_connection_id"),
            root_folder_id=_required_string(value, "root_folder_id"),
            expected_source_folder_id=_required_string(
                value, "expected_source_folder_id"
            ),
            target_path=_required_path(value.get("target_path")),
            blob=DriveStoredBlob(
                storage_key=storage_key,
                file_id=file_id,
                sha256=_required_string(blob_data, "sha256"),
                size_bytes=_required_int(blob_data, "size_bytes"),
                detected_mime=_required_string(blob_data, "detected_mime"),
                name=_required_string(blob_data, "name"),
                created=False,
            ),
        )
        digest = value.get("plan_hash")
        if (
            not isinstance(digest, str)
            or not _SHA256.fullmatch(digest)
            or digest != plan.plan_hash
        ):
            raise ValueError("O hash do snapshot do plano diverge")
        return plan

    def matches_approved_move(self, command: ApprovedDriveMove) -> bool:
        return (
            command.plan_id == self.plan_id
            and command.plan_item_id == self.plan_item_id
            and command.approved_by == self.created_by
            and command.approved_at >= self.created_at
            and command.approved_at < self.expires_at
            and command.document_id == self.document_id
            and command.document_revision == self.document_revision
            and command.target_id == self.target_id
            and command.drive_connection_id == self.drive_connection_id
            and command.root_folder_id == self.root_folder_id
            and command.expected_source_folder_id == self.expected_source_folder_id
            and command.target_path == self.target_path
            and _blob_signature(command.blob) == _blob_signature(self.blob)
        )

    def approve(
        self,
        *,
        approval_id: str,
        approved_by: str,
        approved_at: datetime,
        approval_expires_at: datetime,
    ) -> ApprovedDriveMove:
        if _uuid_text(approved_by, "approved_by") != self.created_by:
            raise PermissionError("Somente o principal dono pode aprovar este plano")
        approved_at = _timestamp(approved_at)
        if approved_at < self.created_at or approved_at >= self.expires_at:
            raise ValueError("A prévia expirou antes da aprovação")
        return ApprovedDriveMove(
            plan_id=self.plan_id,
            plan_item_id=self.plan_item_id,
            approval_id=approval_id,
            approved_by=approved_by,
            approved_at=approved_at,
            approval_expires_at=approval_expires_at,
            document_id=self.document_id,
            document_revision=self.document_revision,
            target_id=self.target_id,
            drive_connection_id=self.drive_connection_id,
            root_folder_id=self.root_folder_id,
            expected_source_folder_id=self.expected_source_folder_id,
            target_path=self.target_path,
            blob=self.blob,
        )


def _blob_signature(blob: DriveStoredBlob) -> tuple[object, ...]:
    return (
        blob.storage_key,
        blob.sha256,
        blob.size_bytes,
        blob.detected_mime,
        blob.name,
    )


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


def _validate_blob(blob: DriveStoredBlob) -> None:
    if not isinstance(blob, DriveStoredBlob):
        raise TypeError("blob precisa ser uma referência Drive verificada")
    if not isinstance(blob.sha256, str) or not _SHA256.fullmatch(blob.sha256):
        raise ValueError("O blob do plano precisa conter SHA-256 hexadecimal")
    if (
        not isinstance(blob.size_bytes, int)
        or isinstance(blob.size_bytes, bool)
        or blob.size_bytes < 1
    ):
        raise ValueError("O tamanho do blob do plano precisa ser positivo")
    if (
        not isinstance(blob.storage_key, str)
        or not blob.storage_key.startswith("gdrive:")
        or not isinstance(blob.file_id, str)
        or not _FILE_ID.fullmatch(blob.file_id)
        or blob.storage_key.removeprefix("gdrive:") != blob.file_id
    ):
        raise ValueError("A chave do blob do plano é inválida")
    if not isinstance(blob.detected_mime, str) or not blob.detected_mime:
        raise ValueError("O MIME detectado do blob do plano é obrigatório")
    if not isinstance(blob.name, str) or not re.fullmatch(
        r"[^/\\\x00-\x1f\x7f]{1,255}", blob.name
    ):
        raise ValueError("O nome do blob do plano é inválido")


def _uuid_text(value: object, name: str) -> str:
    try:
        normalized = str(UUID(str(value)))
    except (TypeError, ValueError, AttributeError):
        raise ValueError(f"{name} precisa ser um UUID") from None
    if normalized != str(value).casefold():
        raise ValueError(f"{name} precisa estar normalizado")
    return normalized


def _timestamp(value: datetime) -> datetime:
    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise ValueError("O instante do plano precisa ter timezone")
    return value.astimezone(UTC).replace(microsecond=0)


def _required_string(value: dict[str, Any], key: str) -> str:
    item = value.get(key)
    if not isinstance(item, str):
        raise ValueError(f"{key} precisa ser texto")
    return item


def _required_int(value: dict[str, Any], key: str) -> int:
    item = value.get(key)
    if not isinstance(item, int) or isinstance(item, bool):
        raise ValueError(f"{key} precisa ser inteiro")
    return item


def _required_datetime(value: dict[str, Any], key: str) -> datetime:
    try:
        return datetime.fromisoformat(_required_string(value, key))
    except ValueError as error:
        raise ValueError(f"{key} precisa ser ISO 8601") from error


def _required_path(value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or any(not isinstance(part, str) for part in value):
        raise ValueError("target_path precisa ser uma lista de textos")
    return tuple(value)


__all__ = ["DriveMovePlanItem"]
