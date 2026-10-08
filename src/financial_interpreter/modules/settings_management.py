from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

from financial_interpreter.bootstrap.settings import SECRET_SETTING_KEYS, Settings
from financial_interpreter.infrastructure.keychain import SecretStore

CONFIGURABLE_SETTINGS = (
    "google_sheets_id",
    "google_credentials_file",
    "google_drive_test_client_file",
    "google_worksheet",
    "historical_worksheet",
    "historical_year",
    "pluggy_api_url",
    "pluggy_client_id",
    "pluggy_item_ids",
    "meu_pluggy_url",
    "meu_pluggy_login_method",
    "playwright_user_data_dir",
    "playwright_headless",
)


class SettingsManagementRepository(Protocol):
    def list_settings(self) -> dict[str, dict[str, Any]]: ...

    def set_setting(
        self,
        key: str,
        value: str | None,
        *,
        is_secret: bool = False,
    ) -> None: ...


class UnallowedSetting(ValueError):
    pass


class UnallowedSecret(ValueError):
    pass


class SettingsManagementService:
    """Applies allowlisted app settings and keeps secret values out of SQLite."""

    def __init__(
        self,
        repository: SettingsManagementRepository,
        secrets: SecretStore,
        base_settings: Any,
    ) -> None:
        self.repository = repository
        self.secrets = secrets
        self.base_settings = base_settings
        self.effective_settings = self._with_stored_overrides()

    @property
    def supports_overrides(self) -> bool:
        return callable(getattr(self.base_settings, "with_overrides", None))

    def update(
        self,
        values: Mapping[str, str | None],
        secret_values: Mapping[str, str | None],
    ) -> Any:
        for key in values:
            if key not in CONFIGURABLE_SETTINGS:
                raise UnallowedSetting(key)
        for key in secret_values:
            if key not in SECRET_SETTING_KEYS:
                raise UnallowedSecret(key)

        for key, value in values.items():
            normalized = value.strip() if isinstance(value, str) and value.strip() else None
            self.repository.set_setting(key, normalized)
        for key, value in secret_values.items():
            secret_key = SECRET_SETTING_KEYS[key]
            if value and value.strip():
                self.secrets.set(secret_key, value.strip())
                self.repository.set_setting(key, None, is_secret=True)
            else:
                self.secrets.delete(secret_key)
                self.repository.set_setting(key, None)

        if self.supports_overrides:
            self.effective_settings = self._with_stored_overrides()
        return self.effective_settings

    def payload(self) -> dict[str, Any]:
        current_stored = self.repository.list_settings()
        default_settings = Settings()
        items: list[dict[str, Any]] = []
        for key in (*CONFIGURABLE_SETTINGS, *SECRET_SETTING_KEYS):
            secret_key = SECRET_SETTING_KEYS.get(key)
            override_configured = bool(secret_key and self.secrets.get(secret_key)) or (
                key in current_stored
            )
            if secret_key:
                env_value = getattr(self.base_settings, key, None)
                configured_value = self.secret_value(key)
                items.append(
                    {
                        "key": key,
                        "value": None,
                        "masked_value": "••••••••" if configured_value else None,
                        "secret": True,
                        "configured": bool(configured_value),
                        "source": "override"
                        if self.secrets.get(secret_key)
                        else ("env" if env_value else "default"),
                        "env_configured": bool(env_value),
                        "override_configured": override_configured,
                    }
                )
                continue
            configured_value = getattr(
                self.effective_settings,
                key,
                getattr(default_settings, key, None),
            )
            env_value = getattr(
                self.base_settings,
                key,
                getattr(default_settings, key, None),
            )
            items.append(
                {
                    "key": key,
                    "value": self._setting_value(configured_value),
                    "secret": False,
                    "configured": configured_value is not None and configured_value != "",
                    "source": "override"
                    if key in current_stored
                    else (
                        "env"
                        if configured_value != getattr(default_settings, key, None)
                        else "default"
                    ),
                    "env_configured": env_value is not None and env_value != "",
                    "override_configured": key in current_stored,
                }
            )
        return {"items": items}

    def secret_value(self, field_name: str) -> str | None:
        key = SECRET_SETTING_KEYS.get(field_name)
        stored = self.secrets.get(key) if key else None
        return stored or getattr(self.effective_settings, field_name, None)

    def _with_stored_overrides(self) -> Any:
        if not self.supports_overrides:
            return self.base_settings
        overrides = {
            key: item["value"]
            for key, item in self.repository.list_settings().items()
            if not item["is_secret"] and item["value"] is not None
        }
        return self.base_settings.with_overrides(overrides)

    @staticmethod
    def _setting_value(value: Any) -> str | None:
        if value is None:
            return None
        if isinstance(value, tuple):
            return ",".join(str(item) for item in value)
        return str(value)
