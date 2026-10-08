"""OCI identity selection: workload identity in cloud, explicit SDK profile locally."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any


class OciAuthenticationError(RuntimeError):
    pass


def create_oci_client(client_type: Callable[..., Any]) -> Any:
    mode = os.getenv("OCI_AUTH_MODE", "instance_principal").strip().lower()
    if mode not in {"instance_principal", "security_token", "api_key"}:
        raise OciAuthenticationError("OCI_AUTH_MODE inválido")
    if (
        os.getenv("APP_RUNTIME_MODE", "local").strip().lower() == "hosted"
        and mode != "instance_principal"
    ):
        raise OciAuthenticationError("Hosted requer identidade de instância OCI")
    try:
        import oci

        if mode == "instance_principal":
            signer = oci.auth.signers.InstancePrincipalsSecurityTokenSigner()
            return client_type({}, signer=signer)
        config = oci.config.from_file(
            file_location=os.getenv("OCI_CONFIG_FILE", "~/.oci/config"),
            profile_name=os.getenv("OCI_PROFILE", "DEFAULT"),
        )
        if mode == "api_key":
            return client_type(config)
        token = Path(config["security_token_file"]).expanduser().read_text().strip()
        key = oci.signer.load_private_key_from_file(
            config["key_file"], config.get("pass_phrase")
        )
        signer = oci.auth.signers.SecurityTokenSigner(token, key)
        return client_type(config, signer=signer)
    except Exception:  # noqa: BLE001 - SDK errors can contain credential material.
        raise OciAuthenticationError(
            "Não foi possível autenticar o perfil OCI configurado"
        ) from None
