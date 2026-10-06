import json

import pytest

from financial_interpreter.modules.finance.category_path import (
    resolve_manual_category_path,
)

CATALOG = {
    "Despesas fixas": {
        "Moradia": ["Aluguel", "Conta de energia"],
        "Serviços": ["Internet"],
    },
    "Saúde": {"Consultas": ["Clínica médica"]},
}


def test_resolve_manual_category_path_accepts_valid_json_path_and_old_leaf_label():
    encoded = json.dumps(["Despesas fixas", "Moradia", "Aluguel"])

    assert resolve_manual_category_path(CATALOG, encoded) == (
        "Despesas fixas",
        "Moradia",
        "Aluguel",
    )
    assert resolve_manual_category_path(CATALOG, "  conta DE energia ") == (
        "Despesas fixas",
        "Moradia",
        "Conta de energia",
    )


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "   ",
        "Categoria inexistente",
        json.dumps(["Despesas fixas", "Moradia", "Categoria inválida"]),
        json.dumps(["Despesas fixas", "Moradia"]),
        "[malformado",
    ],
)
def test_resolve_manual_category_path_rejects_missing_or_invalid_paths(value):
    assert resolve_manual_category_path(CATALOG, value) is None
