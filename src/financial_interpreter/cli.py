from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

from .config import Settings
from .connectors.meu_pluggy import MeuPluggyBrowserConnector, MeuPluggyConfig
from .csv_import import dumps_result as dumps_csv_result
from .csv_import import parse_csv
from .infrastructure import build_document_infrastructure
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
            "setup-meu-pluggy",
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
    args = parser.parse_args()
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
