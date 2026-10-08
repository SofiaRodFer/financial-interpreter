import hashlib
import io
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from financial_interpreter.bootstrap.settings import Settings
from financial_interpreter.connectors.extraction import macos_vision
from financial_interpreter.connectors.extraction.local_documents import (
    extract_local_document,
)
from financial_interpreter.infrastructure.composition import (
    build_document_infrastructure,
)
from financial_interpreter.infrastructure.database import DocumentsDatabase
from financial_interpreter.infrastructure.file_store import (
    BlobTooLarge,
    DocumentBlobStore,
    UnsupportedBlob,
)
from financial_interpreter.infrastructure.postgres.document_reads import (
    PostgresDocumentRepository,
)
from financial_interpreter.modules.documents.repository import (
    DocumentRepository,
)
from financial_interpreter.modules.documents.repository_port import (
    DocumentRepositoryPort,
)
from financial_interpreter.modules.documents.routes import (
    BillPaymentGroupLink,
    BillPaymentGroupMember,
    BillPaymentGroupUnlink,
    ClassificationUpdate,
    create_documents_router,
)
from financial_interpreter.modules.documents.rules_service import RuleService
from financial_interpreter.modules.documents.service import DocumentService

NFE_XML = """<?xml version="1.0" encoding="UTF-8"?>
<nfeProc xmlns="http://www.portalfiscal.inf.br/nfe">
  <NFe>
    <infNFe Id="NFe35261012345678000123550010000001231000001234">
      <ide><dhEmi>2026-10-06T10:00:00-03:00</dhEmi></ide>
      <emit><CNPJ>12345678000123</CNPJ><xNome>Fornecedor Sintético</xNome></emit>
      <total><ICMSTot><vNF>123.45</vNF></ICMSTot></total>
    </infNFe>
  </NFe>
</nfeProc>
""".encode()


class DocumentFoundationTests(unittest.TestCase):
    def test_sqlite_and_postgres_repositories_share_the_document_service_port(self):
        with TemporaryDirectory() as directory:
            sqlite_repository = DocumentRepository(
                DocumentsDatabase(Path(directory) / "documents.sqlite3")
            )
            postgres_repository = PostgresDocumentRepository(
                SimpleNamespace(), "9aaabcde-f012-4abc-8def-0123456789ab"
            )

            self.assertIsInstance(sqlite_repository, DocumentRepositoryPort)
            self.assertIsInstance(postgres_repository, DocumentRepositoryPort)

    def test_document_infrastructure_can_use_a_separate_sqlite_database(self):
        with TemporaryDirectory() as directory:
            financial_path = Path(directory) / "financial.sqlite3"
            documents_path = Path(directory) / "documents.sqlite3"
            settings = Settings(
                database_path=financial_path,
                documents_database_path=documents_path,
            )
            infrastructure = build_document_infrastructure(settings)

            self.assertEqual(infrastructure.database.path, documents_path.resolve())
            self.assertEqual(
                infrastructure.documents_root,
                (documents_path.parent / "documents").resolve(),
            )
            self.assertEqual(infrastructure.initialize_schema(), [1, 2, 3, 4, 5])

            with sqlite3.connect(financial_path) as financial:
                self.assertIsNone(
                    financial.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='document_blobs'"
                    ).fetchone()
                )
            with sqlite3.connect(documents_path) as documents:
                self.assertIsNotNone(
                    documents.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='document_blobs'"
                    ).fetchone()
                )
                self.assertIsNone(
                    documents.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='transactions'"
                    ).fetchone()
                )

    def test_document_infrastructure_accepts_an_explicit_blob_store_port(self):
        class FakeBlobStore:
            def put(self, source):
                raise AssertionError("the composition must not write a blob")

            def open_verified(self, storage_key, expected_sha256, expected_size):
                raise AssertionError("the composition must not read a blob")

        with TemporaryDirectory() as directory:
            documents_path = Path(directory) / "documents.sqlite3"
            settings = Settings(
                database_path=Path(directory) / "financial.sqlite3",
                documents_database_path=documents_path,
            )
            remote_blobs = FakeBlobStore()

            infrastructure = build_document_infrastructure(
                settings, blob_store=remote_blobs
            )

            self.assertIs(infrastructure.blobs, remote_blobs)
            self.assertIsNone(infrastructure.documents_root)
            self.assertEqual(infrastructure.database.path, documents_path.resolve())
            self.assertFalse(documents_path.exists())

    def test_blob_store_detects_content_deduplicates_and_enforces_limits(self):
        with TemporaryDirectory() as directory:
            store = DocumentBlobStore(directory, max_bytes=64)
            content = b"%PDF-1.7\nsynthetic document"
            first = store.put(io.BytesIO(content))
            second = store.put(io.BytesIO(content))

            self.assertTrue(first.created)
            self.assertFalse(second.created)
            self.assertEqual(first.sha256, hashlib.sha256(content).hexdigest())
            self.assertEqual(first.storage_key, second.storage_key)
            self.assertTrue(
                store.verify(first.storage_key, first.sha256, first.size_bytes)
            )
            with store.open(first.storage_key) as stored:
                self.assertEqual(stored.read(), content)
            with self.assertRaises(BlobTooLarge):
                DocumentBlobStore(directory, max_bytes=4).put(io.BytesIO(content))
            with self.assertRaises(UnsupportedBlob):
                store.put(io.BytesIO(b"<!DOCTYPE x [<!ENTITY e 'x'>]><x>&e;</x>"))

    def test_migration_preserves_legacy_database_and_is_repeatable(self):
        with TemporaryDirectory() as directory:
            path = f"{directory}/financial.sqlite3"
            with sqlite3.connect(path) as connection:
                connection.execute(
                    "CREATE TABLE financial_legacy (id TEXT PRIMARY KEY, value TEXT)"
                )
                connection.execute(
                    "INSERT INTO financial_legacy VALUES ('keep', 'unchanged')"
                )

            database = DocumentsDatabase(path)
            applied = database.apply_migrations()
            self.assertEqual(applied, [1, 2, 3, 4, 5])
            self.assertEqual(database.apply_migrations(), [])
            with sqlite3.connect(path) as connection:
                self.assertEqual(
                    connection.execute(
                        "SELECT value FROM financial_legacy WHERE id='keep'"
                    ).fetchone(),
                    ("unchanged",),
                )
                self.assertIsNotNone(
                    connection.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='document_blobs'"
                    ).fetchone()
                )
            backups = list((Path(directory) / "backups").glob("*.sqlite3"))
            self.assertEqual(len(backups), 1)

    def test_duplicate_upload_is_idempotent_and_stale_revision_returns_conflict(self):
        with TemporaryDirectory() as directory:
            database = DocumentsDatabase(f"{directory}/financial.sqlite3")
            database.apply_migrations()
            blobs = DocumentBlobStore(f"{directory}/documents")
            service = DocumentService(DocumentRepository(database), blobs)

            first = service.receive(io.BytesIO(NFE_XML), "nota.xml")
            duplicate = service.receive(io.BytesIO(NFE_XML), "nota-copia.xml")
            self.assertEqual(first["id"], duplicate["id"])
            self.assertFalse(first["duplicate"])
            self.assertTrue(duplicate["duplicate"])
            self.assertEqual(duplicate["source_count"], 1)
            self.assertEqual(service.summary(), {"total": 1, "pending": 1})
            self.assertEqual(
                first["classification"]["target_name"], "Fornecedor Sintético"
            )
            self.assertEqual(first["classification"]["amount"], "123.45")
            self.assertEqual(first["field_origins"]["amount"]["extractor_version"], "3")

            app = FastAPI()
            router = create_documents_router(service)
            app.include_router(router)
            with TestClient(app) as client:
                content = client.get(f"/api/documents/{first['id']}/content")
                self.assertEqual(content.status_code, 200)
                self.assertEqual(content.content, NFE_XML)
                self.assertEqual(content.headers["content-length"], str(len(NFE_XML)))
                self.assertEqual(content.headers["x-content-type-options"], "nosniff")
                self.assertEqual(content.headers["cache-control"], "private, no-store")

                stored = DocumentRepository(database).get(first["id"])
                blobs.resolve_path(stored["storage_key"]).write_bytes(b"corrupted")
                unavailable = client.get(f"/api/documents/{first['id']}/content")
                self.assertEqual(unavailable.status_code, 410)

            classification_endpoint = next(
                route.endpoint
                for route in router.routes
                if route.path.endswith("/{document_id}/classification")
            )
            payload = {
                "expected_revision": 1,
                "document_type": "nfe",
                "category": "Notas fiscais",
                "target_name": "Fornecedor Sintético",
                "period": "",
                "amount": "123,45",
            }
            request = ClassificationUpdate(**payload)
            updated = classification_endpoint(
                document_id=first["id"],
                request=request,
                http_request=SimpleNamespace(headers={}),
            )
            self.assertEqual(updated["revision"], 2)
            self.assertTrue(updated["classification"]["confirmed"])
            self.assertEqual(updated["decision"]["approval_kind"], "human")
            self.assertFalse(updated["decision"]["result"]["suggestion_applied"])
            with database.connect() as connection:
                persisted = connection.execute(
                    """SELECT dd.decision_kind,da.approval_kind,dd.document_revision
                       FROM document_decisions dd JOIN document_approvals da
                         ON da.decision_id=dd.id WHERE dd.document_id=?""",
                    (first["id"],),
                ).fetchone()
            self.assertEqual(tuple(persisted), ("classification", "human", 2))

            with self.assertRaises(HTTPException) as caught:
                classification_endpoint(
                    document_id=first["id"],
                    request=request,
                    http_request=SimpleNamespace(headers={}),
                )
            self.assertEqual(caught.exception.status_code, 409)
            self.assertIn("recarregue", caught.exception.detail)
            self.assertEqual(service.summary(), {"total": 1, "pending": 0})

    def test_remote_source_identity_is_preserved_and_idempotent(self):
        with TemporaryDirectory() as directory:
            database = DocumentsDatabase(f"{directory}/documents.sqlite3")
            database.apply_migrations()
            service = DocumentService(
                DocumentRepository(database),
                DocumentBlobStore(f"{directory}/documents"),
            )
            first = service.receive(
                io.BytesIO(NFE_XML),
                "nota.xml",
                source_kind="telegram",
                external_key="document-intake:synthetic-001",
            )
            duplicate = service.receive(
                io.BytesIO(NFE_XML),
                "nota.xml",
                source_kind="telegram",
                external_key="document-intake:synthetic-001",
            )

            self.assertEqual(first["id"], duplicate["id"])
            self.assertEqual(duplicate["source_count"], 1)
            with sqlite3.connect(database.path) as connection:
                source = connection.execute(
                    "SELECT source_kind,external_key FROM document_sources"
                ).fetchone()
            self.assertEqual(
                source,
                ("telegram", "document-intake:synthetic-001"),
            )

    def test_bill_payment_groups_require_confirmation_and_can_add_or_remove_receipts(self):
        with TemporaryDirectory() as directory:
            database = DocumentsDatabase(f"{directory}/financial.sqlite3")
            database.apply_migrations()
            service = DocumentService(
                DocumentRepository(database), DocumentBlobStore(f"{directory}/documents")
            )
            rules = RuleService(database)
            account = rules.create_target("account", "Energia", "Energia", "Contas")

            def classified(name: str, document_type: str, period: str = "2026-09"):
                document = service.receive(
                    io.BytesIO(b"%PDF-1.4\nsynthetic-" + name.encode()), name
                )
                return service.revise_classification(
                    document["id"],
                    expected_revision=1,
                    document_type=document_type,
                    category="Contas",
                    target_name="Energia",
                    target_id=account["id"],
                    period=period,
                    amount="184,90",
                )

            bill = classified("fatura-setembro.pdf", "bill")
            receipt = classified("comprovante-setembro.pdf", "payment_receipt", "")
            second_receipt = classified("comprovante-parcial.pdf", "payment_receipt", "")
            router = create_documents_router(service)
            route_request = SimpleNamespace(headers={})

            create_group = next(
                route.endpoint for route in router.routes
                if route.path.endswith("/{document_id}/payment-groups")
            )
            with self.assertRaises(HTTPException) as unconfirmed:
                create_group(
                    bill["id"],
                    BillPaymentGroupLink(
                        related_document_id=receipt["id"], expected_revision=2,
                        related_expected_revision=2, confirm=False,
                    ),
                    route_request,
                )
            self.assertEqual(unconfirmed.exception.status_code, 422)

            group = create_group(
                bill["id"],
                BillPaymentGroupLink(
                    related_document_id=receipt["id"], expected_revision=2,
                    related_expected_revision=2, confirm=True,
                ),
                route_request,
            )
            self.assertEqual({member["role"] for member in group["members"]}, {"bill", "payment_receipt"})
            self.assertEqual(len(service.get_document(bill["id"])["bill_payment_groups"]), 1)

            add_member = next(
                route.endpoint for route in router.routes
                if route.path.endswith("/{document_id}/payment-groups/{group_id}/members")
            )
            updated_group = add_member(
                bill["id"], group["id"],
                BillPaymentGroupMember(
                    related_document_id=second_receipt["id"], expected_revision=2,
                    related_expected_revision=2, expected_group_revision=1, confirm=True,
                ),
                route_request,
            )
            self.assertEqual(updated_group["revision"], 2)
            self.assertEqual(len(updated_group["members"]), 3)

            with self.assertRaises(HTTPException) as stale_group:
                add_member(
                    bill["id"], group["id"],
                    BillPaymentGroupMember(
                        related_document_id=second_receipt["id"], expected_revision=2,
                        related_expected_revision=2, expected_group_revision=1, confirm=True,
                    ),
                    route_request,
                )
            self.assertEqual(stale_group.exception.status_code, 409)

            unlink_member = next(
                route.endpoint for route in router.routes
                if route.path.endswith("/members/{related_document_id}")
            )
            unlinked = unlink_member(
                bill["id"], group["id"], second_receipt["id"],
                BillPaymentGroupUnlink(expected_group_revision=2), route_request,
            )
            self.assertEqual(unlinked["revision"], 3)
            self.assertEqual(len(unlinked["members"]), 2)
            with database.connect() as connection:
                history = connection.execute(
                    """SELECT event_type FROM audit_events WHERE entity_type='document_group'
                       ORDER BY created_at,event_type"""
                ).fetchall()
                removed_at = connection.execute(
                    """SELECT removed_at FROM document_group_members WHERE document_id=?""",
                    (second_receipt["id"],),
                ).fetchone()[0]
            self.assertTrue(removed_at)
            self.assertEqual(
                {row[0] for row in history},
                {"bill_payment_group_created", "bill_payment_member_added", "bill_payment_member_removed"},
            )

    def test_bill_payment_group_rejects_mismatched_account_or_competence(self):
        with TemporaryDirectory() as directory:
            database = DocumentsDatabase(f"{directory}/financial.sqlite3")
            database.apply_migrations()
            service = DocumentService(
                DocumentRepository(database), DocumentBlobStore(f"{directory}/documents")
            )
            rules = RuleService(database)
            account = rules.create_target("account", "Energia", "Energia", "Contas")
            other_account = rules.create_target("account", "Água", "Água", "Contas")

            def classified(name: str, document_type: str, account_id: str, period: str):
                document = service.receive(
                    io.BytesIO(b"%PDF-1.4\nsynthetic-" + name.encode()), name
                )
                return service.revise_classification(
                    document["id"], expected_revision=1, document_type=document_type,
                    category="Contas", target_name=name, target_id=account_id,
                    period=period, amount="100.00",
                )

            bill = classified("energia.pdf", "bill", account["id"], "2026-09")
            wrong_account_receipt = classified(
                "agua-pago.pdf", "payment_receipt", other_account["id"], "2026-09"
            )
            wrong_period_receipt = classified(
                "outro-mes-pago.pdf", "payment_receipt", account["id"], "2026-08"
            )
            with self.assertRaises(ValueError):
                service.create_bill_payment_group(
                    bill["id"], wrong_account_receipt["id"],
                    expected_primary_revision=2, expected_related_revision=2,
                )
            with self.assertRaises(ValueError):
                service.create_bill_payment_group(
                    bill["id"], wrong_period_receipt["id"],
                    expected_primary_revision=2, expected_related_revision=2,
                )
            self.assertEqual(service.get_document(bill["id"])["bill_payment_groups"], [])

    @unittest.skipUnless(
        macos_vision.is_available(), "OCR Vision está disponível apenas no macOS"
    )
    def test_macos_vision_reads_synthetic_image_and_scanned_pdf_without_changing_original(
        self,
    ):
        import Quartz
        from AppKit import (
            NSBitmapImageFileTypePNG,
            NSBitmapImageRep,
            NSColor,
            NSFont,
            NSImage,
            NSMakePoint,
            NSMakeRect,
            NSRectFill,
        )
        from Foundation import NSURL, NSString

        with TemporaryDirectory() as directory:
            image_path = Path(directory) / "synthetic.png"
            pdf_path = Path(directory) / "synthetic-scan.pdf"
            image = NSImage.alloc().initWithSize_((1400, 360))
            image.lockFocus()
            NSColor.whiteColor().setFill()
            NSRectFill(NSMakeRect(0, 0, 1400, 360))
            attributes = {
                "NSFont": NSFont.boldSystemFontOfSize_(72),
                "NSForegroundColor": NSColor.blackColor(),
            }
            for index, line in enumerate(
                ("FATURA DE ENERGIA", "TOTAL A PAGAR R$ 184,90")
            ):
                NSString.stringWithString_(line).drawAtPoint_withAttributes_(
                    NSMakePoint(50, 245 - index * 125), attributes
                )
            image.unlockFocus()
            representation = NSBitmapImageRep.imageRepWithData_(
                image.TIFFRepresentation()
            )
            png = representation.representationUsingType_properties_(
                NSBitmapImageFileTypePNG,
                {},
            )
            self.assertTrue(png.writeToFile_atomically_(str(image_path), True))

            bounds = Quartz.CGRectMake(0, 0, 1400, 360)
            context = Quartz.CGPDFContextCreateWithURL(
                NSURL.fileURLWithPath_(str(pdf_path)),
                bounds,
                None,
            )
            Quartz.CGPDFContextBeginPage(context, None)
            Quartz.CGContextDrawImage(context, bounds, representation.CGImage())
            Quartz.CGPDFContextEndPage(context)
            Quartz.CGPDFContextClose(context)

            original_digest = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
            image_result = extract_local_document(image_path, "image/png")
            pdf_result = extract_local_document(pdf_path, "application/pdf")
            self.assertEqual(image_result.status, "succeeded")
            self.assertEqual(pdf_result.status, "succeeded")
            for result in (image_result, pdf_result):
                amount = next(
                    field for field in result.fields if field["field_key"] == "amount"
                )
                self.assertEqual(amount["normalized_value"], "184.90")
                self.assertEqual(amount["method"], "macos_vision")
                self.assertIn("OCR local macOS", amount["evidence"])
            self.assertEqual(
                hashlib.sha256(pdf_path.read_bytes()).hexdigest(), original_digest
            )


if __name__ == "__main__":
    unittest.main()
