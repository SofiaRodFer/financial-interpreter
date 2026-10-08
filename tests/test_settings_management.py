import pytest

from financial_interpreter.bootstrap.settings import Settings
from financial_interpreter.infrastructure.keychain import MemorySecretStore
from financial_interpreter.infrastructure.sqlite_finance import TransactionStore
from financial_interpreter.modules.settings_management import (
    SettingsManagementService,
    UnallowedSecret,
    UnallowedSetting,
)


def service_for(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    secrets = MemorySecretStore()
    base_settings = Settings(database_path=tmp_path / "finance.sqlite3")
    return SettingsManagementService(store, secrets, base_settings), store, secrets


def test_update_applies_allowlisted_values_and_keeps_secret_value_out_of_sqlite(tmp_path):
    service, store, secrets = service_for(tmp_path)

    effective = service.update(
        {
            "google_sheets_id": "  sheet-test  ",
            "pluggy_item_ids": "item-one, item-two",
        },
        {"pluggy_client_secret": "  synthetic-pluggy-secret  "},
    )

    stored = store.list_settings()
    secret_payload = next(
        item for item in service.payload()["items"] if item["key"] == "pluggy_client_secret"
    )
    assert effective.google_sheets_id == "sheet-test"
    assert effective.pluggy_item_ids == ("item-one", "item-two")
    assert stored["google_sheets_id"]["value"] == "sheet-test"
    assert stored["pluggy_client_secret"]["value"] is None
    assert stored["pluggy_client_secret"]["is_secret"] is True
    assert secrets.get("pluggy-client-secret") == "synthetic-pluggy-secret"
    assert secret_payload["masked_value"] == "••••••••"
    assert secret_payload["value"] is None
    assert "synthetic-pluggy-secret" not in repr(stored)
    assert "synthetic-pluggy-secret" not in repr(service.payload())


def test_invalid_keys_are_rejected_before_any_setting_or_secret_is_written(tmp_path):
    service, store, secrets = service_for(tmp_path)

    with pytest.raises(UnallowedSecret, match="unknown_secret"):
        service.update(
            {"google_sheets_id": "must-not-write"},
            {"unknown_secret": "synthetic-secret"},
        )

    with pytest.raises(UnallowedSetting, match="database_path"):
        service.update({"database_path": "forbidden.sqlite3"}, {})

    assert store.list_settings() == {}
    assert secrets.values == {}


def test_blank_secret_removes_keychain_value_and_secret_marker(tmp_path):
    service, store, secrets = service_for(tmp_path)
    service.update({}, {"pluggy_client_secret": "synthetic-secret"})

    service.update({}, {"pluggy_client_secret": "  "})

    settings = store.list_settings()
    payload = next(
        item for item in service.payload()["items"] if item["key"] == "pluggy_client_secret"
    )
    assert secrets.get("pluggy-client-secret") is None
    assert "pluggy_client_secret" not in settings
    assert payload["configured"] is False
    assert payload["override_configured"] is False
