from __future__ import annotations

import argparse
import asyncio

from .config import Settings
from .connectors.meu_pluggy import MeuPluggyBrowserConnector, MeuPluggyConfig
from .secrets import MacOSKeychain
from .storage import TransactionStore


def main() -> None:
    parser = argparse.ArgumentParser(description="Interpretador financeiro local")
    parser.add_argument(
        "command",
        choices=["init", "setup-meu-pluggy"],
        help="Inicializa o banco ou configura a sessão do Meu Pluggy",
    )
    args = parser.parse_args()
    if args.command == "init":
        settings = Settings.from_env()
        TransactionStore(settings.database_path)
        print(f"Banco inicializado em {settings.database_path}")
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
        print("Uma janela do navegador será aberta. Conclua o login e, se solicitado, informe o código no terminal.")
        result = asyncio.run(connector.bootstrap())
        print(result.message or "Sessão do Meu Pluggy configurada.")
