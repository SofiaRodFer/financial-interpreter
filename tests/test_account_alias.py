from pathlib import Path

from financial_interpreter.infrastructure.sqlite_finance import TransactionStore
from financial_interpreter.modules.finance.account_alias import AccountAliasService


class AccountAliasRepositoryFake:
    def __init__(self, account=None):
        self.account = account
        self.calls = []

    def set_account_alias(self, account_id, alias):
        self.calls.append(("set", account_id, alias))

    def get_account(self, account_id):
        self.calls.append(("get", account_id))
        return self.account


def test_alias_service_updates_then_returns_persisted_account():
    account = {"account_id": "checking", "alias": "Conta principal", "source": "pluggy_api"}
    repository = AccountAliasRepositoryFake(account)

    result = AccountAliasService(repository).update("checking", "Conta principal")

    assert result == account
    assert repository.calls == [
        ("set", "checking", "Conta principal"),
        ("get", "checking"),
    ]


def test_alias_service_preserves_fallback_projection_when_account_is_missing():
    repository = AccountAliasRepositoryFake()

    result = AccountAliasService(repository).update("new-account", "Minha conta")

    assert result == {"account_id": "new-account", "alias": "Minha conta"}


def test_store_reads_one_account_and_preserves_full_projection(tmp_path: Path):
    store = TransactionStore(tmp_path / "financial.sqlite3")
    store.save_account(
        {
            "account_id": "checking",
            "source": "pluggy_api",
            "api_name": "Conta corrente",
            "raw": {"synthetic": True},
        }
    )
    store.set_account_alias("checking", "  Conta principal  ")

    account = store.get_account("checking")

    assert account == {
        "account_id": "checking",
        "source": "pluggy_api",
        "item_id": None,
        "institution": None,
        "type": None,
        "subtype": None,
        "number": None,
        "api_name": "Conta corrente",
        "marketing_name": None,
        "currency": None,
        "alias": "Conta principal",
        "raw": {"synthetic": True},
    }
    assert store.list_accounts() == [account]
    assert store.get_account("missing") is None
