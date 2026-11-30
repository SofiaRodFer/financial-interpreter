import unittest
from dataclasses import replace
from datetime import date
from decimal import Decimal

from financial_interpreter.modules.finance.analysis import analyze_periods
from financial_interpreter.modules.finance.domain import Transaction


def transaction(
    identifier: str,
    day: date,
    amount: str,
    description: str,
    *,
    expense: str | None = None,
    category: str | None = None,
    subcategory: str | None = None,
    excluded: bool = False,
) -> Transaction:
    return Transaction(
        id=identifier,
        source="fixture",
        account_id="account",
        occurred_on=day,
        description=description,
        amount=Decimal(amount),
        expense_category=expense,
        transaction_category=category,
        transaction_subcategory=subcategory,
        category="Autotransferência" if category == "autotransfer" else None,
        classification_origin="system" if category == "autotransfer" else None,
        excluded=excluded,
    )


class AnalysisTests(unittest.TestCase):
    def test_daily_average_includes_days_without_expenses_and_ignores_excluded_items(self):
        result = analyze_periods(
            [
                transaction("expense", date(2026, 9, 5), "-11790.88", "Compras"),
                transaction("income", date(2026, 9, 5), "15060.93", "Receita"),
                transaction("ignored", date(2026, 9, 6), "-1000", "Desconsiderada", excluded=True),
                transaction("transfer", date(2026, 9, 7), "-1000", "Transferência", category="autotransfer"),
            ],
            start=date(2026, 9, 1),
            end=date(2026, 9, 30),
        )["current"]

        self.assertEqual(result["period"]["days"], 30)
        self.assertEqual(result["summary"]["average_daily_expense"], "393.03")

    def test_daily_average_handles_single_day_and_empty_period(self):
        for items, expected in [
            ([transaction("expense", date(2026, 9, 5), "-75", "Compra")], "75.00"),
            ([], "0.00"),
        ]:
            with self.subTest(expected=expected):
                result = analyze_periods(items, start=date(2026, 9, 5), end=date(2026, 9, 5))["current"]
                self.assertEqual(result["period"]["days"], 1)
                self.assertEqual(result["summary"]["average_daily_expense"], expected)

    def test_daily_comparison_uses_each_period_length(self):
        result = analyze_periods(
            [
                transaction("current", date(2026, 9, 10), "-300", "Atual"),
                transaction("previous", date(2026, 8, 10), "-310", "Anterior"),
            ],
            start=date(2026, 9, 1),
            end=date(2026, 9, 30),
            compare_start=date(2026, 8, 1),
            compare_end=date(2026, 8, 31),
        )

        self.assertEqual(result["current"]["summary"]["average_daily_expense"], "10.00")
        self.assertEqual(result["comparison"]["summary"]["average_daily_expense"], "10.00")

    def test_snapshot_excludes_transfers_and_groups_expenses(self):
        result = analyze_periods(
            [
                transaction("fixed", date(2026, 8, 2), "-100", "Aluguel", expense="Despesas fixas", category="Habitação", subcategory="Aluguel"),
                transaction("food", date(2026, 8, 4), "-50", "Mercado", expense="Despesas variáveis", category="Alimentação", subcategory="Supermercado"),
                transaction("large", date(2026, 8, 9), "-300", "Viagem", expense="Despesas adicionais", category="Lazer", subcategory="Viagens"),
                transaction("income", date(2026, 8, 10), "1000", "Salário"),
                transaction("transfer", date(2026, 8, 11), "200", "Transferência entre contas", category="autotransfer"),
                transaction("ignored", date(2026, 8, 12), "-900", "Compra desconsiderada", excluded=True),
            ],
            start=date(2026, 8, 1),
            end=date(2026, 8, 31),
        )

        snapshot = result["current"]
        self.assertEqual(snapshot["summary"]["transaction_count"], 4)
        self.assertEqual(snapshot["summary"]["expense_total"], "450.00")
        self.assertEqual(snapshot["summary"]["income_total"], "1000.00")
        self.assertEqual(snapshot["summary"]["net_total"], "550.00")
        self.assertEqual(snapshot["planning"]["fixed_expenses"], "96.77")
        self.assertEqual(snapshot["rankings"]["subcategory"][0]["name"], "Viagens")
        self.assertEqual(snapshot["offending_transactions"][0]["description"], "Viagem")

    def test_comparison_period_is_returned_separately(self):
        result = analyze_periods(
            [
                transaction("current", date(2026, 8, 10), "-120", "Atual"),
                transaction("previous", date(2026, 7, 10), "-80", "Anterior"),
            ],
            start=date(2026, 8, 1),
            end=date(2026, 8, 31),
            compare_start=date(2026, 7, 1),
            compare_end=date(2026, 7, 31),
        )

        self.assertEqual(result["current"]["summary"]["expense_total"], "120.00")
        self.assertEqual(result["comparison"]["summary"]["expense_total"], "80.00")
        self.assertEqual(result["comparison"]["period"]["start"], "2026-07-01")

    def test_revenue_and_investment_flows_are_reported_separately_from_consumption(self):
        result = analyze_periods(
            [
                transaction("salary", date(2026, 8, 2), "1000", "Salário", expense="Receitas", category="Receitas", subcategory="Salário"),
                transaction("cashback", date(2026, 8, 3), "20", "Cashback", expense="Receitas", category="Receitas", subcategory="Cashback"),
                transaction("investment", date(2026, 8, 4), "-300", "Aplicação", expense="Investimentos", category="Investimentos", subcategory="Renda fixa"),
                transaction("food", date(2026, 8, 5), "-100", "Mercado", expense="Despesas variáveis", category="Alimentação", subcategory="Supermercado"),
            ],
            start=date(2026, 8, 1),
            end=date(2026, 8, 31),
        )["current"]

        self.assertEqual(result["summary"]["expense_total"], "400.00")
        self.assertEqual(result["summary"]["consumption_expense_total"], "100.00")
        self.assertEqual(result["revenue"]["total"], "1020.00")
        self.assertEqual(result["revenue"]["rankings"]["subcategory"][0]["name"], "Salário")
        self.assertEqual(result["investments"]["contributions"], "300.00")
        self.assertEqual(result["investments"]["net_contributions"], "300.00")
        self.assertEqual(result["timeline"][0]["investment_contributions"], "300.00")

    def test_investment_activity_counts_excluded_flows_and_keeps_proceeds_separate(self):
        january, march = date(2026, 1, 15), date(2026, 3, 15)
        current = analyze_periods(
            [
                transaction("1", january, "-500", "Aplicação RDB", excluded=True),
                transaction("2", january, "-300", "Aporte na carteira Cofrinho", excluded=True),
                transaction("3", march, "150", "Valor recebido de Investimentos", excluded=True),
                transaction("4", march, "4", "Valor recebido de Investimentos", expense="Receitas", subcategory="Proventos/Investim."),
                transaction("5", march, "-100", "Compra de Renda Variável", excluded=True),
                transaction("6", march, "-800", "PIX Saque Troco", excluded=True),
            ], start=date(2026, 1, 1), end=march,
        )["current"]
        rows = current["investments"]["monthly_activity"]
        self.assertEqual([row["net_contributions"] for row in rows], ["800.00", "0.00", "-50.00"])
        self.assertEqual(rows[-1]["cumulative_net_contributions"], "750.00")
        self.assertEqual(rows[-1]["proceeds"], "4.00")
        self.assertEqual(current["summary"]["expense_total"], "0.00")

    def test_reconciliation_keeps_late_investment_out_of_its_purchase_month_snapshot(self):
        october = date(2026, 10, 31)
        november = date(2026, 11, 30)
        contribution = replace(
            transaction("cash", october, "-4000", "Aplicação RDB", excluded=True),
            source="pluggy_api", raw={"raw": {"item_id": "connection"}},
        )
        position = {"investment_id": "existing", "item_id": "connection", "type": "FIXED_INCOME"}
        snapshots = [
            {**position, "captured_on": "2026-09-15", "balance": "9900"},
            {**position, "captured_on": "2026-10-31", "balance": "10000"},
            {**position, "captured_on": "2026-11-30", "balance": "10100"},
            {**position, "investment_id": "late", "captured_on": "2026-11-01", "balance": "4000",
             "amount_original": "4000", "raw": {"purchaseDate": "2026-10-31T03:00:00.000Z"}},
            {**position, "investment_id": "late", "captured_on": "2026-11-30", "balance": "4028"},
        ]

        def reconcile(items):
            return analyze_periods(
                items, start=date(2026, 8, 1), end=november, investment_snapshots=snapshots,
            )["current"]["investments"]["portfolio_reconciliation"]

        aug, sep, oct, nov = reconcile([contribution])
        self.assertIsNone(aug["observed_balance"])
        self.assertEqual(sep["observed_on"], "2026-09-15")
        self.assertIsNone(oct["portfolio_change"])
        self.assertEqual(oct["observed_balance"], "10000.00")
        self.assertEqual(oct["net_contributions"], "4000.00")
        self.assertEqual(nov["portfolio_change"], "4128.00")
        self.assertEqual(nov["timing_adjustment"], "4000.00")
        self.assertEqual(nov["unreconciled_change"], "128.00")
        ambiguous = reconcile([contribution, replace(contribution, id="second")])[-1]
        self.assertEqual(ambiguous["timing_adjustment"], "0.00")

    def test_portfolio_uses_the_latest_snapshot_of_each_asset_before_period_end(self):
        result = analyze_periods(
            [],
            start=date(2026, 9, 1),
            end=date(2026, 9, 7),
            compare_start=date(2026, 8, 1),
            compare_end=date(2026, 8, 31),
            investment_snapshots=[
                {"investment_id": "cdb", "captured_on": "2026-08-31", "balance": "1000"},
                {"investment_id": "cdb", "captured_on": "2026-09-07", "balance": "1050"},
                {"investment_id": "fii", "captured_on": "2026-09-07", "balance": "500", "type": "EQUITY"},
                {"investment_id": "lci", "captured_on": "2026-09-07", "balance": "200", "type": "FIXED_INCOME", "name": "LCI", "due_date": "2027-09-07T00:00:00-03:00"},
            ],
        )

        portfolio = result["current"]["investments"]["portfolio"]
        self.assertEqual(portfolio["balance"], "1750.00")
        self.assertEqual(portfolio["asset_count"], 3)
        self.assertEqual(portfolio["maturities"][0]["name"], "LCI")
        self.assertEqual(result["current"]["investments"]["portfolio_change"], "750.00")

    def test_account_reported_balances_are_visible_but_not_double_counted(self):
        result = analyze_periods(
            [],
            start=date(2026, 10, 1),
            end=date(2026, 10, 6),
            investment_snapshots=[
                {
                    "investment_id": "cdb",
                    "captured_on": "2026-10-06",
                    "balance": "1000",
                    "type": "FIXED_INCOME",
                    "investment_status": "ACTIVE",
                },
                {
                    "investment_id": "pluggy-account:account-1:pocket",
                    "captured_on": "2026-10-06",
                    "balance": "250",
                    "currency": "BRL",
                    "type": "ACCOUNT_BALANCE",
                    "subtype": "RESERVED_BALANCE",
                    "investment_status": "ACTIVE",
                    "raw_json": '{"snapshot_kind":"account_reported_balance","reported_kind":"reserved_balance","account_name":"Conta Nubank"}',
                },
            ],
        )["current"]["investments"]

        self.assertEqual(result["portfolio"]["balance"], "1000.00")
        self.assertEqual(result["portfolio"]["asset_count"], 1)
        self.assertEqual(result["account_reported_balances"]["balance"], "250.00")
        self.assertEqual(result["account_reported_balances"]["positions"][0]["account_name"], "Conta Nubank")

    def test_portfolio_ignores_withdrawn_positions_and_caps_withdrawal_at_balance(self):
        result = analyze_periods(
            [],
            start=date(2026, 9, 1),
            end=date(2026, 9, 7),
            investment_snapshots=[
                {
                    "investment_id": "active-cdb", "captured_on": "2026-09-07", "balance": "100",
                    "amount_withdrawal": "105", "type": "FIXED_INCOME", "name": "CDB ativo",
                    "due_date": "2026-10-07T00:00:00-03:00", "investment_status": "ACTIVE",
                },
                {
                    "investment_id": "withdrawn-cdb", "captured_on": "2026-09-07", "balance": "0",
                    "amount_withdrawal": "0", "type": "FIXED_INCOME", "name": "CDB resgatado",
                    "due_date": "2025-04-13T00:00:00-03:00", "investment_status": "TOTAL_WITHDRAWAL",
                },
            ],
        )

        portfolio = result["current"]["investments"]["portfolio"]
        self.assertEqual(portfolio["balance"], "100.00")
        self.assertEqual(portfolio["withdrawal_available"], "100.00")
        self.assertEqual(portfolio["asset_count"], 1)
        self.assertEqual([item["name"] for item in portfolio["maturities"]], ["CDB ativo"])


if __name__ == "__main__":
    unittest.main()
