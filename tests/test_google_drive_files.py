from __future__ import annotations

import unittest
from io import BytesIO
from typing import Any

from pypdf import PdfReader

from financial_interpreter.connectors.google_drive_blob_store import (
    GoogleDriveBlobStore,
)
from financial_interpreter.connectors.google_drive_files import (
    _TEST_CONTENT,
    GoogleDriveFileOperationError,
    GoogleDriveSyntheticFileClient,
)
from financial_interpreter.infrastructure.file_store import (
    BlobIntegrityError,
    BlobStoreError,
)


class _Request:
    def __init__(self, response: Any) -> None:
        self.response = response

    def execute(self) -> Any:
        return dict(self.response) if isinstance(self.response, dict) else self.response


class _Files:
    def __init__(self) -> None:
        self.items: dict[str, dict[str, Any]] = {}
        self.create_calls: list[dict[str, Any]] = []
        self.get_calls: list[dict[str, Any]] = []
        self.media_calls: list[dict[str, Any]] = []
        self.list_calls: list[dict[str, Any]] = []
        self.update_calls: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> _Request:
        self.create_calls.append(kwargs)
        body = kwargs["body"]
        item = {
            "id": "synthetic-file-1",
            **body,
            "size": str(len(kwargs["media_body"].getbytes(0, len(_TEST_CONTENT)))),
            "trashed": False,
            "capabilities": {"canDownload": True},
            "content": kwargs["media_body"].getbytes(0, len(_TEST_CONTENT)),
        }
        self.items[item["id"]] = item
        return _Request(item)

    def get(self, **kwargs: Any) -> _Request:
        self.get_calls.append(kwargs)
        return _Request(self.items[kwargs["fileId"]])

    def get_media(self, **kwargs: Any) -> _Request:
        self.media_calls.append(kwargs)
        return _Request(self.items[kwargs["fileId"]]["content"])

    def list(self, **kwargs: Any) -> _Request:
        self.list_calls.append(kwargs)
        return _Request({"files": list(self.items.values())})

    def update(self, **kwargs: Any) -> _Request:
        self.update_calls.append(kwargs)
        item = self.items[kwargs["fileId"]]
        item.update(kwargs["body"])
        return _Request(item)


class _Drive:
    def __init__(self) -> None:
        self.files_resource = _Files()
        self.files_resource.items["test-root"] = {
            "id": "test-root",
            "name": "Synthetic test root",
            "mimeType": "application/vnd.google-apps.folder",
            "parents": [],
            "capabilities": {"canAddChildren": True},
            "trashed": False,
        }

    def files(self) -> _Files:
        return self.files_resource


class GoogleDriveSyntheticFileTests(unittest.TestCase):
    def test_create_verify_and_reversibly_trash_only_the_marked_test_file(self):
        self.assertEqual(len(PdfReader(BytesIO(_TEST_CONTENT)).pages), 1)
        drive = _Drive()
        client = GoogleDriveSyntheticFileClient(drive)
        run_id = "88d30aa1-7167-4ec6-b246-60844a57a48e"

        created = client.create_test_artifact("test-root", run_id)
        repeated_create = client.create_test_artifact("test-root", run_id)
        verified = client.verify_test_artifact("test-root", created["id"], run_id)
        content_check = client.verify_test_artifact_content(
            "test-root", created["id"], run_id
        )
        trashed = client.trash_test_artifact("test-root", created["id"], run_id)
        repeated_trash = client.trash_test_artifact("test-root", created["id"], run_id)

        self.assertEqual(
            created["name"], f"financial-interpreter-drive-test-{run_id}.pdf"
        )
        self.assertEqual(created["parents"], ["test-root"])
        self.assertEqual(repeated_create["id"], created["id"])
        self.assertEqual(verified["id"], created["id"])
        self.assertTrue(content_check["content_verified"])
        self.assertEqual(content_check["content_size_bytes"], len(_TEST_CONTENT))
        self.assertEqual(trashed["id"], created["id"])
        self.assertTrue(trashed["trashed"])
        self.assertTrue(repeated_trash["trashed"])

        create_call = drive.files_resource.create_calls[0]
        self.assertTrue(create_call["supportsAllDrives"])
        self.assertEqual(create_call["body"]["parents"], ["test-root"])
        self.assertEqual(create_call["media_body"].mimetype(), "application/pdf")
        self.assertEqual(
            drive.files_resource.items[created["id"]]["content"], _TEST_CONTENT
        )
        self.assertEqual(len(drive.files_resource.update_calls), 1)
        self.assertEqual(len(drive.files_resource.create_calls), 1)
        self.assertEqual(
            drive.files_resource.update_calls[0]["body"], {"trashed": True}
        )
        self.assertTrue(drive.files_resource.update_calls[0]["supportsAllDrives"])

    def test_refuses_to_trash_an_item_from_another_folder(self):
        drive = _Drive()
        client = GoogleDriveSyntheticFileClient(drive)
        run_id = "88d30aa1-7167-4ec6-b246-60844a57a48e"
        client.create_test_artifact("test-root", run_id)

        with self.assertRaises(GoogleDriveFileOperationError):
            client.trash_test_artifact("other-root", "synthetic-file-1", run_id)

        self.assertEqual(drive.files_resource.update_calls, [])

    def test_reconciles_a_create_timeout_by_private_marker_and_folder(self):
        drive = _Drive()
        normal_files = drive.files_resource

        class TimeoutAfterCreate(_Files):
            def create(self, **kwargs: Any) -> _Request:
                normal_files.create(**kwargs)
                raise TimeoutError("simulated lost response")

            def list(self, **kwargs: Any) -> _Request:
                normal_files.list(**kwargs)
                return _Request({"files": list(normal_files.items.values())})

            def get(self, **kwargs: Any) -> _Request:
                return normal_files.get(**kwargs)

            def get_media(self, **kwargs: Any) -> _Request:
                return normal_files.get_media(**kwargs)

            def update(self, **kwargs: Any) -> _Request:
                return normal_files.update(**kwargs)

        drive.files_resource = TimeoutAfterCreate()
        client = GoogleDriveSyntheticFileClient(drive)
        run_id = "88d30aa1-7167-4ec6-b246-60844a57a48e"

        created = client.create_test_artifact("test-root", run_id)
        found = client.find_test_artifacts("test-root", run_id)

        self.assertEqual(created["id"], "synthetic-file-1")
        self.assertEqual([item["id"] for item in found], ["synthetic-file-1"])
        query = normal_files.list_calls[0]["q"]
        self.assertIn("'test-root' in parents", query)
        self.assertIn(f"value='{run_id}'", query)
        self.assertTrue(normal_files.list_calls[0]["supportsAllDrives"])

    def test_blob_store_reads_only_files_under_its_configured_root(self):
        drive = _Drive()
        store = GoogleDriveBlobStore(drive, "test-root")
        created = store.put(BytesIO(_TEST_CONTENT))

        with store.open_verified(
            created.storage_key, created.sha256, created.size_bytes
        ) as content:
            self.assertEqual(content.read(), _TEST_CONTENT)

        with self.assertRaises(BlobIntegrityError):
            GoogleDriveBlobStore(drive, "different-root").open_verified(
                created.storage_key, created.sha256, created.size_bytes
            )

        drive.files_resource.items[created.file_id]["content"] = b"tampered"
        with self.assertRaises(BlobIntegrityError):
            store.open_verified(created.storage_key, created.sha256, created.size_bytes)

    def test_refuses_content_download_when_drive_capability_disallows_it(self):
        drive = _Drive()
        store = GoogleDriveBlobStore(drive, "test-root")
        created = store.put(BytesIO(_TEST_CONTENT))
        drive.files_resource.items[created.file_id]["capabilities"]["canDownload"] = False
        downloads_before = len(drive.files_resource.media_calls)

        with self.assertRaises(BlobStoreError):
            store.open_verified(created.storage_key, created.sha256, created.size_bytes)

        self.assertEqual(len(drive.files_resource.media_calls), downloads_before)

    def test_rejects_non_uuid_run_id_before_any_drive_call(self):
        drive = _Drive()
        client = GoogleDriveSyntheticFileClient(drive)

        with self.assertRaises(ValueError):
            client.create_test_artifact("test-root", "not-a-uuid")

        self.assertEqual(drive.files_resource.create_calls, [])


if __name__ == "__main__":
    unittest.main()
