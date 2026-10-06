import asyncio
import io
import json
import unittest
from datetime import date
from decimal import Decimal
from email.message import Message
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.request import Request
from uuid import UUID

from financial_interpreter.connectors.pluggy_api import (
    PluggyApiConfig,
    PluggyApiConnector,
    PluggyApiError,
    _PluggyRedirectHandler,
)


def response(payload: dict):
    return io.BytesIO(json.dumps(payload).encode("utf-8"))


def http_error(status: int, *, retry_after: str | None = None) -> HTTPError:
    headers = Message()
    if retry_after:
        headers["Retry-After"] = retry_after
    return HTTPError(
        "https://api.pluggy.ai/accounts",
        status,
        "temporary test response",
        headers,
        io.BytesIO(b'{"message":"test error"}'),
    )


def connector(
    *, item_ids: tuple[str, ...] = (), api_url: str = "https://api.pluggy.ai"
) -> PluggyApiConnector:
    return PluggyApiConnector(
        PluggyApiConfig(
            api_url=api_url,
            client_id="test-client",
            client_secret="test-secret",
            item_ids=item_ids,
        )
    )


class PluggyApiTests(unittest.TestCase):
    def test_transaction_id_queries_split_into_maximum_batches_of_500(self):
        pluggy = connector(item_ids=("item-1",))
        transaction_ids = [str(UUID(int=index + 1)) for index in range(501)]
        transaction_ids.append(transaction_ids[0])
        account = {"id": "account-1", "type": "BANK"}

        with (
            patch.object(pluggy, "_authenticate", return_value="test-api-key"),
            patch.object(pluggy, "_list_accounts", return_value=[account]),
            patch.object(pluggy, "_request", return_value={"results": []}) as request,
        ):
            records = asyncio.run(
                pluggy.fetch_transactions_by_ids(
                    item_id="item-1",
                    account_id="account-1",
                    transaction_ids=transaction_ids,
                )
            )

        self.assertEqual(records, [])
        self.assertEqual(request.call_count, 2)
        batches = [
            call.kwargs["params"]["ids"].split(",") for call in request.call_args_list
        ]
        self.assertEqual([len(batch) for batch in batches], [500, 1])
        self.assertEqual(batches[0][0], str(UUID(int=1)))
        self.assertEqual(batches[1][0], str(UUID(int=501)))
        for call in request.call_args_list:
            self.assertEqual(call.args[:2], ("GET", "/v2/transactions"))
            self.assertEqual(call.kwargs["params"]["accountId"], "account-1")
            self.assertNotIn("createdAtFrom", call.kwargs["params"])

    def test_created_since_query_normalizes_timestamp_and_keeps_filter_when_paging(
        self,
    ):
        pluggy = connector(item_ids=("item-1",))
        account = {"id": "account-1", "type": "BANK"}
        first = {
            "id": str(UUID(int=1001)),
            "accountId": "account-1",
            "date": "2026-10-01T12:00:00.000Z",
            "createdAt": "2026-10-01T12:01:00.000Z",
            "description": "Conta sintética",
            "amount": "12.34",
            "type": "DEBIT",
        }
        second = {**first, "id": str(UUID(int=1002))}

        with (
            patch.object(pluggy, "_authenticate", return_value="test-api-key"),
            patch.object(pluggy, "_list_accounts", return_value=[account]),
            patch.object(
                pluggy,
                "_request",
                side_effect=[
                    {
                        "results": [first],
                        "next": "?accountId=account-1&after=cursor%2Bvalue",
                    },
                    {"results": [second], "next": None},
                ],
            ) as request,
        ):
            records = asyncio.run(
                pluggy.fetch_transactions_created_since(
                    item_id="item-1",
                    account_id="account-1",
                    created_at_from="2026-10-01T01:00:00-03:00",
                )
            )

        self.assertEqual(len(records), 2)
        self.assertEqual(
            [record["external_id"] for record in records],
            [f"pluggy-api:{first['id']}", f"pluggy-api:{second['id']}"],
        )
        self.assertEqual(request.call_count, 2)
        first_params = request.call_args_list[0].kwargs["params"]
        second_params = request.call_args_list[1].kwargs["params"]
        self.assertEqual(first_params["createdAtFrom"], "2026-10-01T04:00:00.000Z")
        self.assertEqual(second_params["createdAtFrom"], first_params["createdAtFrom"])
        self.assertEqual(second_params["after"], "cursor+value")
        self.assertNotIn("ids", first_params)
        self.assertNotIn("ids", second_params)

    def test_incremental_queries_require_configured_item_and_valid_filters(self):
        pluggy = connector(item_ids=("item-1",))
        with patch.object(pluggy, "_authenticate") as authenticate:
            with self.assertRaisesRegex(PluggyApiError, "não está configurado"):
                asyncio.run(
                    pluggy.fetch_transactions_by_ids(
                        item_id="other-item",
                        account_id="account-1",
                        transaction_ids=[str(UUID(int=1))],
                    )
                )
            with self.assertRaisesRegex(PluggyApiError, "fuso horário"):
                asyncio.run(
                    pluggy.fetch_transactions_created_since(
                        item_id="item-1",
                        account_id="account-1",
                        created_at_from="2026-10-01T12:00:00",
                    )
                )
            with self.assertRaisesRegex(PluggyApiError, "ID inválido"):
                asyncio.run(
                    pluggy.fetch_transactions_by_ids(
                        item_id="item-1",
                        account_id="account-1",
                        transaction_ids=["not-a-uuid"],
                    )
                )
        authenticate.assert_not_called()

    def test_pluggy_base_url_and_redirect_handler_enforce_host_allowlist(self):
        invalid = connector(api_url="https://api.pluggy.ai.attacker.example")
        with patch("financial_interpreter.connectors.pluggy_api._open_url") as open_url:
            with self.assertRaisesRegex(PluggyApiError, "allowlist HTTPS"):
                invalid._request("GET", "/accounts")
        open_url.assert_not_called()

        handler = _PluggyRedirectHandler()
        request = Request("https://api.pluggy.ai/v2/transactions")
        allowed = handler.redirect_request(
            request,
            None,
            302,
            "Found",
            {},
            "https://api.pluggy.ai/v2/transactions?after=cursor",
        )
        denied = handler.redirect_request(
            request,
            None,
            302,
            "Found",
            {},
            "https://attacker.example/collect",
        )
        self.assertIsNotNone(allowed)
        self.assertIsNone(denied)

    def test_retries_transient_server_error_with_bounded_backoff(self):
        with (
            patch(
                "financial_interpreter.connectors.pluggy_api._open_url",
                side_effect=[http_error(503), response({"results": []})],
            ) as open_url,
            patch("financial_interpreter.connectors.pluggy_api.time.sleep") as sleep,
        ):
            payload = connector()._request("GET", "/accounts")

        self.assertEqual(payload, {"results": []})
        self.assertEqual(open_url.call_count, 2)
        sleep.assert_called_once_with(0.5)

    def test_honors_numeric_retry_after_for_rate_limit(self):
        with (
            patch(
                "financial_interpreter.connectors.pluggy_api._open_url",
                side_effect=[
                    http_error(429, retry_after="2"),
                    response({"results": []}),
                ],
            ),
            patch("financial_interpreter.connectors.pluggy_api.time.sleep") as sleep,
        ):
            payload = connector()._request("GET", "/accounts")

        self.assertEqual(payload, {"results": []})
        sleep.assert_called_once_with(2.0)

    def test_honors_http_date_retry_after(self):
        with (
            patch(
                "financial_interpreter.connectors.pluggy_api._open_url",
                side_effect=[
                    http_error(503, retry_after="Wed, 21 Oct 2015 07:28:00 GMT"),
                    response({"results": []}),
                ],
            ),
            patch("financial_interpreter.connectors.pluggy_api.time.sleep") as sleep,
        ):
            payload = connector()._request("GET", "/accounts")

        self.assertEqual(payload, {"results": []})
        sleep.assert_called_once_with(0.0)

    def test_retries_transient_transport_error(self):
        with (
            patch(
                "financial_interpreter.connectors.pluggy_api._open_url",
                side_effect=[URLError("temporary test failure"), response({"ok": True})],
            ) as open_url,
            patch("financial_interpreter.connectors.pluggy_api.time.sleep") as sleep,
        ):
            payload = connector()._request("GET", "/accounts")

        self.assertEqual(payload, {"ok": True})
        self.assertEqual(open_url.call_count, 2)
        sleep.assert_called_once_with(0.5)

    def test_retries_timeout_before_reporting_failure(self):
        with (
            patch(
                "financial_interpreter.connectors.pluggy_api._open_url",
                side_effect=[TimeoutError("temporary test timeout"), response({"ok": True})],
            ) as open_url,
            patch("financial_interpreter.connectors.pluggy_api.time.sleep") as sleep,
        ):
            payload = connector()._request("GET", "/accounts")

        self.assertEqual(payload, {"ok": True})
        self.assertEqual(open_url.call_count, 2)
        sleep.assert_called_once_with(0.5)

    def test_does_not_retry_permanent_client_error(self):
        with (
            patch(
                "financial_interpreter.connectors.pluggy_api._open_url",
                side_effect=http_error(400),
            ) as open_url,
            patch("financial_interpreter.connectors.pluggy_api.time.sleep") as sleep,
        ):
            with self.assertRaisesRegex(PluggyApiError, "HTTP 400: test error"):
                connector()._request("GET", "/accounts")

        self.assertEqual(open_url.call_count, 1)
        sleep.assert_not_called()

    def test_respects_retry_after_longer_than_local_wait_budget(self):
        with (
            patch(
                "financial_interpreter.connectors.pluggy_api._open_url",
                side_effect=http_error(429, retry_after="30"),
            ) as open_url,
            patch("financial_interpreter.connectors.pluggy_api.time.sleep") as sleep,
        ):
            with self.assertRaisesRegex(PluggyApiError, "HTTP 429: test error"):
                connector()._request("GET", "/accounts")

        self.assertEqual(open_url.call_count, 1)
        sleep.assert_not_called()

    def test_caps_transient_retries_at_three_total_attempts(self):
        with (
            patch(
                "financial_interpreter.connectors.pluggy_api._open_url",
                side_effect=[http_error(503), http_error(503), http_error(503)],
            ) as open_url,
            patch("financial_interpreter.connectors.pluggy_api.time.sleep") as sleep,
        ):
            with self.assertRaisesRegex(PluggyApiError, "HTTP 503: test error"):
                connector()._request("GET", "/accounts")

        self.assertEqual(open_url.call_count, 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [0.5, 1.0])

    def test_maps_bank_transaction_using_exact_decimal_amount(self):
        record = PluggyApiConnector._transaction_record(
            {
                "id": "transaction-1",
                "date": "2026-08-21T12:30:00.000Z",
                "description": "Compra de alto valor",
                "amount": "8949.37",
                "type": "DEBIT",
                "currencyCode": "BRL",
            },
            "item-1",
            {"id": "account-1", "type": "BANK"},
            "BANK",
        )

        self.assertIsNotNone(record)
        assert record is not None
        self.assertEqual(record["date"], date(2026, 8, 21).isoformat())
        self.assertEqual(record["amount"], "8949.37")
        self.assertEqual(record["direction"], "debit")
        self.assertEqual(record["source"], "pluggy_api")
        self.assertEqual(record["external_id"], "pluggy-api:transaction-1")

    def test_maps_credit_card_credit_as_positive_refund(self):
        record = PluggyApiConnector._transaction_record(
            {
                "id": "transaction-2",
                "date": "2026-08-22",
                "description": "Estorno",
                "amount": -20,
                "type": "CREDIT",
            },
            "item-1",
            {"id": "card-1", "type": "CREDIT"},
            "CREDIT",
        )

        self.assertEqual(record["amount"], "20")
        self.assertEqual(record["direction"], "credit")
        self.assertEqual(record["kind"], "card")

    def test_keeps_account_currency_conversion_for_international_transaction(self):
        record = PluggyApiConnector._transaction_record(
            {
                "id": "transaction-usd",
                "date": "2026-09-14T21:46:51-03:00",
                "description": "Compra em dólar",
                "amount": "2.20",
                "amountInAccountCurrency": "11.77",
                "type": "DEBIT",
                "currencyCode": "USD",
            },
            "item-1",
            {"id": "card-1", "type": "CREDIT", "currencyCode": "BRL"},
            "CREDIT",
        )

        assert record is not None
        self.assertEqual(record["amount_in_account_currency"], "11.77")
        self.assertEqual(record["account_currency"], "BRL")

    def test_next_cursor_keeps_only_query_parameters(self):
        params = PluggyApiConnector._next_params(
            "?accountId=account-1&after=cursor%2Bvalue",
            "account-1",
        )

        self.assertEqual(params, {"accountId": "account-1", "after": "cursor+value"})

    def test_converts_utc_timestamp_to_brazil_timezone_before_getting_date(self):
        self.assertEqual(
            PluggyApiConnector._date_value("2026-08-01T02:30:00.000Z"),
            "2026-07-31",
        )
        self.assertEqual(
            PluggyApiConnector._timestamp_value("2026-08-01T02:30:00.000Z"),
            "2026-07-31T23:30:00-03:00",
        )

    def test_ignores_invalid_transaction(self):
        self.assertIsNone(
            PluggyApiConnector._transaction_record(
                {"id": "transaction-3", "date": "not-a-date", "amount": Decimal("1")},
                "item-1",
                {"id": "account-1", "type": "BANK"},
                "BANK",
            )
        )

    def test_maps_investment_position_for_a_snapshot(self):
        record = PluggyApiConnector._investment_record(
            {
                "id": "investment-1",
                "name": "CDB PicPay",
                "balance": "10786.48",
                "currencyCode": "BRL",
                "type": "FIXED_INCOME",
                "subtype": "CDB",
                "amountOriginal": "10000",
                "amountProfit": "786.48",
                "dueDate": "2027-09-07T00:00:00.000Z",
                "gracePeriodDate": "2026-10-07T00:00:00.000Z",
                "issuer": "PicPay",
                "rate": 100,
                "rateType": "CDI",
                "lastMonthRate": 0.9,
                "updatedAt": "2026-09-07T12:00:00.000Z",
                "institution": {"name": "PicPay"},
            },
            "item-1",
        )

        self.assertIsNotNone(record)
        assert record is not None
        self.assertEqual(record["investment_id"], "investment-1")
        self.assertEqual(record["balance"], "10786.48")
        self.assertEqual(record["type"], "FIXED_INCOME")
        self.assertEqual(record["institution"], "PicPay")
        self.assertEqual(record["due_date"], "2027-09-06T21:00:00-03:00")
        self.assertEqual(record["rate_type"], "CDI")

    def test_maps_cofrinho_and_automatically_invested_account_balances(self):
        records = PluggyApiConnector._account_investment_records(
            "item-1",
            {
                "id": "account-1",
                "type": "BANK",
                "subtype": "CHECKING_ACCOUNT",
                "name": "Conta corrente",
                "marketingName": "Conta PicPay",
                "currencyCode": "BRL",
                "updatedAt": "2026-10-06T12:00:00.000Z",
                "bankData": {
                    "automaticallyInvestedBalance": "2154.46",
                    "hasReservedBalance": True,
                    "reservedBalances": [
                        {
                            "name": "Cofrinho viagem",
                            "availableAmounts": [
                                {"amount": "1000.04", "remuneration": {"indexer": "CDI"}},
                                {"amount": "25.96"},
                            ],
                        }
                    ],
                },
            },
        )

        self.assertEqual([record["subtype"] for record in records], ["RESERVED_BALANCE", "AUTOMATICALLY_INVESTED"])
        self.assertEqual([record["balance"] for record in records], ["1026.00", "2154.46"])
        self.assertEqual(records[0]["raw"]["snapshot_kind"], "account_reported_balance")
        self.assertEqual(records[0]["raw"]["reported_kind"], "reserved_balance")

    def test_maps_explicit_investment_account_balance(self):
        records = PluggyApiConnector._account_investment_records(
            "item-1",
            {
                "id": "investment-account-1",
                "type": "INVESTMENT",
                "name": "Conta investimento",
                "balance": "987.65",
                "currencyCode": "BRL",
            },
        )

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["balance"], "987.65")
        self.assertEqual(records[0]["raw"]["reported_kind"], "investment_account")
