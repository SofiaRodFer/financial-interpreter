from __future__ import annotations

import hashlib
import io

import pytest

from financial_interpreter.infrastructure.file_store import (
    BlobIntegrityError,
    BlobStoreError,
)
from financial_interpreter.infrastructure.oci_object_storage import (
    OciObjectStorageStagingStore,
)

_PDF = b"%PDF-1.4\nsynthetic bill\n%%EOF\n"
_OTHER_PDF = b"%PDF-1.4\na different synthetic bill\n%%EOF\n"


class _ServiceError(Exception):
    def __init__(self, status, message="synthetic provider failure"):
        self.status = status
        super().__init__(message)


class _Response:
    def __init__(self, data=b"", headers=None):
        self.data = data
        self.headers = headers or {}


class _Bucket:
    def __init__(self, public_access_type="NoPublicAccess"):
        self.public_access_type = public_access_type


class _ObjectStorageClient:
    def __init__(self):
        self.objects = {}
        self.bucket_access_type = "NoPublicAccess"
        self.omit_etag = False
        self.get_bucket_calls = []
        self.put_calls = []
        self.get_calls = []
        self.delete_calls = []
        self.raise_after_put = None
        self.raise_put_before_write = None
        self.raise_get = None

    def get_bucket(self, namespace_name, bucket_name):
        self.get_bucket_calls.append((namespace_name, bucket_name))
        return _Response(data=_Bucket(self.bucket_access_type))

    def put_object(
        self,
        namespace_name,
        bucket_name,
        object_name,
        body,
        *,
        content_length,
        content_type,
        if_none_match,
        opc_checksum_algorithm,
        opc_content_sha256,
    ):
        self.put_calls.append(
            {
                "namespace": namespace_name,
                "bucket": bucket_name,
                "object": object_name,
                "content_length": content_length,
                "content_type": content_type,
                "if_none_match": if_none_match,
                "checksum_algorithm": opc_checksum_algorithm,
                "checksum": opc_content_sha256,
            }
        )
        if self.raise_put_before_write:
            raise self.raise_put_before_write
        if object_name in self.objects:
            raise _ServiceError(412, "precondition failed")
        content = body.read()
        assert len(content) == content_length
        etag = f'"{hashlib.md5(content, usedforsecurity=False).hexdigest()}"'
        self.objects[object_name] = (content, content_type, etag)
        if self.raise_after_put:
            raise self.raise_after_put
        return _Response(headers={"etag": etag})

    def get_object(self, namespace_name, bucket_name, object_name):
        self.get_calls.append((namespace_name, bucket_name, object_name))
        if self.raise_get:
            raise self.raise_get
        if object_name not in self.objects:
            raise _ServiceError(404, "not found")
        content, _content_type, etag = self.objects[object_name]
        headers = {} if self.omit_etag else {"etag": etag}
        return _Response(data=io.BytesIO(content), headers=headers)

    def delete_object(self, namespace_name, bucket_name, object_name, *, if_match):
        self.delete_calls.append((namespace_name, bucket_name, object_name, if_match))
        current = self.objects.get(object_name)
        if current is None:
            raise _ServiceError(404, "not found")
        if current[2] != if_match:
            raise _ServiceError(412, "etag changed")
        del self.objects[object_name]
        return _Response()


def _store(client=None, **kwargs):
    return OciObjectStorageStagingStore(
        "syntheticnamespace",
        "financial-interpreter-staging",
        client=client or _ObjectStorageClient(),
        **kwargs,
    )


def test_stage_round_trip_is_content_verified_and_cleanup_is_guarded_by_etag():
    client = _ObjectStorageClient()
    store = _store(client)

    staged = store.put_for_intake(
        io.BytesIO(_PDF), intake_id="f89189c6-4c79-49a4-85f6-0501ef61537e"
    )

    assert staged.sha256 == hashlib.sha256(_PDF).hexdigest()
    assert staged.size_bytes == len(_PDF)
    assert staged.detected_mime == "application/pdf"
    assert staged.created is True
    assert client.put_calls[0]["if_none_match"] == "*"
    assert client.put_calls[0]["checksum_algorithm"] == "SHA256"
    assert client.put_calls[0]["object"] == (
        "document-staging/f89189c6-4c79-49a4-85f6-0501ef61537e.bin"
    )

    with store.open_verified(
        staged.storage_key, staged.sha256, staged.size_bytes
    ) as source:
        assert source.read() == _PDF
    assert store.delete_verified(staged.storage_key, staged.sha256, staged.size_bytes)
    assert not store.delete_verified(
        staged.storage_key, staged.sha256, staged.size_bytes
    )
    assert len(client.delete_calls) == 1
    assert client.delete_calls[0][3].startswith('"')
    assert client.delete_calls[0][3].endswith('"')


def test_intake_id_makes_retries_idempotent_without_sharing_other_intakes():
    client = _ObjectStorageClient()
    store = _store(client)
    intake_id = "f89189c6-4c79-49a4-85f6-0501ef61537e"

    first = store.put_for_intake(io.BytesIO(_PDF), intake_id=intake_id)
    repeated = store.put_for_intake(io.BytesIO(_PDF), intake_id=intake_id)
    separate = store.put_for_intake(
        io.BytesIO(_PDF), intake_id="9943c456-5aa8-44da-a299-c496e6690c01"
    )

    assert repeated.storage_key == first.storage_key
    assert repeated.created is False
    assert separate.storage_key != first.storage_key
    assert len(client.objects) == 2
    assert len(client.put_calls) == 3


def test_uncertain_upload_is_reconciled_after_the_provider_commits_then_times_out():
    client = _ObjectStorageClient()
    client.raise_after_put = _ServiceError(503, "private request metadata")
    store = _store(client)

    staged = store.put_for_intake(
        io.BytesIO(_PDF), intake_id="f89189c6-4c79-49a4-85f6-0501ef61537e"
    )

    assert staged.created is False
    assert len(client.objects) == 1
    assert len(client.get_calls) == 1


def test_recovery_finds_exact_intake_object_and_computes_verified_metadata():
    client = _ObjectStorageClient()
    store = _store(client)
    staged = store.put_for_intake(
        io.BytesIO(_PDF), intake_id="f89189c6-4c79-49a4-85f6-0501ef61537e"
    )

    recovered = store.recover_for_intake(
        intake_id="f89189c6-4c79-49a4-85f6-0501ef61537e"
    )
    missing = store.recover_for_intake(intake_id="9943c456-5aa8-44da-a299-c496e6690c01")

    assert recovered is not None
    assert recovered.sha256 == staged.sha256
    assert recovered.size_bytes == staged.size_bytes
    assert recovered.detected_mime == staged.detected_mime
    assert recovered.storage_key == staged.storage_key
    assert recovered.created is False
    assert missing is None


def test_reusing_an_intake_id_with_different_bytes_is_rejected_without_second_object():
    client = _ObjectStorageClient()
    store = _store(client)
    intake_id = "f89189c6-4c79-49a4-85f6-0501ef61537e"

    store.put_for_intake(io.BytesIO(_PDF), intake_id=intake_id)
    with pytest.raises(BlobIntegrityError, match="falhou na verificação"):
        store.put_for_intake(io.BytesIO(_OTHER_PDF), intake_id=intake_id)

    assert len(client.objects) == 1
    assert len(client.put_calls) == 2


def test_conflicting_or_corrupt_stage_object_is_never_overwritten_or_deleted():
    client = _ObjectStorageClient()
    store = _store(client)
    first = store.put_for_intake(
        io.BytesIO(_PDF), intake_id="f89189c6-4c79-49a4-85f6-0501ef61537e"
    )
    object_name = client.put_calls[0]["object"]
    client.objects[object_name] = (b"%PDF-tampered", "application/pdf", '"changed"')

    with pytest.raises(BlobIntegrityError, match="falhou na verificação"):
        store.put_for_intake(
            io.BytesIO(_PDF), intake_id="f89189c6-4c79-49a4-85f6-0501ef61537e"
        )
    with pytest.raises(BlobIntegrityError, match="falhou na verificação"):
        store.delete_verified(first.storage_key, first.sha256, first.size_bytes)

    assert len(client.objects) == 1
    assert client.delete_calls == []
    assert len(client.put_calls) == 2


def test_local_validation_and_invalid_keys_fail_before_cloud_access():
    client = _ObjectStorageClient()
    store = _store(client, max_bytes=10)

    with pytest.raises(BlobStoreError, match="ultrapassa"):
        store.put_for_intake(
            io.BytesIO(_PDF), intake_id="f89189c6-4c79-49a4-85f6-0501ef61537e"
        )
    with pytest.raises(BlobStoreError, match="Formato não suportado"):
        store.put_for_intake(
            io.BytesIO(b"not a file"), intake_id="f89189c6-4c79-49a4-85f6-0501ef61537e"
        )
    with pytest.raises(ValueError, match="UUID válido"):
        store.put_for_intake(io.BytesIO(_PDF), intake_id="../../outside")
    with pytest.raises(BlobIntegrityError, match="referência.*inválida"):
        store.open_verified("oci-stage:../../outside", "a" * 64, len(_PDF))
    with pytest.raises(BlobIntegrityError, match="referência.*inválida"):
        store.open_verified(
            "oci-stage:document-staging/not-a-uuid.bin", "a" * 64, len(_PDF)
        )

    assert client.put_calls == []
    assert client.get_calls == []
    assert client.get_bucket_calls == []


def test_nested_prefix_is_supported_but_public_bucket_is_rejected_before_upload():
    client = _ObjectStorageClient()
    store = _store(client, prefix="private/documents/staging")

    staged = store.put_for_intake(
        io.BytesIO(_PDF), intake_id="f89189c6-4c79-49a4-85f6-0501ef61537e"
    )
    assert staged.storage_key.startswith("oci-stage:private/documents/staging/")
    with store.open_verified(
        staged.storage_key, staged.sha256, staged.size_bytes
    ) as source:
        assert source.read() == _PDF

    client.bucket_access_type = "ObjectReadWithoutList"
    with pytest.raises(BlobStoreError, match="acesso público desativado"):
        store.put_for_intake(
            io.BytesIO(_PDF), intake_id="9943c456-5aa8-44da-a299-c496e6690c01"
        )
    assert len(client.put_calls) == 1


def test_delete_fails_closed_when_oci_does_not_return_an_etag():
    client = _ObjectStorageClient()
    store = _store(client)
    staged = store.put_for_intake(
        io.BytesIO(_PDF), intake_id="f89189c6-4c79-49a4-85f6-0501ef61537e"
    )
    client.omit_etag = True

    with pytest.raises(BlobIntegrityError, match="ETag.*exclusão foi bloqueada"):
        store.delete_verified(staged.storage_key, staged.sha256, staged.size_bytes)

    assert len(client.objects) == 1
    assert client.delete_calls == []


def test_provider_failures_are_sanitized():
    client = _ObjectStorageClient()
    client.raise_put_before_write = _ServiceError(403, "secret request payload")
    store = _store(client)

    with pytest.raises(BlobStoreError, match="Não foi possível confirmar") as error:
        store.put_for_intake(
            io.BytesIO(_PDF), intake_id="f89189c6-4c79-49a4-85f6-0501ef61537e"
        )

    assert "secret request payload" not in str(error.value)
