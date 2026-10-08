#!/usr/bin/env python3
"""Read-only verification of hosted migration history using a scoped PAT."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from dotenv import dotenv_values

from financial_interpreter.infrastructure.postgres.migrations import (
    load_migrations,
    pending_migrations,
)


class RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def check_history(domain: str, rows: list[dict]) -> tuple[int, ...]:
    applied = {row["version"]: (row["name"], row["sha256"]) for row in rows}
    if len(applied) != len(rows):
        raise ValueError("Histórico remoto duplicado")
    return tuple(
        m.version for m in pending_migrations(load_migrations(domain), applied)
    )


def inspect_project(
    domain: str, project: str, token: str, *, opener=None
) -> tuple[int, ...]:
    if not re.fullmatch(r"[a-z]{20}", project):
        raise ValueError("Referência de projeto inválida")
    if domain not in {"documents", "finance"}:
        raise ValueError("Domínio inválido")
    schema = "docstore" if domain == "documents" else "finance"
    request = Request(
        f"https://api.supabase.com/v1/projects/{project}/database/query",
        data=json.dumps(
            {
                "query": f"SELECT version,name,sha256 FROM {schema}.schema_migrations ORDER BY version",
                "read_only": True,
            }
        ).encode(),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with (opener or build_opener(RejectRedirects())).open(
        request, timeout=20
    ) as response:
        raw = response.read(1_048_577)
    if len(raw) > 1_048_576:
        raise ValueError("Resposta de histórico excedeu o limite")
    return check_history(domain, json.loads(raw))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    args = parser.parse_args()
    values = dotenv_values(args.env_file, interpolate=False)
    token = values.get("SUPABASE_ACCESS_TOKEN")
    if not token:
        parser.error("SUPABASE_ACCESS_TOKEN não configurado")
    failed = False
    for domain in ("documents", "finance"):
        project = values.get(f"SUPABASE_{domain.upper()}_PROJECT_REF", "")
        try:
            pending = inspect_project(domain, project, token)
            if pending:
                print(f"{domain}: versões pendentes {pending}")
                failed = True
            else:
                print(f"{domain}: histórico completo; nomes e checksums conferem")
        except HTTPError as error:
            print(f"{domain}: API HTTP {error.code}; nenhum detalhe sensível exibido")
            failed = True
        except Exception:  # noqa: BLE001 - never print provider/credential material.
            print(f"{domain}: configuração, conexão ou histórico inválido")
            failed = True
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()
