from dataclasses import replace
from datetime import date

import pytest

from financial_interpreter.infrastructure.sqlite_finance import TransactionStore
from financial_interpreter.modules.finance.bradesco_import import (
    BradescoImportDocumentError,
    BradescoImportFile,
    BradescoImportService,
)
from financial_interpreter.modules.finance.normalization import normalize_transaction
from financial_interpreter.modules.finance.rule_application import (
    TransactionRuleApplicationService,
)


class SyntheticBradescoParser:
    def __init__(self):
        self.calls = []

    def parse(self, path, *, source_name=None, document_id=None, password=None):
        source_path = str(path)
        self.calls.append((source_path, source_name, document_id, password))
        with open(source_path, "rb") as pdf_file:
            assert pdf_file.read() == b"synthetic statement bytes"
        return [
            {
                "external_id": document_id,
                "account_id": "bradesco-card",
                "date": "2026-09-05",
                "description": "LOJA SAO PAULO",
                "amount": "-120.00",
                "direction": "debit",
                "purchase_date": "2026-06-05",
                "installment_number": 3,
                "total_installments": 5,
                "raw": {
                    "source_name": document_id,
                    "purchase_date": "2026-06-05",
                    "installment_month_offset": 3,
                },
            }
        ]


def service(store: TransactionStore, parser: SyntheticBradescoParser):
    return BradescoImportService(
        store,
        TransactionRuleApplicationService(store),
        parser,
    )


def test_upload_reconciles_old_row_and_preserves_manual_state_tags_and_backup(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    document_id = "bradesco-upload:stable-test-document"
    legacy = normalize_transaction(
        {
            "id": "old-bradesco-row",
            "external_id": document_id,
            "date": "2026-06-05",
            "description": "LOJA SAO PAULO",
            "amount": "-120.00",
            "direction": "debit",
            "account_id": "bradesco-card",
        },
        source="bradesco_pdf",
        account_id="bradesco-card",
    )
    legacy = replace(
        legacy,
        classification_origin="manual",
        category="Compras gerais",
        expense_category="Despesas adicionais",
        transaction_category="Outros",
        transaction_subcategory="Compras gerais",
        exported_at="2026-10-01T00:00:00Z",
        export_hash="saved-export",
    )
    store.upsert(legacy)
    store.set_tags(legacy.id, ["preservada"])
    parser = SyntheticBradescoParser()
    importer = service(store, parser)
    uploaded = BradescoImportFile(
        "fatura-2026.pdf",
        content=b"synthetic statement bytes",
        document_id=document_id,
    )

    first = importer.import_files([uploaded], password="apenas-durante-a-chamada")
    second = importer.import_files([uploaded], password="apenas-durante-a-chamada")

    assert first.count == second.count == 1
    assert first.files == ["fatura-2026.pdf"]
    assert first.persistence["corrected_dates"] == 1
    assert first.persistence["backup_path"]
    assert second.persistence["unchanged"] == 1
    assert second.persistence["backup_path"] is None
    assert len(store.list()) == 1
    current = store.get(legacy.id)
    assert current.occurred_on == date(2026, 9, 5)
    assert current.purchase_date == "2026-06-05"
    assert current.classification_origin == "manual"
    assert current.category == "Compras gerais"
    assert current.exported_at == legacy.exported_at
    assert current.export_hash == legacy.export_hash
    assert store.list_tags(legacy.id) == ["preservada"]
    assert current.raw["raw"]["uploaded_filename"] == "fatura-2026.pdf"
    assert len(parser.calls) == 2
    assert all(
        call[1:] == ("fatura-2026.pdf", document_id, "apenas-durante-a-chamada")
        for call in parser.calls
    )


def test_local_import_uses_existing_path_and_wraps_parser_errors(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    local_pdf = tmp_path / "fatura-local.pdf"
    local_pdf.write_bytes(b"synthetic statement bytes")
    parser = SyntheticBradescoParser()
    summary = service(store, parser).import_files(
        [BradescoImportFile(local_pdf.name, path=local_pdf)]
    )
    assert summary.files == ["fatura-local.pdf"]
    assert parser.calls[0] == (str(local_pdf), None, None, None)
    assert store.list()[0].source == "bradesco_pdf"

    class FailingParser:
        def parse(self, *_args, **_kwargs):
            raise RuntimeError("PDF inválido")

    failing = BradescoImportService(
        store,
        TransactionRuleApplicationService(store),
        FailingParser(),
    )
    with pytest.raises(BradescoImportDocumentError, match="PDF inválido") as caught:
        failing.import_files([BradescoImportFile("invalido.pdf", path=local_pdf)])
    assert caught.value.filename == "invalido.pdf"
