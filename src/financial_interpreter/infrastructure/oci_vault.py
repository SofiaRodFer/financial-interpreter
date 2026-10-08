"""Read application secrets from OCI Vault using the runtime's instance identity."""

from __future__ import annotations

import base64
import binascii
import re
from collections.abc import Callable
from typing import Any, Protocol

_SECRET_OCID = re.compile(r"^ocid1\.vaultsecret\.[A-Za-z0-9._-]{10,512}$")


class VaultSecretReadError(RuntimeError):
    """A secret could not be retrieved without exposing provider details."""


class VaultSecretReader(Protocol):
    def get(self, secret_ocid: str) -> str: ...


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


__all__ = ["OciVaultSecretReader", "VaultSecretReadError", "VaultSecretReader"]
