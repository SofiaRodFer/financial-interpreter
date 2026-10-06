from __future__ import annotations

import unittest

from financial_interpreter.connectors.extraction.labeled_text import (
    LabelProfileError,
    extract_labeled_fields,
    validate_label_profile,
)
from financial_interpreter.connectors.extraction.local_documents import ExtractionResult


class LabeledTextTests(unittest.TestCase):
    def test_ephemeral_source_text_is_not_in_persistable_extraction_json(self):
        extraction = ExtractionResult("succeeded", (), source_text="PRIVATE CUSTOMER VALUE")
        self.assertNotIn("PRIVATE CUSTOMER VALUE", extraction.as_json())

    def test_literal_labels_extract_bounded_values_with_accent_and_case_folding(self):
        profile = {
            "schema_version": 1,
            "fields": [
                {"field_key": "issuer.name", "label": "Concessionária", "capture": "same_line_after_label"},
                {"field_key": "issuer.tax_id", "label": "CNPJ", "capture": "same_line_after_label"},
                {"field_key": "installation_id", "label": "Unidade consumidora", "capture": "next_nonempty_line"},
            ],
        }
        extracted = extract_labeled_fields(
            "CONCESSIONARIA: Enel São Paulo CNPJ: 12.345.678/0001-90\n"
            "Unidade consumidora:\n\n00012345",
            profile,
        )
        self.assertEqual(
            {field["field_key"]: field["normalized_value"] for field in extracted["fields"]},
            {
                "issuer.name": "Enel São Paulo",
                "issuer.tax_id": "12345678000190",
                "installation_id": "00012345",
            },
        )
        self.assertTrue(all("Enel São Paulo" not in field["evidence"] for field in extracted["fields"]))

    def test_ambiguous_and_masked_identifiers_are_not_returned(self):
        profile = {
            "schema_version": 1,
            "fields": [
                {"field_key": "customer_id", "label": "Código do cliente", "capture": "same_line_after_label"},
                {"field_key": "issuer.tax_id", "label": "CNPJ", "capture": "same_line_after_label"},
            ],
        }
        extracted = extract_labeled_fields(
            "Código do cliente: A-123\nCódigo do cliente: B-456\nCNPJ: **.***.*** / ****-**",
            profile,
        )
        self.assertEqual(extracted["fields"], [])
        self.assertEqual([item["status"] for item in extracted["diagnostics"]], ["ambiguous", "not_found"])

    def test_too_many_matches_fail_closed_without_collecting_all_candidates(self):
        profile = {
            "schema_version": 1,
            "fields": [{"field_key": "customer_id", "label": "Ref", "capture": "same_line_after_label"}],
        }
        source = "\n".join(f"Ref: ID-{index}" for index in range(250))
        extracted = extract_labeled_fields(source, profile)
        self.assertEqual(extracted["fields"], [])
        self.assertEqual(extracted["diagnostics"], [{"field_key": "customer_id", "status": "too_many_matches"}])

    def test_label_boundaries_and_next_label_prevent_false_captures(self):
        profile = {
            "schema_version": 1,
            "fields": [
                {"field_key": "issuer.name", "label": "Enel", "capture": "same_line_after_label"},
                {"field_key": "customer_id", "label": "Cliente", "capture": "next_nonempty_line"},
                {"field_key": "installation_id", "label": "Instalação", "capture": "same_line_after_label"},
            ],
        }
        extracted = extract_labeled_fields(
            "Superenel: texto que não deve corresponder\nCliente:\nInstalação: UC-123",
            profile,
        )
        self.assertEqual(extracted["fields"], [
            {
                "field_key": "installation_id",
                "raw_value": "UC-123",
                "normalized_value": "UC123",
                "method": "labeled_text",
                "quality": "candidate",
                "evidence": "Rótulo “Instalação” · linha 3",
                "validation_flags": ["profile_label_match", "not_independently_verified"],
            }
        ])
        self.assertEqual([item["status"] for item in extracted["diagnostics"]], ["not_found", "not_found", "found"])

    def test_profile_schema_is_strict_and_has_small_bounds(self):
        valid = {
            "schema_version": 1,
            "fields": [{"field_key": "issuer.name", "label": "Emissor", "capture": "same_line_after_label"}],
        }
        self.assertEqual(validate_label_profile(valid), valid)
        invalid_profiles = [
            {**valid, "code": "arbitrary python"},
            {"schema_version": 2, "fields": valid["fields"]},
            {"schema_version": 1, "fields": [{"field_key": "unknown", "label": "Rótulo", "capture": "same_line_after_label"}]},
            {"schema_version": 1, "fields": [{"field_key": "issuer.name", "label": "X", "capture": "same_line_after_label"}]},
            {"schema_version": 1, "fields": [{"field_key": "issuer.name", "label": "Emissor", "capture": "regex"}]},
        ]
        for invalid in invalid_profiles:
            with self.subTest(profile=invalid), self.assertRaises(LabelProfileError):
                validate_label_profile(invalid)


if __name__ == "__main__":
    unittest.main()
