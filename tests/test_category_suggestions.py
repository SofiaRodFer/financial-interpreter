from datetime import date
from decimal import Decimal

from financial_interpreter.modules.finance.category_suggestions import (
    suggest_categories,
)
from financial_interpreter.modules.finance.domain import Transaction

CATALOG = {
    "Despesas variáveis": {"Alimentação": ["Supermercado"]},
    "Despesas adicionais": {"Lazer": ["Delivery"]},
    "Receitas": {"Receitas": ["Cashback", "Salário"]},
}


def transaction(identifier: str, description: str, **values) -> Transaction:
    amount = values.pop("amount", Decimal(-10))
    return Transaction(
        id=identifier,
        source="pluggy_api",
        account_id="card",
        occurred_on=date(2026, 9, 1),
        description=description,
        amount=amount,
        **values,
    )


def test_learns_from_a_manually_classified_merchant():
    example = transaction(
        "known",
        "Bistek Supermercados",
        merchant_name="Bistek",
        expense_category="Despesas variáveis",
        transaction_category="Alimentação",
        transaction_subcategory="Supermercado",
        classification_origin="manual",
    )
    target = transaction("new", "Bistek loja 12", merchant_name="Bistek")

    suggestions = suggest_categories(target, [example, target], CATALOG)

    assert suggestions[0]["transaction_subcategory"] == "Supermercado"
    assert suggestions[0]["confidence"] == "high"
    assert "mesmo estabelecimento" in suggestions[0]["reasons"]


def test_uses_local_seed_when_there_is_no_training_history():
    target = transaction("new", "Pedido iFood", source_category="Food delivery")

    suggestions = suggest_categories(target, [], CATALOG)

    assert suggestions[0]["expense_category"] == "Despesas adicionais"
    assert suggestions[0]["transaction_subcategory"] == "Delivery"
    assert suggestions[0]["confidence"] == "medium"


def test_ignores_pluggy_only_classifications_as_training_labels():
    automatic = transaction(
        "automatic",
        "Loja desconhecida",
        expense_category="Despesas variáveis",
        transaction_category="Alimentação",
        transaction_subcategory="Supermercado",
        classification_origin=None,
    )

    assert suggest_categories(transaction("new", "Loja desconhecida"), [automatic], CATALOG) == []


def test_does_not_suggest_expenses_for_an_income_transaction():
    expense_example = transaction(
        "gym",
        "PIX recebido academia",
        amount=Decimal("-150"),
        source_category="Transfer - PIX",
        expense_category="Despesas variáveis",
        transaction_category="Alimentação",
        transaction_subcategory="Supermercado",
        classification_origin="manual",
    )
    income = transaction(
        "pix-income",
        "PIX recebido",
        amount=Decimal("230"),
        source_category="Transfer - PIX",
    )

    assert suggest_categories(income, [expense_example], CATALOG) == []


def test_learns_revenue_classification_only_from_income_history():
    salary = transaction(
        "salary-example",
        "Pagamento de salário recebido",
        amount=Decimal("8500"),
        expense_category="Receitas",
        transaction_category="Receitas",
        transaction_subcategory="Salário",
        classification_origin="manual",
    )
    income = transaction("salary-new", "Pagamento de salário", amount=Decimal("8500"))

    suggestions = suggest_categories(income, [salary], CATALOG)

    assert suggestions[0]["expense_category"] == "Receitas"
    assert suggestions[0]["transaction_subcategory"] == "Salário"
