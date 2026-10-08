"""Authenticated use cases for previewing and approving one Drive move."""

from __future__ import annotations

import hmac
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from uuid import UUID, uuid4

from ...connectors.google_drive import normalize_drive_folder_reference
from ...connectors.google_drive_blob_store import DriveStoredBlob
from ...connectors.google_drive_folder_organizer import (
    DriveFolderConflict,
    GoogleDriveFolderOrganizer,
)
from ...infrastructure.job_store import Job
from .drive_move_plans import DriveMovePlanItem

_PERIOD = re.compile(r"^20\d{2}-(0[1-9]|1[0-2])$")
_APPROVAL_TTL = timedelta(hours=1)
_PLAN_TTL = timedelta(hours=24)


class DriveMovePlanningError(RuntimeError):
    """The document cannot produce a safe, deterministic archive plan."""


class DriveMovePlanNotFound(LookupError):
    """The requested preview is absent from this owner's scope."""


class DriveMovePlanConflict(RuntimeError):
    """The preview changed, expired, or no longer matches the user's confirmation."""


@dataclass(frozen=True)
class ResolvedDriveMoveTarget:
    target_id: str
    category: str
    folder_label: str
    period_layout: str
    connection_id: str
    root_folder_id: str
    drive_resource: Any

    def __post_init__(self) -> None:
        if not isinstance(self.target_id, str) or not re.fullmatch(
            r"[A-Za-z0-9._:-]{1,128}", self.target_id
        ):
            raise ValueError("O destino lógico não é válido")
        if self.category not in {"Contas", "Notas fiscais", "Outros"}:
            raise ValueError("A categoria do destino não é válida")
        if not isinstance(self.folder_label, str) or not self.folder_label.strip():
            raise ValueError("O rótulo de pasta do destino não é válido")
        if self.period_layout != "YYYY/MM":
            raise ValueError("O formato de período do destino não é compatível")
        if not isinstance(self.connection_id, str) or not re.fullmatch(
            r"[A-Za-z0-9._:-]{1,128}", self.connection_id
        ):
            raise ValueError("A conexão Drive não é válida")
        object.__setattr__(
            self,
            "root_folder_id",
            normalize_drive_folder_reference(self.root_folder_id),
        )


class DriveMoveConnectionProvider(Protocol):
    """Resolve a server-owned connection and root for this owner and target."""

    def resolve(self, owner_id: UUID, target_id: str) -> ResolvedDriveMoveTarget: ...


class DriveMoveDocumentRepository(Protocol):
    def get(self, document_id: str) -> dict[str, Any] | None: ...


class DriveMoveTargetRepository(Protocol):
    def list_targets(self, kind: str) -> list[dict[str, Any]]: ...


class DriveMovePlanStore(Protocol):
    def create(
        self, plan: DriveMovePlanItem, *, now: datetime | None = None
    ) -> tuple[DriveMovePlanItem, bool]: ...

    def get(self, plan_id: str, plan_item_id: str) -> DriveMovePlanItem | None: ...


class DriveMoveApprovalStore(Protocol):
    def approve_and_enqueue(
        self, command: Any, *, now: datetime | None = None
    ) -> tuple[Job, bool]: ...


@dataclass(frozen=True)
class DriveMovePlanPreview:
    plan: DriveMovePlanItem
    document_name: str
    source_folder_name: str
    category: str
    target_name: str
    period: str

    def to_dict(self) -> dict[str, object]:
        return {
            "plan_id": self.plan.plan_id,
            "plan_item_id": self.plan.plan_item_id,
            "plan_hash": self.plan.plan_hash,
            "document_id": self.plan.document_id,
            "document_revision": self.plan.document_revision,
            "document_name": self.document_name,
            "source_folder_id": self.plan.expected_source_folder_id,
            "source_folder_name": self.source_folder_name,
            "category": self.category,
            "target_name": self.target_name,
            "period": self.period,
            "target_path": list(self.plan.target_path),
            "expires_at": self.plan.expires_at.isoformat(timespec="seconds"),
        }


class DriveMovePlanService:
    """Build plans from a confirmed document revision; clients cannot choose paths."""

    def __init__(
        self,
        *,
        owner_id: UUID | str,
        documents: DriveMoveDocumentRepository,
        targets: DriveMoveTargetRepository,
        connections: DriveMoveConnectionProvider,
        plans: DriveMovePlanStore,
        approvals: DriveMoveApprovalStore,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        try:
            self.owner_id = UUID(str(owner_id))
        except (AttributeError, TypeError, ValueError):
            raise ValueError("owner_id precisa ser um UUID válido") from None
        self.documents = documents
        self.targets = targets
        self.connections = connections
        self.plans = plans
        self.approvals = approvals
        self.clock = clock

    def create_preview(
        self, document_id: str, *, expected_revision: int
    ) -> DriveMovePlanPreview:
        if (
            not isinstance(expected_revision, int)
            or isinstance(expected_revision, bool)
            or expected_revision < 1
        ):
            raise DriveMovePlanningError("A revisão esperada precisa ser positiva")
        document = self.documents.get(document_id)
        if document is None:
            raise DriveMovePlanNotFound(document_id)
        revision = document.get("revision")
        if revision != expected_revision:
            raise DriveMovePlanConflict(
                "A classificação mudou; recarregue o documento antes de planejar"
            )
        classification = document.get("classification")
        if (
            not isinstance(classification, dict)
            or classification.get("confirmed") is not True
        ):
            raise DriveMovePlanningError(
                "Confirme a classificação antes de criar uma prévia de arquivamento"
            )

        category = classification.get("category")
        if category not in {"Contas", "Notas fiscais", "Outros"}:
            raise DriveMovePlanningError("A categoria ainda não pode ser arquivada")
        target_id = classification.get("target_id")
        target_name = classification.get("target_name")
        if not isinstance(target_id, str) or not target_id.strip():
            raise DriveMovePlanningError("Selecione uma conta ou assunto de destino")
        target_kind = "account" if category == "Contas" else "subject"
        target = next(
            (
                item
                for item in self.targets.list_targets(target_kind)
                if item.get("id") == target_id
            ),
            None,
        )
        if (
            target is None
            or target.get("active") is not True
            or target.get("category") != category
        ):
            raise DriveMovePlanningError(
                "O destino da classificação não está mais ativo; revise o documento"
            )
        folder_label = target.get("folder_label")
        if not isinstance(folder_label, str) or not folder_label.strip():
            raise DriveMovePlanningError("O destino não tem uma pasta configurada")
        if target.get("period_layout") != "YYYY/MM":
            raise DriveMovePlanningError(
                "O formato de pastas configurado ainda não é compatível"
            )
        period = classification.get("period")
        if not isinstance(period, str) or not _PERIOD.fullmatch(period):
            raise DriveMovePlanningError(
                "Informe a competência ou período antes de arquivar"
            )
        year, month = period.split("-")
        target_path = (category, folder_label, year, month)

        storage_key = document.get("storage_key")
        if not isinstance(storage_key, str) or not storage_key.startswith("gdrive:"):
            raise DriveMovePlanningError(
                "Este documento ainda não tem um arquivo verificado no Google Drive"
            )
        file_id = storage_key.removeprefix("gdrive:")
        try:
            blob = DriveStoredBlob(
                sha256=document["sha256"],
                size_bytes=document["size_bytes"],
                detected_mime=document["mime_type"],
                storage_key=storage_key,
                file_id=file_id,
                name=document["name"],
                created=False,
            )
        except (KeyError, TypeError, ValueError) as error:
            raise DriveMovePlanningError(
                "Os metadados do arquivo não podem ser usados para arquivamento"
            ) from error

        destination = self.connections.resolve(self.owner_id, target_id)
        if (
            destination.target_id != target_id
            or destination.category != category
            or destination.folder_label != folder_label
            or destination.period_layout != target.get("period_layout")
        ):
            raise DriveMovePlanConflict(
                "O destino mudou durante a criação da prévia; recarregue o documento"
            )
        organizer = GoogleDriveFolderOrganizer(
            destination.drive_resource, destination.root_folder_id
        )
        try:
            source_metadata = organizer.verify_blob(blob)
        except DriveFolderConflict as error:
            raise DriveMovePlanConflict(
                "O arquivo mudou ou não corresponde à raiz Drive configurada"
            ) from error
        capabilities = source_metadata.get("capabilities")
        if (
            not isinstance(capabilities, Mapping)
            or capabilities.get("canMoveItemWithinDrive") is not True
        ):
            raise DriveMovePlanningError(
                "A conta conectada não pode mover este arquivo"
            )
        source_parents = source_metadata.get("parents")
        if not isinstance(source_parents, list) or len(source_parents) != 1:
            raise DriveMovePlanningError(
                "Não foi possível determinar a pasta atual do arquivo"
            )
        try:
            source_folder = organizer.verify_folder(str(source_parents[0]))
        except DriveFolderConflict as error:
            raise DriveMovePlanConflict(
                "A pasta atual mudou ou não corresponde à raiz Drive configurada"
            ) from error
        source_folder_name = source_folder.get("name")
        if not isinstance(source_folder_name, str) or not source_folder_name:
            raise DriveMovePlanConflict(
                "Não foi possível identificar a pasta atual do arquivo"
            )

        moment = _timestamp(self.clock())
        plan = DriveMovePlanItem(
            plan_id=str(uuid4()),
            plan_item_id=str(uuid4()),
            created_by=str(self.owner_id),
            created_at=moment,
            expires_at=moment + _PLAN_TTL,
            document_id=document_id,
            document_revision=expected_revision,
            target_id=target_id,
            drive_connection_id=destination.connection_id,
            root_folder_id=destination.root_folder_id,
            expected_source_folder_id=str(source_parents[0]),
            target_path=target_path,
            blob=blob,
        )
        try:
            self.plans.create(plan, now=moment)
        except DriveMovePlanConflict as error:
            raise DriveMovePlanConflict(
                "A revisão ou os metadados mudaram durante a criação da prévia"
            ) from error
        return DriveMovePlanPreview(
            plan=plan,
            document_name=str(document.get("name") or blob.name),
            source_folder_name=source_folder_name,
            category=category,
            target_name=str(target.get("name") or target_name or ""),
            period=period,
        )

    def approve(
        self, plan_id: str, plan_item_id: str, *, expected_plan_hash: str
    ) -> dict[str, object]:
        plan = self.plans.get(plan_id, plan_item_id)
        if plan is None or plan.created_by != str(self.owner_id):
            raise DriveMovePlanNotFound(plan_item_id)
        if not isinstance(expected_plan_hash, str) or not hmac.compare_digest(
            expected_plan_hash, plan.plan_hash
        ):
            raise DriveMovePlanConflict(
                "A prévia foi alterada; gere uma nova antes de aprovar"
            )
        moment = _timestamp(self.clock())
        try:
            command = plan.approve(
                approval_id=str(uuid4()),
                approved_by=str(self.owner_id),
                approved_at=moment,
                approval_expires_at=moment + _APPROVAL_TTL,
            )
        except (PermissionError, ValueError) as error:
            raise DriveMovePlanConflict(
                "A prévia expirou ou não pode mais ser aprovada"
            ) from error
        job, created = self.approvals.approve_and_enqueue(command, now=moment)
        return {
            "job_id": job.id,
            "status": job.status,
            "created": created,
            "plan_id": plan.plan_id,
            "plan_item_id": plan.plan_item_id,
        }


def _timestamp(value: datetime) -> datetime:
    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise ValueError("O instante precisa ter timezone")
    return value.astimezone(UTC).replace(microsecond=0)


__all__ = [
    "DriveMoveConnectionProvider",
    "DriveMovePlanConflict",
    "DriveMovePlanNotFound",
    "DriveMovePlanPreview",
    "DriveMovePlanService",
    "DriveMovePlanningError",
    "ResolvedDriveMoveTarget",
]
