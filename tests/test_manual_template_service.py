from datetime import date

import pytest

from financial_interpreter.infrastructure.sqlite_finance import TransactionStore
from financial_interpreter.modules.finance.manual_template_management import (
    ManualTemplateManagementService,
    ManualTemplateValidationError,
)


def test_template_service_creates_lists_and_deletes_template(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    service = ManualTemplateManagementService(store)

    template = service.create(
        name="  Conta de internet ",
        occurred_on=date(2026, 10, 1),
        description="  Internet residencial ",
        direction=" DEBIT ",
        account_id="  ",
        category='["Despesas fixas", "Habitação", "Internet"]',
    )

    assert template.name == "Conta de internet"
    assert template.description == "Internet residencial"
    assert template.account_id == "manual"
    assert template.category == '["Despesas fixas", "Habitação", "Internet"]'
    assert service.list() == [template]
    assert service.delete(template.id) is True
    assert service.list() == []
    assert service.delete(template.id) is False


@pytest.mark.parametrize(
    ("name", "description", "direction", "message"),
    [
        (" ", "Descrição", "debit", "Informe um nome para o template"),
        ("Conta", " ", "debit", "Informe uma descrição"),
        ("Conta", "Descrição", "cash", "Tipo de lançamento inválido"),
    ],
)
def test_template_service_rejects_invalid_data_without_persisting(
    tmp_path,
    name,
    description,
    direction,
    message,
):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    service = ManualTemplateManagementService(store)

    with pytest.raises(ManualTemplateValidationError, match=message):
        service.create(
            name=name,
            occurred_on=date(2026, 10, 1),
            description=description,
            direction=direction,
            account_id="manual",
            category=None,
        )

    assert service.list() == []
