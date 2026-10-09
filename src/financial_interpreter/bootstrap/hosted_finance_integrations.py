"""Optional server integrations, bound to the single authorized application owner."""

from __future__ import annotations

import json
from uuid import UUID

from ..connectors.pluggy_api import PluggyApiConfig, PluggyApiConnector
from ..infrastructure.oci_vault import VaultSecretReader


def build_hosted_pluggy(
    secrets: VaultSecretReader,
    secret_ocid: str | None,
    allowed_owner_id: str | None,
) -> PluggyApiConnector | None:
    if not secret_ocid:
        return None
    # A process-wide connector cannot be shared by arbitrary authenticated users.
    # The same owner restriction is enforced by SupabaseAccessTokenVerifier.
    try:
        owner = UUID(allowed_owner_id) if allowed_owner_id else None
        if owner is None:
            raise ValueError
        payload = secrets.get(secret_ocid)
        if len(payload) > 65_536:
            raise ValueError
        bundle = json.loads(payload)
        if UUID(bundle["owner_id"]) != owner:
            raise ValueError
        client_id = bundle["client_id"]
        client_secret = bundle["client_secret"]
        if any(not isinstance(value, str) or not value.strip() or len(value) > 4096
               for value in (client_id, client_secret)):
            raise ValueError
        items = bundle["item_ids"]
        if not isinstance(items, list) or not items or len(items) > 100:
            raise ValueError
        item_ids = tuple(dict.fromkeys(str(UUID(item)) for item in items))
        return PluggyApiConnector(PluggyApiConfig(
            api_url="https://api.pluggy.ai",
            client_id=client_id,
            client_secret=client_secret,
            item_ids=item_ids,
        ))
    except Exception:  # noqa: BLE001 - redact all credential/provider failures.
        # Provider responses and malformed credential values must never be logged.
        raise RuntimeError("Configuração Pluggy hosted inválida; confira referência Vault e proprietário") from None
