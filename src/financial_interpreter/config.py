from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, fields, replace
from pathlib import Path

from dotenv import load_dotenv

SECRET_SETTING_KEYS = {
    "meu_pluggy_email": "meu-pluggy-email",
    "meu_pluggy_password": "meu-pluggy-password",
    "pluggy_client_secret": "pluggy-client-secret",
}


@dataclass(frozen=True)
class Settings:
    database_path: Path = Path("data/financial_interpreter.sqlite3")
    documents_database_path: Path | None = None
    runtime_mode: str = "local"
    supabase_auth_url: str | None = None
    supabase_auth_issuer: str | None = None
    supabase_auth_publishable_key: str | None = None
    meu_pluggy_url: str = "https://meu.pluggy.ai/overview"
    meu_pluggy_login_method: str = "code"
    meu_pluggy_user_key: str = "meu-pluggy-email"
    meu_pluggy_email: str | None = None
    meu_pluggy_password_key: str = "meu-pluggy-password"
    meu_pluggy_password: str | None = None
    playwright_user_data_dir: Path = Path("data/playwright/meu-pluggy")
    playwright_headless: bool = True
    google_credentials_file: Path = Path("config/google-credentials.json")
    google_account_email: str | None = None
    google_drive_test_client_file: Path = Path("config/google-drive-test-client.json")
    google_sheets_id: str | None = None
    google_worksheet: str = "Transacoes"
    historical_worksheet: str = "Listas de itens"
    historical_year: int = 2026
    pluggy_api_url: str = "https://api.pluggy.ai"
    pluggy_client_id: str | None = None
    pluggy_client_secret: str | None = None
    pluggy_item_ids: tuple[str, ...] = ()
    documents_root: Path | None = None

    @classmethod
    def from_env(cls) -> Settings:
        env_file = os.getenv("FINANCIAL_INTERPRETER_ENV_FILE")
        if os.getenv("APP_RUNTIME_MODE", "local").strip().lower() != "hosted":
            load_dotenv(env_file or None)
        worksheet = os.getenv("GOOGLE_WORKSHEET", cls.google_worksheet)
        # ``database`` foi usado por versões anteriores; a aba oficial atual
        # é Transacoes e não devemos enviar lançamentos para a aba antiga.
        if worksheet.casefold() == "database":
            worksheet = cls.google_worksheet
        return cls(
            database_path=Path(os.getenv("FINANCIAL_DATABASE_PATH", str(cls.database_path))),
            runtime_mode=os.getenv("APP_RUNTIME_MODE", cls.runtime_mode).strip().lower(),
            supabase_auth_url=os.getenv("SUPABASE_AUTH_URL") or None,
            supabase_auth_issuer=os.getenv("SUPABASE_AUTH_ISSUER") or None,
            supabase_auth_publishable_key=os.getenv("SUPABASE_AUTH_PUBLISHABLE_KEY") or None,
            documents_database_path=(
                Path(os.environ["FINANCIAL_DOCUMENT_DATABASE_PATH"])
                if os.getenv("FINANCIAL_DOCUMENT_DATABASE_PATH")
                else None
            ),
            documents_root=(
                Path(os.environ["FINANCIAL_DOCUMENTS_PATH"])
                if os.getenv("FINANCIAL_DOCUMENTS_PATH")
                else None
            ),
            meu_pluggy_url=os.getenv("MEU_PLUGGY_URL", cls.meu_pluggy_url),
            meu_pluggy_login_method=os.getenv(
                "MEU_PLUGGY_LOGIN_METHOD", cls.meu_pluggy_login_method
            ).lower(),
            meu_pluggy_user_key=os.getenv("MEU_PLUGGY_USER_KEY", cls.meu_pluggy_user_key),
            meu_pluggy_email=os.getenv("MEU_PLUGGY_EMAIL") or None,
            meu_pluggy_password_key=os.getenv(
                "MEU_PLUGGY_PASSWORD_KEY", cls.meu_pluggy_password_key
            ),
            meu_pluggy_password=os.getenv("MEU_PLUGGY_PASSWORD") or None,
            playwright_user_data_dir=Path(
                os.getenv("PLAYWRIGHT_USER_DATA_DIR", str(cls.playwright_user_data_dir))
            ),
            playwright_headless=os.getenv("PLAYWRIGHT_HEADLESS", "true").lower() in {"1", "true", "yes"},
            google_credentials_file=Path(
                os.getenv("GOOGLE_CREDENTIALS_FILE", str(cls.google_credentials_file))
            ),
            google_account_email=os.getenv("GOOGLE_ACCOUNT_EMAIL") or None,
            google_drive_test_client_file=Path(
                os.getenv(
                    "GOOGLE_DRIVE_TEST_CLIENT_FILE",
                    str(cls.google_drive_test_client_file),
                )
            ),
            google_sheets_id=os.getenv("GOOGLE_SHEETS_ID") or None,
            google_worksheet=worksheet,
            historical_worksheet=os.getenv(
                "GOOGLE_HISTORICAL_WORKSHEET", cls.historical_worksheet
            ),
            historical_year=int(os.getenv("GOOGLE_HISTORICAL_YEAR", str(cls.historical_year))),
            pluggy_api_url=os.getenv("PLUGGY_API_URL", cls.pluggy_api_url),
            pluggy_client_id=os.getenv("PLUGGY_CLIENT_ID") or None,
            pluggy_client_secret=os.getenv("PLUGGY_CLIENT_SECRET") or None,
            pluggy_item_ids=tuple(
                item.strip()
                for item in os.getenv("PLUGGY_ITEM_IDS", "").split(",")
                if item.strip()
            ),
        )

    def with_overrides(self, overrides: Mapping[str, str | None]) -> Settings:
        """Aplica valores persistidos pela interface sobre o `.env`.

        O método recebe apenas configurações não secretas. Segredos ficam no
        Keychain e são resolvidos pelo componente que precisa usá-los.
        """
        valid_fields = {field.name for field in fields(self)}
        values: dict[str, object] = {}
        for name, value in overrides.items():
            if name not in valid_fields or value is None:
                continue
            current = getattr(self, name)
            if name in {"documents_root", "documents_database_path"}:
                values[name] = Path(value).expanduser() if value.strip() else None
            elif isinstance(current, bool):
                values[name] = value.lower() in {"1", "true", "yes", "on"}
            elif isinstance(current, Path):
                values[name] = Path(value)
            elif isinstance(current, int):
                values[name] = int(value)
            elif isinstance(current, tuple):
                values[name] = tuple(item.strip() for item in value.split(",") if item.strip())
            else:
                values[name] = value
        return replace(self, **values)
