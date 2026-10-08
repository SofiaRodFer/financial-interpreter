from __future__ import annotations

import argparse
import asyncio
import os
import platform
import signal
from functools import partial
from pathlib import Path
from typing import Protocol
from uuid import UUID, uuid4

from dotenv import load_dotenv

from financial_interpreter.bootstrap.settings import Settings
from financial_interpreter.connectors.csv_import import dumps_result as dumps_csv_result
from financial_interpreter.connectors.csv_import import parse_csv
from financial_interpreter.connectors.extraction.ocr import OCRUnavailable
from financial_interpreter.connectors.extraction.tesseract_ocr import (
    TesseractOCR,
    extract_linux_document,
)
from financial_interpreter.connectors.meu_pluggy import (
    MeuPluggyBrowserConnector,
    MeuPluggyConfig,
)
from financial_interpreter.connectors.sheet_history import dumps_result, parse_xlsx
from financial_interpreter.infrastructure import build_document_infrastructure
from financial_interpreter.infrastructure.keychain import MacOSKeychain
from financial_interpreter.infrastructure.oci_object_storage import (
    OciObjectStorageStagingStore,
)
from financial_interpreter.infrastructure.oci_vault import (
    OciVaultSecretReader,
    VaultSecretReadError,
)
from financial_interpreter.infrastructure.postgres.document_intake_worker import (
    PostgresDocumentIntakeWorkerFactory,
)
from financial_interpreter.infrastructure.postgres.document_service_factory import (
    PostgresDocumentServiceFactory,
)
from financial_interpreter.infrastructure.postgres.drive_blob_store import (
    PostgresDriveBlobStoreFactory,
)
from financial_interpreter.infrastructure.postgres.drive_move_connections import (
    PostgresDriveMoveConnectionProvider,
)
from financial_interpreter.infrastructure.postgres.drive_move_worker import (
    PostgresDriveMoveWorkerFactory,
)
from financial_interpreter.infrastructure.postgres.migrations import (
    PostgresMigrationError,
    PostgresSchemaMigrator,
)
from financial_interpreter.infrastructure.postgres.session import PostgresDatabase
from financial_interpreter.infrastructure.sqlite_finance import TransactionStore


class _RunnableWorker(Protocol):
    def run_forever(self) -> None: ...

    def stop(self) -> None: ...


def main() -> None:
    parser = argparse.ArgumentParser(description="Interpretador financeiro local")
    parser.add_argument(
        "command",
        choices=[
            "init",
            "init-documents",
            "migrate-documents",
            "migrate-postgres",
            "setup-meu-pluggy",
            "run-drive-worker",
            "run-document-intake-worker",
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
        "--domain",
        choices=("documents", "finance"),
        help="Domínio PostgreSQL isolado para migrate-postgres",
    )
    parser.add_argument(
        "--env-file",
        help=(
            "Arquivo dotenv local para migrate-postgres, por exemplo .env.postgres-test"
        ),
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Aplica migrate-documents ou migrate-postgres; sem isso, apenas mostra a prévia",
    )
    args = parser.parse_args()
    if args.command == "run-drive-worker":
        _run_drive_move_worker(parser)
        return
    if args.command == "run-document-intake-worker":
        _run_document_intake_worker(parser)
        return
    if args.command == "migrate-postgres":
        _run_postgres_migrations(
            parser, args.domain, apply=args.apply, env_file=args.env_file
        )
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
        from financial_interpreter.infrastructure.document_data_migration import (
            migrate_document_data,
        )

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
    database = PostgresDatabase(
        secrets.get(secret_ocid),
        sslrootcert=os.getenv("POSTGRES_SSL_ROOT_CERT") or None,
    )
    connections = PostgresDriveMoveConnectionProvider(database, secrets)
    worker_id = os.getenv("DOCUMENT_WORKER_ID", "").strip() or f"drive-{uuid4()}"
    worker = PostgresDriveMoveWorkerFactory(database, connections).create(
        owner_id, worker_id
    )
    _serve_worker(worker)


def _run_document_intake_worker(parser: argparse.ArgumentParser) -> None:
    """Start the Linux OCR worker with only environment-selected resources."""
    if os.getenv("APP_RUNTIME_MODE", "").strip().lower() != "hosted":
        parser.error("run-document-intake-worker exige APP_RUNTIME_MODE=hosted")
    if platform.system() != "Linux":
        parser.error("run-document-intake-worker exige runtime Linux")

    required = {
        key: os.getenv(key, "").strip()
        for key in (
            "DOCUMENTS_DATABASE_SECRET_OCID",
            "DOCUMENT_WORKER_OWNER_ID",
            "DOCUMENT_STAGING_NAMESPACE",
            "DOCUMENT_STAGING_BUCKET",
        )
    }
    missing = [key for key, value in required.items() if not value]
    if missing:
        parser.error("Configuração hosted ausente: " + ", ".join(missing))
    try:
        owner_id = UUID(required["DOCUMENT_WORKER_OWNER_ID"])
    except (AttributeError, TypeError, ValueError):
        parser.error("DOCUMENT_WORKER_OWNER_ID precisa ser um UUID válido")

    extractor = TesseractOCR()
    try:
        extractor.assert_ready()
    except OCRUnavailable:
        parser.error("OCR hosted indisponível; instale Tesseract, modelo por e Poppler")

    staging = OciObjectStorageStagingStore(
        required["DOCUMENT_STAGING_NAMESPACE"],
        required["DOCUMENT_STAGING_BUCKET"],
        prefix=os.getenv("DOCUMENT_STAGING_PREFIX", "document-staging").strip()
        or "document-staging",
    )
    secrets = OciVaultSecretReader()
    database = PostgresDatabase(
        secrets.get(required["DOCUMENTS_DATABASE_SECRET_OCID"]),
        sslrootcert=os.getenv("POSTGRES_SSL_ROOT_CERT") or None,
    )
    blob_stores = PostgresDriveBlobStoreFactory(database, secrets)
    document_services = PostgresDocumentServiceFactory(
        database,
        blob_stores,
        extractor=partial(extract_linux_document, ocr_provider=extractor),
    )
    worker_id = os.getenv("DOCUMENT_WORKER_ID", "").strip() or f"intake-{uuid4()}"
    worker = PostgresDocumentIntakeWorkerFactory(
        database, staging, document_services
    ).create(owner_id, worker_id)
    _serve_worker(worker)


def _run_postgres_migrations(
    parser: argparse.ArgumentParser,
    domain: str | None,
    *,
    apply: bool,
    env_file: str | None = None,
) -> None:
    """Plan or apply one domain's versioned SQL with a migration-only identity."""
    if domain not in {"documents", "finance"}:
        parser.error("migrate-postgres exige --domain documents|finance")
    domain_prefix = (
        "FINANCIAL_DOCUMENT" if domain == "documents" else "FINANCIAL_FINANCE"
    )
    runtime_mode = os.getenv("APP_RUNTIME_MODE", "local").strip().lower()
    if runtime_mode in {"", "local"}:
        selected_env_file = (
            env_file or os.getenv("FINANCIAL_INTERPRETER_ENV_FILE") or None
        )
        load_dotenv(selected_env_file)
        runtime_mode = os.getenv("APP_RUNTIME_MODE", "local").strip().lower()
    if runtime_mode == "hosted":
        secret_ocid = os.getenv(f"{domain_prefix}_MIGRATION_SECRET_OCID", "").strip()
        if not secret_ocid:
            parser.error(
                f"{domain_prefix}_MIGRATION_SECRET_OCID precisa apontar para a Vault"
            )
        try:
            dsn = OciVaultSecretReader().get(secret_ocid)
        except VaultSecretReadError:
            parser.error("Não foi possível obter a credencial de migração na Vault")
    elif runtime_mode in {"", "local"}:
        dsn = os.getenv(f"{domain_prefix}_MIGRATION_DSN", "").strip()
        if not dsn:
            parser.error(
                f"{domain_prefix}_MIGRATION_DSN não foi encontrada. No Supabase, "
                "abra o projeto e use Connect > Session pooler > URI; substitua "
                "[YOUR-PASSWORD] pela senha do banco (codifique caracteres especiais) "
                "e garanta sslmode=verify-full na query. Salve a URI no arquivo local "
                "indicado por --env-file (por exemplo, "
                ".env.postgres-test). Não use a DSN de runtime fi_app para migrações."
            )
    else:
        parser.error(
            "APP_RUNTIME_MODE precisa ser local ou hosted para migrate-postgres"
        )
    try:
        result = PostgresSchemaMigrator().run(domain, dsn, apply=apply)
    except PostgresMigrationError as error:
        parser.error(str(error))
    if result.applied_versions:
        versions = ", ".join(f"{version:04d}" for version in result.applied_versions)
        print(f"Migrações {domain} aplicadas: {versions}")
    elif result.pending_names:
        print(
            f"Prévia {domain}: "
            + ", ".join(result.pending_names)
            + ". Use --apply para executar."
        )
    else:
        print(f"Schema PostgreSQL {domain} já está atualizado.")


def _serve_worker(worker: _RunnableWorker) -> None:
    """Run one explicitly composed worker and restore process signal handlers."""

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
