"""Read application secrets from OCI Vault using the runtime's instance identity."""

from __future__ import annotations

import base64
import binascii
import re
from collections.abc import Callable
from typing import Any, Protocol
from uuid import uuid4

_SECRET_OCID = re.compile(r"^ocid1\.vaultsecret\.[A-Za-z0-9._-]{10,512}$")
_MAX_SECRET_BYTES = 25 * 1024


class VaultSecretReadError(RuntimeError):
    """A secret could not be retrieved without exposing provider details."""


class VaultSecretWriteError(RuntimeError):
    """A secret version could not be written without exposing its contents."""


class VaultSecretReader(Protocol):
    def get(self, secret_ocid: str) -> str: ...


class VaultSecretWriter(Protocol):
    def put(self, secret_ocid: str, value: str) -> None: ...


class OciVaultSecretReader:
    """Retrieve one base64 UTF-8 secret with an OCI instance principal.

    The SDK and signer are initialized lazily, so importing this adapter on a
    developer machine never attempts instance-metadata authentication.
    """

    def __init__(self, client_factory: Callable[[], Any] | None = None) -> None:
        self._client_factory = client_factory or _instance_principal_secrets_client
        self._client: Any | None = None

    def get(self, secret_ocid: str) -> str:
        if not isinstance(secret_ocid, str) or not _SECRET_OCID.fullmatch(secret_ocid):
            raise VaultSecretReadError("A referência do segredo OCI não é válida")
        try:
            if self._client is None:
                self._client = self._client_factory()
            response = self._client.get_secret_bundle(secret_id=secret_ocid)
            bundle = response.data
            content = bundle.secret_bundle_content
            if getattr(content, "content_type", None) != "BASE64":
                raise VaultSecretReadError(
                    "O segredo OCI não está em formato suportado"
                )
            encoded = getattr(content, "content", None)
            if not isinstance(encoded, str) or not encoded:
                raise VaultSecretReadError("O cofre OCI retornou um segredo vazio")
            decoded = base64.b64decode(encoded, validate=True).decode("utf-8")
            if not decoded:
                raise VaultSecretReadError("O cofre OCI retornou um segredo vazio")
            return decoded
        except VaultSecretReadError:
            raise
        except (binascii.Error, UnicodeDecodeError):
            raise VaultSecretReadError(
                "O segredo OCI não contém texto UTF-8 válido"
            ) from None
        except Exception:  # noqa: BLE001 - OCI SDK errors can include sensitive request details.
            # SDK exceptions can include request metadata or resource details.
            raise VaultSecretReadError(
                "Não foi possível ler a credencial no cofre OCI"
            ) from None


class OciVaultSecretWriter:
    """Create a current version for one existing OCI Vault secret.

    This write capability is intended for an OAuth callback or another
    explicitly authorized backend flow. Keep its OCI identity separate from
    read-only workers and limit its policy to the exact secret OCID.
    """

    def __init__(
        self,
        client_factory: Callable[[], Any] | None = None,
        models_factory: Callable[[], Any] | None = None,
    ) -> None:
        self._client_factory = client_factory or _instance_principal_vault_client
        self._models_factory = models_factory or _vault_models
        self._client: Any | None = None

    def put(self, secret_ocid: str, value: str) -> None:
        if not isinstance(secret_ocid, str) or not _SECRET_OCID.fullmatch(secret_ocid):
            raise VaultSecretWriteError("A referência do segredo OCI não é válida")
        if not isinstance(value, str) or not value:
            raise VaultSecretWriteError("O conteúdo do segredo não pode ser vazio")
        try:
            secret_bytes = value.encode("utf-8")
        except UnicodeEncodeError:
            raise VaultSecretWriteError(
                "O conteúdo do segredo não é UTF-8 válido"
            ) from None
        encoded_value = base64.b64encode(secret_bytes).decode("ascii")
        if len(encoded_value.encode("ascii")) > _MAX_SECRET_BYTES:
            raise VaultSecretWriteError(
                "O conteúdo excede o limite suportado pela Vault"
            )

        try:
            if self._client is None:
                self._client = self._client_factory()
            metadata = self._client.get_secret(secret_id=secret_ocid)
            secret = metadata.data
            if getattr(secret, "lifecycle_state", None) != "ACTIVE":
                raise VaultSecretWriteError("O segredo OCI não está ativo")
            etag = metadata.headers.get("etag")
            if not isinstance(etag, str) or not etag:
                raise VaultSecretWriteError(
                    "Não foi possível validar a versão atual do segredo OCI"
                )

            models = self._models_factory()
            content = models.Base64SecretContentDetails(
                content_type="BASE64",
                content=encoded_value,
                name=f"app-{uuid4().hex}",
                stage="CURRENT",
            )
            details = models.UpdateSecretDetails(secret_content=content)
            self._client.update_secret(
                secret_id=secret_ocid,
                update_secret_details=details,
                if_match=etag,
            )
        except VaultSecretWriteError:
            raise
        except Exception:  # noqa: BLE001 - OCI exceptions can expose request details.
            raise VaultSecretWriteError(
                "Não foi possível atualizar a credencial no cofre OCI"
            ) from None


def _instance_principal_secrets_client() -> Any:
    try:
        import oci
    except ImportError as error:  # pragma: no cover - exercised in OCI runtime
        raise VaultSecretReadError(
            "Instale a dependência opcional financial-interpreter[oci]"
        ) from error
    try:
        signer = oci.auth.signers.InstancePrincipalsSecurityTokenSigner()
        return oci.secrets.SecretsClient({}, signer=signer)
    except Exception:  # noqa: BLE001 - hide signer and tenancy details from callers.
        raise VaultSecretReadError(
            "Não foi possível inicializar a identidade de instância OCI"
        ) from None


def _instance_principal_vault_client() -> Any:
    try:
        import oci
    except ImportError as error:  # pragma: no cover - exercised in OCI runtime
        raise VaultSecretWriteError(
            "Instale a dependência opcional financial-interpreter[oci]"
        ) from error
    try:
        signer = oci.auth.signers.InstancePrincipalsSecurityTokenSigner()
        return oci.vault.VaultsClient({}, signer=signer)
    except Exception:  # noqa: BLE001 - hide signer and tenancy details from callers.
        raise VaultSecretWriteError(
            "Não foi possível inicializar a identidade de instância OCI"
        ) from None


def _vault_models() -> Any:
    try:
        import oci
    except ImportError as error:  # pragma: no cover - exercised in OCI runtime
        raise VaultSecretWriteError(
            "Instale a dependência opcional financial-interpreter[oci]"
        ) from error
    return oci.vault.models


__all__ = [
    "OciVaultSecretReader",
    "OciVaultSecretWriter",
    "VaultSecretReadError",
    "VaultSecretReader",
    "VaultSecretWriteError",
    "VaultSecretWriter",
]
