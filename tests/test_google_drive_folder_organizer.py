from __future__ import annotations

import re
from io import BytesIO
from typing import Any

import pytest

from financial_interpreter.connectors.google_drive_blob_store import (
    GoogleDriveBlobStore,
)
from financial_interpreter.connectors.google_drive_files import _TEST_CONTENT
from financial_interpreter.connectors.google_drive_folder_organizer import (
    DriveFolderConflict,
    DriveFolderOperationError,
    DriveFolderReference,
    GoogleDriveFolderOrganizer,
)


class _Request:
    def __init__(self, response: Any) -> None:
        self.response = response

    def execute(self) -> Any:
        return dict(self.response) if isinstance(self.response, dict) else self.response


class _MediaUpload:
    def __init__(self, content: bytes) -> None:
        self.content = content

    def getbytes(self, start: int, end: int) -> bytes:
        return self.content[start:end]


class _Files:
    def __init__(self) -> None:
        self.items: dict[str, dict[str, Any]] = {
            "test-root": {
                "id": "test-root",
                "name": "Synthetic test root",
                "mimeType": "application/vnd.google-apps.folder",
                "parents": [],
                "capabilities": {"canAddChildren": True},
                "trashed": False,
            }
        }
        self.create_calls: list[dict[str, Any]] = []
        self.get_calls: list[dict[str, Any]] = []
        self.list_calls: list[dict[str, Any]] = []
        self.update_calls: list[dict[str, Any]] = []
        self.next_id = 0

    def create(self, **kwargs: Any) -> _Request:
        self.create_calls.append(kwargs)
        self.next_id += 1
        body = kwargs["body"]
        is_folder = body.get("mimeType") == "application/vnd.google-apps.folder"
        content = (
            kwargs["media_body"].getbytes(0, len(_TEST_CONTENT))
            if not is_folder
            else b""
        )
        item = {
            "id": f"synthetic-item-{self.next_id}",
            **body,
            "size": str(len(content)) if not is_folder else None,
            "trashed": False,
            "capabilities": (
                {"canAddChildren": True}
                if is_folder
                else {"canDownload": True, "canMoveItemWithinDrive": True}
            ),
            "content": content,
        }
        self.items[item["id"]] = item
        return _Request(item)

    def get(self, **kwargs: Any) -> _Request:
        self.get_calls.append(kwargs)
        return _Request(self.items[kwargs["fileId"]])

    def get_media(self, **kwargs: Any) -> _Request:
        return _Request(self.items[kwargs["fileId"]]["content"])

    def list(self, **kwargs: Any) -> _Request:
        self.list_calls.append(kwargs)
        parent = re.search(r"'([^']+)' in parents", kwargs["q"])
        name = re.search(r"name = '((?:\\'|[^'])*)'", kwargs["q"])
        requested_name = name.group(1).replace("\\'", "'") if name else None
        files = [
            item
            for item in self.items.values()
            if item.get("parents") == [parent.group(1) if parent else None]
            and (requested_name is None or item.get("name") == requested_name)
            and item.get("trashed") is not True
        ]
        return _Request({"files": files})

    def update(self, **kwargs: Any) -> _Request:
        self.update_calls.append(kwargs)
        item = self.items[kwargs["fileId"]]
        if kwargs.get("addParents"):
            item["parents"] = [kwargs["addParents"]]
        if kwargs.get("body"):
            item.update(kwargs["body"])
        return _Request(item)


class _Drive:
    def __init__(self) -> None:
        self.files_resource = _Files()
        self.files_resource.items["other-root"] = {
            "id": "other-root",
            "name": "Other root",
            "mimeType": "application/vnd.google-apps.folder",
            "parents": [],
            "capabilities": {"canAddChildren": True},
            "trashed": False,
        }

    def files(self) -> _Files:
        return self.files_resource


def test_ensures_a_deterministic_nested_path_and_moves_the_same_blob():
    drive = _Drive()
    blob_store = GoogleDriveBlobStore(drive, "test-root")
    organizer = GoogleDriveFolderOrganizer(drive, "test-root")
    blob = blob_store.put(BytesIO(_TEST_CONTENT))
    path = ("Contas", "Energia sintética", "2026", "09")

    destination = organizer.ensure_path(path)
    repeated_destination = organizer.ensure_path(path)
    moved = organizer.move_blob(blob, destination)
    repeated_move = organizer.move_blob(blob, destination)

    assert destination == repeated_destination
    assert destination.relative_path == path
    assert moved["id"] == blob.file_id
    assert moved["parents"] == [destination.folder_id]
    assert repeated_move["parents"] == [destination.folder_id]
    assert len(drive.files_resource.create_calls) == 5
    assert all(call["supportsAllDrives"] for call in drive.files_resource.create_calls)
    assert drive.files_resource.items[blob.file_id]["parents"] == [
        destination.folder_id
    ]
    assert len(drive.files_resource.update_calls) == 1
    assert drive.files_resource.update_calls[0]["removeParents"] == "test-root"


@pytest.mark.parametrize("segments", [(), ("..",), ("a/b",), ("a\\b",), ("\x00",)])
def test_rejects_unsafe_path_segments_before_drive_calls(segments):
    drive = _Drive()
    organizer = GoogleDriveFolderOrganizer(drive, "test-root")

    with pytest.raises(ValueError):
        organizer.ensure_path(segments)

    assert drive.files_resource.get_calls == []
    assert drive.files_resource.create_calls == []


def test_refuses_destination_from_another_configured_root():
    drive = _Drive()
    organizer = GoogleDriveFolderOrganizer(drive, "test-root")
    outside = GoogleDriveFolderOrganizer(drive, "other-root").ensure_path(("Other",))

    with pytest.raises(DriveFolderOperationError):
        organizer.move_blob(
            GoogleDriveBlobStore(drive, "test-root").put(BytesIO(_TEST_CONTENT)),
            outside,
        )

    assert drive.files_resource.update_calls == []


def test_refuses_changed_source_snapshot_before_moving_file():
    drive = _Drive()
    blob = GoogleDriveBlobStore(drive, "test-root").put(BytesIO(_TEST_CONTENT))
    organizer = GoogleDriveFolderOrganizer(drive, "test-root")
    original = organizer.ensure_path(("Original",))
    changed = organizer.ensure_path(("Changed elsewhere",))
    destination = organizer.ensure_path(("Destination",))
    drive.files_resource.items[blob.file_id]["parents"] = [changed.folder_id]

    with pytest.raises(DriveFolderConflict):
        organizer.move_blob(
            blob,
            destination,
            expected_source_folder_id=original.folder_id,
        )

    assert drive.files_resource.update_calls == []


def test_find_path_and_verify_blob_are_read_only():
    drive = _Drive()
    blob = GoogleDriveBlobStore(drive, "test-root").put(BytesIO(_TEST_CONTENT))
    creates_before = len(drive.files_resource.create_calls)
    organizer = GoogleDriveFolderOrganizer(drive, "test-root")

    assert organizer.find_path(("Missing", "Month")) is None
    metadata = organizer.verify_blob(blob)

    assert metadata["id"] == blob.file_id
    assert metadata["parents"] == ["test-root"]
    assert len(drive.files_resource.create_calls) == creates_before
    assert drive.files_resource.update_calls == []


def test_synthetic_container_is_marked_and_reversibly_trashed_after_move_back():
    drive = _Drive()
    root_store = GoogleDriveBlobStore(drive, "test-root")
    organizer = GoogleDriveFolderOrganizer(drive, "test-root")
    run_id = "88d30aa1-7167-4ec6-b246-60844a57a48e"
    container_name = f"financial-interpreter-organizer-test-{run_id}"
    container = organizer.ensure_path((container_name,), test_run_id=run_id)
    destination = organizer.ensure_path(
        (container_name, "Contas", "Energia sintetica", "2026", "09"),
        test_run_id=run_id,
    )
    blob = root_store.put(BytesIO(_TEST_CONTENT), test_run_id=run_id)

    moved = organizer.move_blob(blob, destination)
    target_store = GoogleDriveBlobStore(drive, destination.folder_id)
    with target_store.open_verified(
        blob.storage_key, blob.sha256, blob.size_bytes
    ) as stream:
        assert stream.read() == _TEST_CONTENT
    assert moved["parents"] == [destination.folder_id]

    root_reference = DriveFolderReference("test-root", "test-root", ())
    restored = organizer.move_blob(blob, root_reference)
    trashed = organizer.trash_test_container(container, run_id)
    trashed_again = organizer.trash_test_container(container, run_id)

    assert restored["parents"] == ["test-root"]
    assert trashed["id"] == container.test_container_id
    assert trashed["trashed"] is True
    assert trashed_again["trashed"] is True
    assert drive.files_resource.items[blob.file_id]["parents"] == ["test-root"]
