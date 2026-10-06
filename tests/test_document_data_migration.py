from __future__ import annotations

import io
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from financial_interpreter.infrastructure.database import DocumentsDatabase
from financial_interpreter.infrastructure.document_data_migration import (
    DocumentDataMigrationError,
    migrate_document_data,
)
from financial_interpreter.infrastructure.file_store import DocumentBlobStore
from financial_interpreter.modules.documents.repository import DocumentRepository
from financial_interpreter.modules.documents.service import DocumentService

SYNTHETIC_XML = b"""<?xml version="1.0"?>
<NFe><infNFe><ide><dhEmi>2026-10-06</dhEmi></ide>
<emit><xNome>Empresa Sintetica</xNome></emit>
<total><ICMSTot><vNF>42.00</vNF></ICMSTot></total></infNFe></NFe>
"""


class DocumentDataMigrationTests(unittest.TestCase):
    def make_source(self, root: Path, content: bytes = SYNTHETIC_XML) -> Path:
        database_path = root / "legacy.sqlite3"
        database = DocumentsDatabase(database_path)
        database.apply_migrations()
        service = DocumentService(
            DocumentRepository(database), DocumentBlobStore(root / "documents")
        )
        service.receive(io.BytesIO(content), "synthetic-invoice.xml")
        with sqlite3.connect(database_path) as connection:
            connection.execute("CREATE TABLE transactions (id TEXT PRIMARY KEY, amount TEXT)")
            connection.execute("INSERT INTO transactions VALUES ('finance-row', '99.99')")
        return database_path

    def test_dry_run_is_read_only_and_apply_copies_only_documents_and_blobs(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = self.make_source(root / "source")
            target = root / "separate" / "documents.sqlite3"

            preview = migrate_document_data(source, target)

            self.assertFalse(preview.applied)
            self.assertEqual(preview.table_counts["documents"], 1)
            self.assertEqual(preview.blob_count, 1)
            self.assertFalse(target.exists())
            self.assertFalse((target.parent / "documents").exists())

            result = migrate_document_data(source, target, apply=True)

            self.assertTrue(result.applied)
            self.assertFalse(result.already_copied)
            with sqlite3.connect(source) as source_connection:
                self.assertEqual(
                    source_connection.execute("SELECT count(*) FROM documents").fetchone(),
                    (1,),
                )
                self.assertEqual(
                    source_connection.execute(
                        "SELECT amount FROM transactions WHERE id='finance-row'"
                    ).fetchone(),
                    ("99.99",),
                )
            with sqlite3.connect(target) as target_connection:
                self.assertEqual(
                    target_connection.execute("SELECT count(*) FROM documents").fetchone(),
                    (1,),
                )
                self.assertIsNone(
                    target_connection.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='transactions'"
                    ).fetchone()
                )
            with sqlite3.connect(source) as source_connection:
                source_blob = source_connection.execute(
                    "SELECT storage_key,sha256,size_bytes FROM document_blobs"
                ).fetchone()
            self.assertTrue(
                DocumentBlobStore(target.parent / "documents").verify(*source_blob)
            )

            repeat = migrate_document_data(source, target, apply=True)
            self.assertFalse(repeat.applied)
            self.assertTrue(repeat.already_copied)

    def test_refuses_nonempty_unrelated_destination_without_mutating_source(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = self.make_source(root / "source")
            target = root / "target.sqlite3"
            with sqlite3.connect(target) as connection:
                connection.execute("CREATE TABLE unrelated (id TEXT)")

            with self.assertRaisesRegex(DocumentDataMigrationError, "SQLite dedicado"):
                migrate_document_data(source, target, apply=True)

            with sqlite3.connect(source) as connection:
                self.assertEqual(connection.execute("SELECT count(*) FROM documents").fetchone(), (1,))

    def test_missing_or_corrupt_source_blob_stops_before_creating_target(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = self.make_source(root / "source")
            with sqlite3.connect(source) as connection:
                storage_key = connection.execute(
                    "SELECT storage_key FROM document_blobs"
                ).fetchone()[0]
            (source.parent / "documents" / storage_key).unlink()
            target = root / "separate" / "documents.sqlite3"

            with self.assertRaisesRegex(DocumentDataMigrationError, "arquivo original"):
                migrate_document_data(source, target, apply=True)

            self.assertFalse(target.exists())
            with sqlite3.connect(source) as connection:
                self.assertEqual(connection.execute("SELECT count(*) FROM documents").fetchone(), (1,))

    def test_rejects_same_database_or_blob_root(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = self.make_source(root / "source")
            with self.assertRaisesRegex(DocumentDataMigrationError, "arquivos diferentes"):
                migrate_document_data(source, source)
            with self.assertRaisesRegex(DocumentDataMigrationError, "bibliotecas de blobs"):
                migrate_document_data(
                    source,
                    root / "separate.sqlite3",
                    source_documents_root=source.parent / "documents",
                    target_documents_root=source.parent / "documents",
                )


if __name__ == "__main__":
    unittest.main()
