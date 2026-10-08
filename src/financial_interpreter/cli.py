from __future__ import annotations

import argparse
import asyncio
import os
import signal
from pathlib import Path
from uuid import uuid4

from .config import Settings
from .connectors.meu_pluggy import MeuPluggyBrowserConnector, MeuPluggyConfig
from .csv_import import dumps_result as dumps_csv_result
from .csv_import import parse_csv
from .infrastructure import build_document_infrastructure
from .infrastructure.oci_vault import OciVaultSecretReader
from .infrastructure.postgres.drive_move_connections import (
    PostgresDriveMoveConnectionProvider,
)
from .infrastructure.postgres.drive_move_worker import (
    PostgresDriveMoveWorkerFactory,
)
from .infrastructure.postgres.session import PostgresDatabase
from .secrets import MacOSKeychain
from .sheet_history import dumps_result, parse_xlsx
from .storage import TransactionStore


def main() -> None:
    parser = argparse.ArgumentParser(description="Interpretador financeiro local")
    parser.add_argument(
        "command",
        choices=[
            "init",
            "init-documents",
            "migrate-documents",
            "setup-meu-pluggy",
            "run-drive-worker",
            "import-sheet-history",
            "import-csv",
        ],
        help="Inicializa bancos locais ou configura a sessão do Meu Pluggy",
    )
    parser.add_argument("--file", help="Arquivo XLSX para importar o histórico")
    parser.add_argument(
        "--sheet", default="Listas de itens", help="Nome da aba de origem"
    )
    parser.add_argument(
        "--year", type=int, default=2026, help="Ano dos meses da planilha"
    )
    parser.add_argument(
        "--output", help="Arquivo JSON de saída; por padrão imprime no terminal"
    )
    parser.add_argument(
        "--source-db", help="SQLite legado explícito para migrate-documents"
    )
    parser.add_argument(
        "--target-db", help="SQLite documental separado para migrate-documents"
    )
    parser.add_argument(
        "--source-documents-root", help="Biblioteca de blobs atual (opcional)"
    )
    parser.add_argument(
        "--target-documents-root", help="Biblioteca de blobs de destino (opcional)"
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Aplica migrate-documents; sem isso, apenas valida e mostra a prévia",
    )
    args = parser.parse_args()
    if args.command == "run-drive-worker":
        _run_drive_move_worker(parser)
        return
    if args.command == "import-csv":
        if not args.file:
            parser.error("import-csv exige --file")
        result = parse_csv(args.file)
        serialized = dumps_csv_result(result)
        if args.output:
            Path(args.output).write_text(serialized + "\n", encoding="utf-8")
            print(
                f"CSV salvo em {args.output}: {len(result.records)} registros, "
                f"{len(result.issues)} avisos"
            )
        else:
            print(serialized)
        return
    if args.command == "import-sheet-history":
        if not args.file:
            parser.error("import-sheet-history exige --file")
        result = parse_xlsx(args.file, sheet_name=args.sheet, year=args.year)
        serialized = dumps_result(result)
        if args.output:
            Path(args.output).write_text(serialized + "\n", encoding="utf-8")
            print(
                f"Histórico salvo em {args.output}: {len(result.entries)} entradas, "
                f"{len(result.issues)} avisos"
            )
        else:
            print(serialized)
    elif args.command == "migrate-documents":
        if not args.source_db or not args.target_db:
            parser.error("migrate-documents exige --source-db e --target-db explícitos")
        from .infrastructure.document_data_migration import migrate_document_data

        result = migrate_document_data(
            args.source_db,
            args.target_db,
            source_documents_root=args.source_documents_root,
            target_documents_root=args.target_documents_root,
            apply=args.apply,
        )
        action = "Cópia concluída" if result.applied else "Prévia validada"
        if result.already_copied:
            action = "Destino já contém a cópia reconciliada"
        print(f"{action}; {result.blob_count} arquivo(s) original(is) íntegro(s).")
        print(
            "Tabelas documentais: "
            + ", ".join(
                f"{name}={count}" for name, count in result.table_counts.items()
            )
        )
    elif args.command == "init":
        settings = Settings.from_env()
        TransactionStore(settings.database_path)
        print(f"Banco inicializado em {settings.database_path}")
    elif args.command == "init-documents":
        settings = Settings.from_env()
        documents = build_document_infrastructure(settings)
        applied = documents.initialize_schema()
        if applied:
            versions = ", ".join(str(version) for version in applied)
            print(f"Migrações documentais aplicadas: {versions}")
        else:
            print("O schema documental já está atualizado")
        print(f"Biblioteca local configurada em {documents.documents_root}")
    elif args.command == "setup-meu-pluggy":
        settings = Settings.from_env()
        email = settings.meu_pluggy_email
        if settings.meu_pluggy_login_method == "code" and not email:
            email = input("E-mail usado no Meu Pluggy: ").strip()
        if email:
            MacOSKeychain().set(settings.meu_pluggy_user_key, email)
        keychain = MacOSKeychain()
        connector = MeuPluggyBrowserConnector(
            keychain,
            MeuPluggyConfig(
                overview_url=settings.meu_pluggy_url,
                login_method=settings.meu_pluggy_login_method,
                user_data_dir=settings.playwright_user_data_dir,
                headless=False,
                user_key=settings.meu_pluggy_user_key,
                email=email,
                password_key=settings.meu_pluggy_password_key,
                password=settings.meu_pluggy_password,
            ),
        )
        print(
            "Uma janela do navegador será aberta. Conclua o login e, se solicitado, "
            "informe o código no terminal."
        )
        result = asyncio.run(connector.bootstrap())
        print(result.message or "Sessão do Meu Pluggy configurada.")


def _run_drive_move_worker(parser: argparse.ArgumentParser) -> None:
    """Start the explicit OCI worker without opening local application stores."""
    if os.getenv("APP_RUNTIME_MODE", "").strip().lower() != "hosted":
        parser.error("run-drive-worker exige APP_RUNTIME_MODE=hosted")
    secret_ocid = os.getenv("DOCUMENTS_DATABASE_SECRET_OCID", "").strip()
    owner_id = os.getenv("DOCUMENT_WORKER_OWNER_ID", "").strip()
    if not secret_ocid:
        parser.error("DOCUMENTS_DATABASE_SECRET_OCID precisa apontar para a Vault")
    if not owner_id:
        parser.error("DOCUMENT_WORKER_OWNER_ID precisa identificar o owner autenticado")

    secrets = OciVaultSecretReader()
    database = PostgresDatabase(secrets.get(secret_ocid))
    connections = PostgresDriveMoveConnectionProvider(database, secrets)
    worker_id = os.getenv("DOCUMENT_WORKER_ID", "").strip() or f"drive-{uuid4()}"
    worker = PostgresDriveMoveWorkerFactory(database, connections).create(
        owner_id, worker_id
    )

    def request_stop(_signum: int, _frame: object) -> None:
        worker.stop()

    previous_handlers = {
        signum: signal.signal(signum, request_stop)
        for signum in (signal.SIGTERM, signal.SIGINT)
    }
    try:
        worker.run_forever()
    finally:
        for signum, previous_handler in previous_handlers.items():
            signal.signal(signum, previous_handler)
