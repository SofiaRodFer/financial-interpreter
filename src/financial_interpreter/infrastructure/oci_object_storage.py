"""Private OCI Object Storage staging for incoming document originals."""

from __future__ import annotations

import base64
import hashlib
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, BinaryIO, Protocol
from uuid import UUID, uuid4

from .file_store import (
    DEFAULT_MAX_BYTES,
    BlobIntegrityError,
    BlobStoreError,
    DocumentBlobStore,
    detect_supported_mime,
)

_NAMESPACE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_BUCKET = re.compile(r"^[A-Za-z0-9._-]{1,255}$")
_PREFIX_SEGMENT = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_MAX_OBJECT_KEY_BYTES = 1024


class ObjectStorageClient(Protocol):
    def get_bucket(
        self, namespace_name: str, bucket_name: str, **kwargs: object
    ) -> Any: ...

    def put_object(
        self,
        namespace_name: str,
        bucket_name: str,
        object_name: str,
        put_object_body: BinaryIO,
        **kwargs: object,
    ) -> Any: ...

    def get_object(
        self, namespace_name: str, bucket_name: str, object_name: str, **kwargs: object
    ) -> Any: ...

    def delete_object(
        self, namespace_name: str, bucket_name: str, object_name: str, **kwargs: object
    ) -> Any: ...


@dataclass(frozen=True)
class OciStagedBlob:
    sha256: str
    size_bytes: int
    detected_mime: str
    storage_key: str
    created: bool


class OciObjectStorageStagingStore:
    """Store immutable staging objects under one private bucket/prefix.

    This is a temporary retry buffer, not the document archive. Call
    ``delete_verified`` only after Drive has confirmed the permanent copy.
    Instance Principal authentication is initialized lazily on the OCI host.
    """

    def __init__(
        self,
        namespace_name: str,
        bucket_name: str,
        *,
        prefix: str = "document-staging",
        max_bytes: int = DEFAULT_MAX_BYTES,
        client: ObjectStorageClient | None = None,
        client_factory: Callable[[], ObjectStorageClient] | None = None,
    ) -> None:
        if not isinstance(namespace_name, str) or not _NAMESPACE.fullmatch(
            namespace_name
        ):
            raise ValueError("namespace OCI inválido")
        if not isinstance(bucket_name, str) or not _BUCKET.fullmatch(bucket_name):
            raise ValueError("bucket OCI inválido")
        if max_bytes <= 0:
            raise ValueError("max_bytes deve ser positivo")
        self.namespace_name = namespace_name
        self.bucket_name = bucket_name
        self.prefix = _normalize_prefix(prefix)
        self.max_bytes = max_bytes
        self._client = client
        self._client_factory = (
            client_factory or _instance_principal_object_storage_client
        )

    def put(self, source: BinaryIO) -> OciStagedBlob:
        return self.put_for_intake(source, intake_id=str(uuid4()))

    def put_for_intake(
        self, source: BinaryIO, *, intake_id: str | UUID
    ) -> OciStagedBlob:
        safe_intake_id = _normalize_intake_id(intake_id)
        with TemporaryDirectory(prefix="financial-interpreter-oci-stage-") as staging:
            staged = DocumentBlobStore(
                Path(staging) / "validated", max_bytes=self.max_bytes
            ).put(source)
            self._assert_bucket_private()
            object_name = self._object_name(safe_intake_id)
            content_sha256 = base64.b64encode(bytes.fromhex(staged.sha256)).decode(
                "ascii"
            )
            try:
                with staged.path.open("rb") as content:
                    self._get_client().put_object(
                        self.namespace_name,
                        self.bucket_name,
                        object_name,
                        content,
                        content_length=staged.size_bytes,
                        content_type=staged.detected_mime,
                        if_none_match="*",
                        opc_checksum_algorithm="SHA256",
                        opc_content_sha256=content_sha256,
                    )
            except Exception:  # noqa: BLE001 - provider errors can expose request details.
                existing = self._read_after_uncertain_write(object_name)
                if existing is None:
                    raise BlobStoreError(
                        "Não foi possível confirmar a gravação no staging OCI"
                    ) from None
                self._verify_content(
                    existing,
                    staged.sha256,
                    staged.size_bytes,
                    staged.detected_mime,
                )
                return OciStagedBlob(
                    staged.sha256,
                    staged.size_bytes,
                    staged.detected_mime,
                    _storage_key(object_name),
                    False,
                )

            content, _headers = self._read_object(object_name)
            self._verify_content(
                content,
                staged.sha256,
                staged.size_bytes,
                staged.detected_mime,
            )
            return OciStagedBlob(
                staged.sha256,
                staged.size_bytes,
                staged.detected_mime,
                _storage_key(object_name),
                True,
            )

    def recover_for_intake(self, *, intake_id: str | UUID) -> OciStagedBlob | None:
        """Recover an upload written before its PostgreSQL transaction committed."""
        safe_intake_id = _normalize_intake_id(intake_id)
        self._assert_bucket_private()
        object_name = self._object_name(safe_intake_id)
        try:
            content, _headers = self._read_object(object_name)
        except _ObjectNotFound:
            return None
        digest = hashlib.sha256(content).hexdigest()
        detected_mime = self._verify_content(content, digest, len(content))
        return OciStagedBlob(
            digest,
            len(content),
            detected_mime,
            _storage_key(object_name),
            False,
        )

    def open_verified(
        self, storage_key: str, expected_sha256: str, expected_size: int
    ) -> BinaryIO:
        object_name = self._object_name_from_key(storage_key)
        self._validate_expectations(expected_sha256, expected_size)
        self._assert_bucket_private()
        content, _headers = self._read_object(object_name)
        detected_mime = self._verify_content(content, expected_sha256, expected_size)
        if not detected_mime:
            raise BlobIntegrityError("O staging OCI retornou um formato inválido")
        return BytesIO(content)

    def delete_verified(
        self, storage_key: str, expected_sha256: str, expected_size: int
    ) -> bool:
        """Delete a staging object only after verifying its content and ETag."""
        object_name = self._object_name_from_key(storage_key)
        self._validate_expectations(expected_sha256, expected_size)
        self._assert_bucket_private()
        try:
            content, headers = self._read_object(object_name)
        except _ObjectNotFound:
            return False
        self._verify_content(content, expected_sha256, expected_size)
        etag = _header(headers, "etag")
        if not etag:
            raise BlobIntegrityError(
                "O staging OCI não retornou ETag; a exclusão foi bloqueada"
            )
        try:
            self._get_client().delete_object(
                self.namespace_name,
                self.bucket_name,
                object_name,
                if_match=etag,
            )
        except Exception:  # noqa: BLE001 - do not expose cloud identifiers or responses.
            raise BlobStoreError(
                "Não foi possível remover o objeto do staging OCI"
            ) from None
        return True

    def _object_name(self, intake_id: str) -> str:
        name = f"{self.prefix}/{intake_id}.bin"
        if len(name.encode("utf-8")) > _MAX_OBJECT_KEY_BYTES:
            raise ValueError("object name OCI excede o limite")
        return name

    def _object_name_from_key(self, storage_key: str) -> str:
        if not isinstance(storage_key, str) or not storage_key.startswith("oci-stage:"):
            raise BlobIntegrityError("A referência do staging OCI é inválida")
        object_name = storage_key.removeprefix("oci-stage:")
        prefix = f"{self.prefix}/"
        if not object_name.startswith(prefix):
            raise BlobIntegrityError("A referência do staging OCI é inválida")
        file_name = object_name.removeprefix(prefix)
        intake_id = file_name.removesuffix(".bin")
        try:
            canonical_id = _normalize_intake_id(intake_id)
        except ValueError:
            raise BlobIntegrityError("A referência do staging OCI é inválida") from None
        if file_name != f"{canonical_id}.bin":
            raise BlobIntegrityError("A referência do staging OCI é inválida")
        return object_name

    def _assert_bucket_private(self) -> None:
        try:
            response = self._get_client().get_bucket(
                self.namespace_name, self.bucket_name
            )
            bucket = getattr(response, "data", None)
            access = getattr(bucket, "public_access_type", None)
        except Exception:  # noqa: BLE001 - provider details can include account metadata.
            raise BlobStoreError(
                "Não foi possível verificar a privacidade do bucket OCI"
            ) from None
        if access != "NoPublicAccess":
            raise BlobStoreError(
                "O staging OCI exige um bucket com acesso público desativado"
            )

    def _read_after_uncertain_write(self, object_name: str) -> bytes | None:
        try:
            content, _headers = self._read_object(object_name)
            return content
        except _ObjectNotFound:
            return None
        except BlobStoreError:
            return None

    def _read_object(self, object_name: str) -> tuple[bytes, Mapping[str, object]]:
        try:
            response = self._get_client().get_object(
                self.namespace_name, self.bucket_name, object_name
            )
            body = getattr(response, "data", None)
            if isinstance(body, bytes):
                content = body
            elif hasattr(body, "read"):
                try:
                    content = body.read(self.max_bytes + 1)
                finally:
                    close = getattr(body, "close", None)
                    if callable(close):
                        close()
            else:
                raise BlobIntegrityError("O staging OCI retornou bytes inválidos")
            if not isinstance(content, bytes) or len(content) > self.max_bytes:
                raise BlobIntegrityError("O staging OCI retornou tamanho inválido")
            headers = getattr(response, "headers", {})
            return content, headers if isinstance(headers, Mapping) else {}
        except BlobIntegrityError:
            raise
        except Exception as error:  # noqa: BLE001 - SDK errors may contain credentials.
            if _status(error) == 404:
                raise _ObjectNotFound from None
            raise BlobStoreError(
                "Não foi possível ler o objeto do staging OCI"
            ) from None

    def _get_client(self) -> ObjectStorageClient:
        if self._client is None:
            try:
                self._client = self._client_factory()
            except Exception:  # noqa: BLE001 - do not expose signer/tenancy details.
                raise BlobStoreError(
                    "Não foi possível inicializar o acesso ao staging OCI"
                ) from None
        return self._client

    def _validate_expectations(self, sha256: str, size_bytes: int) -> None:
        if not isinstance(sha256, str) or not _DIGEST.fullmatch(sha256):
            raise BlobIntegrityError("A referência do staging OCI é inválida")
        if not isinstance(size_bytes, int) or not 0 < size_bytes <= self.max_bytes:
            raise BlobIntegrityError("A referência do staging OCI é inválida")

    @staticmethod
    def _verify_content(
        content: bytes,
        expected_sha256: str,
        expected_size: int,
        expected_mime: str | None = None,
    ) -> str:
        if (
            len(content) != expected_size
            or hashlib.sha256(content).hexdigest() != expected_sha256
        ):
            raise BlobIntegrityError(
                "O conteúdo do staging OCI falhou na verificação de integridade"
            )
        try:
            detected_mime = detect_supported_mime(content[:16_384])
        except BlobStoreError as error:
            raise BlobIntegrityError(
                "O staging OCI retornou um formato de arquivo inválido"
            ) from error
        if expected_mime is not None and detected_mime != expected_mime:
            raise BlobIntegrityError(
                "O formato do staging OCI diverge dos metadados registrados"
            )
        return detected_mime


class _ObjectNotFound(Exception):
    pass


def _normalize_prefix(value: str) -> str:
    if not isinstance(value, str) or not value or value.startswith("/"):
        raise ValueError("prefix OCI inválido")
    parts = value.split("/")
    if any(
        part in {"", ".", ".."} or not _PREFIX_SEGMENT.fullmatch(part) for part in parts
    ):
        raise ValueError("prefix OCI inválido")
    return value


def _normalize_intake_id(value: str | UUID) -> str:
    try:
        return str(UUID(str(value)))
    except (AttributeError, TypeError, ValueError):
        raise ValueError("intake_id precisa ser um UUID válido") from None


def _storage_key(object_name: str) -> str:
    return f"oci-stage:{object_name}"


def _status(error: Exception) -> int | None:
    try:
        status = int(error.status)
    except (AttributeError, TypeError, ValueError):
        return None
    return status


def _header(headers: Mapping[str, object], name: str) -> str | None:
    for key, value in headers.items():
        if (
            isinstance(key, str)
            and key.casefold() == name.casefold()
            and isinstance(value, str)
        ):
            return value
    return None


def _instance_principal_object_storage_client() -> ObjectStorageClient:
    try:
        import oci
    except ImportError as error:  # pragma: no cover - exercised on OCI runtime.
        raise BlobStoreError(
            "Instale a dependência opcional financial-interpreter[oci]"
        ) from error
    try:
        signer = oci.auth.signers.InstancePrincipalsSecurityTokenSigner()
        return oci.object_storage.ObjectStorageClient({}, signer=signer)
    except Exception:  # noqa: BLE001 - keep signer details out of application errors.
        raise BlobStoreError(
            "Não foi possível inicializar a identidade de instância OCI"
        ) from None


__all__ = ["OciObjectStorageStagingStore", "OciStagedBlob"]
