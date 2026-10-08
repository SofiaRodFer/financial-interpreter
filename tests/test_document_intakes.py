from __future__ import annotations

from uuid import uuid4

import pytest

from financial_interpreter.infrastructure.oci_object_storage import OciStagedBlob
from financial_interpreter.infrastructure.postgres.document_intakes import (
    _blob_metadata,
    _idempotency_key,
    _original_name,
    _source_kind,
)


def test_intake_source_and_idempotency_key_are_allowlisted():
    assert _source_kind("local_upload") == "local_upload"
    assert _source_kind("telegram") == "telegram"
    assert _source_kind("whatsapp") == "whatsapp"
    assert _idempotency_key("wamid.synthetic_123") == "wamid.synthetic_123"

    with pytest.raises(ValueError, match="source_kind"):
        _source_kind("email")
    with pytest.raises(ValueError, match="idempotency_key"):
        _idempotency_key("secret\nvalue")
    with pytest.raises(ValueError, match="idempotency_key"):
        _idempotency_key("x" * 241)


def test_original_name_rejects_paths_controls_and_empty_input():
    assert _original_name("  conta.pdf  ") == "conta.pdf"
    for value in ("", "../conta.pdf", "folder\\conta.pdf", "invoice\n.pdf"):
        with pytest.raises(ValueError, match="original_name"):
            _original_name(value)


def test_blob_metadata_must_match_the_receipt_id_and_supported_file_contract():
    intake_id = uuid4()
    blob = OciStagedBlob(
        sha256="a" * 64,
        size_bytes=123,
        detected_mime="application/pdf",
        storage_key=f"oci-stage:document-staging/{intake_id}.bin",
        created=True,
    )

    assert _blob_metadata(blob, intake_id) == (
        blob.storage_key,
        blob.sha256,
        blob.size_bytes,
        blob.detected_mime,
    )

    invalid_blobs = (
        OciStagedBlob(
            blob.sha256,
            blob.size_bytes,
            blob.detected_mime,
            f"oci-stage:document-staging/{uuid4()}.bin",
            True,
        ),
        OciStagedBlob(
            "not-a-digest",
            blob.size_bytes,
            blob.detected_mime,
            blob.storage_key,
            True,
        ),
        OciStagedBlob(
            blob.sha256,
            blob.size_bytes,
            "text/html",
            blob.storage_key,
            True,
        ),
        OciStagedBlob(
            blob.sha256,
            True,
            blob.detected_mime,
            blob.storage_key,
            True,
        ),
    )
    for invalid_blob in invalid_blobs:
        with pytest.raises(ValueError):
            _blob_metadata(invalid_blob, intake_id)

    with pytest.raises(ValueError, match="storage_key"):
        _blob_metadata(
            OciStagedBlob(
                blob.sha256,
                blob.size_bytes,
                blob.detected_mime,
                "oci-stage:../../outside/" + f"{intake_id}.bin",
                True,
            ),
            intake_id,
        )


def test_blob_metadata_rejects_size_outside_postgres_bigint():
    intake_id = uuid4()
    blob = OciStagedBlob(
        sha256="a" * 64,
        size_bytes=2**63,
        detected_mime="application/pdf",
        storage_key=f"oci-stage:document-staging/{intake_id}.bin",
        created=True,
    )

    with pytest.raises(OverflowError, match="PostgreSQL BIGINT"):
        _blob_metadata(blob, intake_id)
