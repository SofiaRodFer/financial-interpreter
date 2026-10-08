#!/usr/bin/env python3
"""Transfer application secrets without placing values in arguments or output."""

import argparse
import getpass
import json
import sys
from pathlib import Path

from financial_interpreter.infrastructure.local_env import (
    local_secret_status,
    upsert_local_secret,
)
from financial_interpreter.infrastructure.oci_vault import OciVaultSecretReader


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("set", "status", "pull-oci"))
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    parser.add_argument("--key", required=True)
    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        "--stdin", action="store_true", help="Lê valor de um pipe; nunca de argumento"
    )
    source.add_argument(
        "--source-json", type=Path, help="Resposta oficial já salva em arquivo privado"
    )
    parser.add_argument("--field", help="Campo do JSON contendo o valor")
    parser.add_argument(
        "--ocid", help="Identificador do segredo existente no OCI Vault"
    )
    args = parser.parse_args()
    try:
        if args.command == "status":
            state = local_secret_status(args.env_file, [args.key])[args.key]
            print(f"{args.key}: " + ("configurada" if state else "ausente"))
            return
        if args.command == "pull-oci":
            if not args.ocid:
                parser.error("pull-oci exige --ocid")
            value = OciVaultSecretReader().get(args.ocid)
        elif args.source_json:
            if not args.field:
                parser.error("--source-json exige --field")
            value = json.loads(args.source_json.read_text())[args.field]
        elif args.stdin:
            value = sys.stdin.read().removesuffix("\n")
        else:
            value = getpass.getpass("Valor do segredo (oculto): ")
        upsert_local_secret(args.env_file, args.key, value)
    except Exception:  # noqa: BLE001 - never echo values or provider errors.
        parser.exit(
            1,
            "Não foi possível transferir o segredo. Confira destino ignorado, origem e autenticação; nenhum valor foi exibido.\n",
        )
    print(f"{args.key}: configurada; arquivo local protegido")


if __name__ == "__main__":
    main()
