from __future__ import annotations

import io
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch

from financial_interpreter.infrastructure.database import DocumentsDatabase
from financial_interpreter.infrastructure.file_store import DocumentBlobStore
from financial_interpreter.modules.documents.repository import DocumentRepository
from financial_interpreter.modules.documents.rule_engine import (
    RuleValidationError,
    evaluate_rule,
    validate_rule,
)
from financial_interpreter.modules.documents.rules_service import (
    RuleRevisionConflict,
    RuleService,
)
from financial_interpreter.modules.documents.service import DocumentService


def _invoice(access_key: str) -> bytes:
    return f'''<?xml version="1.0"?>
    <nfeProc xmlns="http://www.portalfiscal.inf.br/nfe"><NFe>
      <infNFe Id="NFe{access_key}"><ide><dhEmi>2026-10-06T10:00:00-03:00</dhEmi></ide>
      <emit><CNPJ>12345678000123</CNPJ><xNome>Fornecedor Sintético</xNome></emit>
      <total><ICMSTot><vNF>123.45</vNF></ICMSTot></total>
      </infNFe></NFe></nfeProc>'''.encode()


class RuleEngineTests(unittest.TestCase):
    def test_three_value_and_or_and_normalization_are_explained(self):
        rule = {
            "document_types": ["bill"],
            "any_of": [
                {"all_of": [
                    {"field": "issuer.name", "op": "eq", "value": "Enel São Paulo"},
                    {"field": "installation_id", "op": "eq", "value": "ab-123"},
                ]},
                {"all_of": [{"field": "issuer.name", "op": "contains", "value": "enel"}]},
            ],
        }
        missing_id = evaluate_rule(
            rule,
            {"issuer.name": {"value": "ENEL Sao Paulo", "evidence": "Beneficiário: ..."}},
            "bill",
        )
        self.assertEqual(missing_id.state, "true")
        self.assertEqual(missing_id.groups[0]["state"], "unknown")
        self.assertEqual(missing_id.groups[1]["state"], "true")
        self.assertFalse(
            any(
                item["strong_identity_field"]
                for group in missing_id.groups
                for item in group["conditions"]
            )
        )
        missing_type = evaluate_rule(rule, {}, "unknown")
        self.assertEqual(missing_type.state, "unknown")

    def test_rule_contract_rejects_code_and_unsafe_archiving(self):
        rule = self._valid_rule()
        rule["automatic_archive"] = True
        with self.assertRaisesRegex(RuleValidationError, "desativado"):
            validate_rule(rule)
        rule = self._valid_rule()
        rule["any_of"][0]["all_of"][0]["pattern"] = "(?s).*"
        with self.assertRaisesRegex(RuleValidationError, "campos extras"):
            validate_rule(rule)

    @staticmethod
    def _valid_rule():
        return {
            "schema_version": 1,
            "name": "Exemplo",
            "document_types": ["nfe"],
            "any_of": [{"all_of": [{"field": "fiscal.access_key", "op": "eq", "value": "35261012345678000123550010000001231000001234"}]}],
            "actions": {"subject_id": "d3506c8f-6d43-4d7c-92bf-73b319d920c4", "document_category": "Notas fiscais"},
            "period_strategy": {"kind": "explicit_field", "field": "organization_period"},
            "automatic_archive": False,
            "example_document_ids": ["b45fb637-44b5-4410-9c52-759e88a3c4a5"],
        }


class RuleServiceTests(unittest.TestCase):
    def test_label_profile_is_versioned_tested_and_used_by_rule_suggestions(self):
        with TemporaryDirectory() as directory:
            database = DocumentsDatabase(f"{directory}/financial.sqlite3")
            database.apply_migrations()
            documents = DocumentService(
                DocumentRepository(database), DocumentBlobStore(f"{directory}/documents")
            )
            rules = RuleService(database, documents)
            target = rules.create_target("subject", "Equipamentos", "Compras", "Notas fiscais")
            positive = documents.receive(
                io.BytesIO(_invoice("35261012345678000123550010000001231000001234")), "positiva.xml"
            )
            negative = documents.receive(
                io.BytesIO(_invoice("35261012345678000123550010000001231000009999")), "negativa.xml"
            )
            source_texts = {
                positive["id"]: {"text": "Código do cliente: CLIENTE-001", "extractor_id": "fake-local", "extractor_version": "1", "sha256": positive["sha256"]},
                negative["id"]: {"text": "Código do cliente: CLIENTE-002", "extractor_id": "fake-local", "extractor_version": "1", "sha256": negative["sha256"]},
            }
            with patch.object(documents, "extract_source_text", side_effect=lambda document_id: source_texts[document_id]):
                profile = rules.save_label_profile(
                    target["id"], expected_revision=0,
                    profile={"schema_version": 1, "fields": [{
                        "field_key": "customer_id", "label": "Código do cliente",
                        "capture": "same_line_after_label",
                    }]},
                )
                self.assertEqual(profile["revision"], 1)
                self.assertFalse(profile["enabled"])
                profile_test = rules.test_label_profile(
                    target["id"], expected_revision=profile["revision"],
                    draft_hash=profile["draft_hash"], document_id=positive["id"],
                )
                self.assertTrue(profile_test["passed"])
                self.assertEqual(profile_test["fields"][0]["normalized_value"], "CLIENTE001")
                with database.connect() as connection:
                    stored_result = connection.execute(
                        "SELECT result_json FROM document_label_profile_test_runs WHERE id=?",
                        (profile_test["id"],),
                    ).fetchone()[0]
                self.assertNotIn("CLIENTE001", stored_result)
                published_profile = rules.publish_label_profile(
                    target["id"], expected_revision=profile["revision"], test_run_id=profile_test["id"]
                )
                self.assertEqual(published_profile["current_version"], 1)
                self.assertTrue(published_profile["enabled"])
                self.assertEqual(
                    rules.label_fields_for_document(negative["id"], target["id"])["fields"][0]["normalized_value"],
                    "CLIENTE002",
                )

                rule = {
                    "schema_version": 1,
                    "name": "Cliente dos equipamentos",
                    "document_types": ["nfe"],
                    "any_of": [{"all_of": [{"field": "customer_id", "op": "eq", "value": "CLIENTE001"}]}],
                    "actions": {"subject_id": target["id"], "document_category": "Notas fiscais"},
                    "period_strategy": {"kind": "explicit_field", "field": "organization_period"},
                    "automatic_archive": False,
                    "example_document_ids": [positive["id"]],
                }
                saved = rules.save_draft(rule)
                tested = rules.test_rule(
                    saved["id"], expected_revision=saved["revision"], draft_hash=saved["draft_hash"],
                    positive_ids=[positive["id"]], negative_ids=[negative["id"]],
                )
                self.assertTrue(tested["can_publish"])
                published_rule = rules.publish_rule(
                    saved["id"], expected_revision=saved["revision"], test_run_id=tested["id"]
                )
                self.assertTrue(published_rule["enabled"])
                self.assertEqual(rules.suggest_document(positive["id"])["status"], "suggested")
                self.assertEqual(rules.suggest_document(negative["id"])["status"], "no_match")

                disabled_profile = rules.set_label_profile_enabled(
                    target["id"], expected_revision=published_profile["revision"], enabled=False
                )
                self.assertFalse(disabled_profile["enabled"])
                self.assertNotEqual(rules.suggest_document(positive["id"])["status"], "suggested")
                with self.assertRaises(RuleRevisionConflict):
                    rules.set_label_profile_enabled(
                        target["id"], expected_revision=published_profile["revision"], enabled=True
                    )

    def test_target_destination_is_versioned_and_rule_publish_requires_current_test(self):
        with TemporaryDirectory() as directory:
            database = DocumentsDatabase(f"{directory}/financial.sqlite3")
            database.apply_migrations()
            documents = DocumentService(
                DocumentRepository(database), DocumentBlobStore(f"{directory}/documents")
            )
            rules = RuleService(database)
            target = rules.create_target("subject", "Equipamentos", "Notas de Equipamentos", "Notas fiscais")
            first = documents.receive(
                io.BytesIO(_invoice("35261012345678000123550010000001231000001234")), "nota-positiva.xml"
            )
            second = documents.receive(
                io.BytesIO(_invoice("35261012345678000123550010000001231000009999")), "nota-negativa.xml"
            )
            rule = {
                "schema_version": 1,
                "name": "Notas de equipamentos",
                "document_types": ["nfe"],
                "any_of": [{"all_of": [{
                    "field": "fiscal.access_key",
                    "op": "eq",
                    "value": "35261012345678000123550010000001231000001234",
                }]}],
                "actions": {"subject_id": target["id"], "document_category": "Notas fiscais"},
                "period_strategy": {"kind": "explicit_field", "field": "organization_period"},
                "automatic_archive": False,
                "example_document_ids": [first["id"]],
            }
            saved = rules.save_draft(rule)
            test = rules.test_rule(
                saved["id"], expected_revision=saved["revision"], draft_hash=saved["draft_hash"],
                positive_ids=[first["id"]], negative_ids=[second["id"]],
            )
            self.assertTrue(test["can_publish"])
            self.assertEqual(test["positive"][0]["decision"], "match")
            self.assertEqual(test["positive"][0]["destination_preview"], [
                "Documentos", "Notas fiscais", "Notas de Equipamentos", "2026", "10"
            ])
            self.assertFalse(test["positive"][0]["automatic_archive"])
            published = rules.publish_rule(
                saved["id"], expected_revision=saved["revision"], test_run_id=test["id"]
            )
            self.assertEqual(published["current_version"], 1)
            self.assertTrue(published["enabled"])
            self.assertFalse(published["automatic_archive"])
            suggestion = rules.suggest_document(first["id"])
            self.assertEqual(suggestion["status"], "suggested")
            self.assertEqual(suggestion["selected"]["target_id"], target["id"])
            self.assertEqual(suggestion["selected"]["destination_preview"], [
                "Documentos", "Notas fiscais", "Notas de Equipamentos", "2026", "10"
            ])
            self.assertTrue(suggestion["requires_human_confirmation"])
            self.assertFalse(suggestion["automatic_archive"])
            self.assertEqual(rules.suggest_document(second["id"])["status"], "no_match")

            disabled = rules.set_rule_enabled(
                published["id"], expected_revision=published["revision"], enabled=False
            )
            self.assertFalse(disabled["enabled"])
            self.assertEqual(disabled["current_version"], 1)
            self.assertEqual(rules.suggest_document(first["id"])["status"], "no_match")
            reenabled = rules.set_rule_enabled(
                disabled["id"], expected_revision=disabled["revision"], enabled=True
            )
            self.assertTrue(reenabled["enabled"])
            second_test = rules.test_rule(
                reenabled["id"], expected_revision=reenabled["revision"],
                draft_hash=reenabled["draft_hash"],
                positive_ids=[first["id"]], negative_ids=[second["id"]],
            )
            second_publish = rules.publish_rule(
                reenabled["id"], expected_revision=reenabled["revision"],
                test_run_id=second_test["id"],
            )
            self.assertEqual(second_publish["current_version"], 2)
            reviewed = documents.revise_classification(
                first["id"],
                expected_revision=first["revision"],
                document_type="nfe",
                category="Notas fiscais",
                target_name=target["name"],
                target_id=target["id"],
                period="2026-10",
                amount="123.45",
                rule_suggestion=rules.suggest_document(first["id"]),
            )
            self.assertTrue(reviewed["decision"]["result"]["suggestion_applied"])
            self.assertEqual(reviewed["decision"]["approval_kind"], "human")
            self.assertEqual(
                reviewed["decision"]["result"]["rule_suggestion"]["selected"]["target_id"],
                target["id"],
            )


            changed = rules.update_target(
                target["id"], kind="subject", expected_revision=target["revision"],
                name="Equipamentos", folder_label="Compras e garantias",
                category="Notas fiscais", active=True,
            )
            self.assertEqual(changed["destination_version"], 2)
            self.assertEqual(changed["destination_sample"][2], "Compras e garantias")
            self.assertEqual(rules.suggest_document(first["id"])["selected"]["destination_preview"][2], "Compras e garantias")
            with self.assertRaisesRegex(ValueError, "compartilhamento"):
                rules.create_target("subject", "Garantias", "Compras e garantias", "Notas fiscais")
            shared = rules.create_target(
                "subject", "Garantias", "Compras e garantias", "Notas fiscais",
                allow_shared_destination=True,
            )
            self.assertEqual(shared["folder_label"], changed["folder_label"])
            with self.assertRaises(RuleRevisionConflict):
                rules.update_target(
                    target["id"], kind="subject", expected_revision=target["revision"],
                    name="Equipamentos", folder_label="Outra pasta",
                    category="Notas fiscais", active=True,
                )


if __name__ == "__main__":
    unittest.main()
