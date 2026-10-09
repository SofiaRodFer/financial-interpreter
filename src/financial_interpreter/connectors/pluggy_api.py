from __future__ import annotations

import asyncio
import hashlib
import json
import time
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import UUID

from financial_interpreter.modules.finance.normalization import LOCAL_TIMEZONE

_REQUEST_TIMEOUT_SECONDS = 60
_REQUEST_MAX_ATTEMPTS = 3
_REQUEST_RETRY_BASE_SECONDS = 0.5
_REQUEST_RETRY_MAX_SECONDS = 2.0
_REQUEST_RETRY_AFTER_MAX_SECONDS = 10.0
_RETRYABLE_HTTP_STATUSES = {408, 425, 429, 500, 502, 503, 504}
_PLUGGY_API_HOST = "api.pluggy.ai"
_MAX_TRANSACTION_IDS_PER_REQUEST = 500


def _is_allowed_pluggy_url(value: str) -> bool:
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme == "https"
        and parsed.hostname == _PLUGGY_API_HOST
        and port in {None, 443}
        and parsed.username is None
        and parsed.password is None
    )


class _PluggyRedirectHandler(HTTPRedirectHandler):
    """Follow redirects only when the destination stays on Pluggy's API host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _is_allowed_pluggy_url(newurl):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open_url(request: Request, *, timeout: float):
    return build_opener(_PluggyRedirectHandler()).open(request, timeout=timeout)


class PluggyApiError(RuntimeError):
    """Erro de comunicação ou resposta inválida da API oficial do Pluggy."""


@dataclass(frozen=True)
class PluggyApiConfig:
    api_url: str
    client_id: str
    client_secret: str = field(repr=False)
    item_ids: tuple[str, ...]
    page_size: int = 500


@dataclass(frozen=True)
class PluggyApiSyncResult:
    status: str
    records: list[dict[str, Any]]
    message: str = ""
    accounts: list[dict[str, Any]] = field(default_factory=list)
    investments: list[dict[str, Any]] = field(default_factory=list)
    account_investments: list[dict[str, Any]] = field(default_factory=list)
    account_item_ids: tuple[str, ...] = ()


class PluggyApiConnector:
    """Coleta contas e transações usando a API oficial do Pluggy."""

    def __init__(self, config: PluggyApiConfig) -> None:
        self.config = config

    async def sync(self) -> PluggyApiSyncResult:
        records, accounts, investments, account_investments = await asyncio.to_thread(self._collect)
        if not records:
            raise PluggyApiError("A API do Pluggy não retornou transações")
        return PluggyApiSyncResult(
            status="synchronized",
            records=records,
            accounts=accounts,
            investments=investments,
            account_investments=account_investments,
            account_item_ids=self.config.item_ids,
        )

    async def test_connection(self) -> dict[str, str]:
        await asyncio.to_thread(self._authenticate)
        return {"status": "ok", "message": "Credenciais aceitas pela API do Pluggy"}

    async def fetch_transactions_by_ids(
        self,
        *,
        item_id: str,
        account_id: str,
        transaction_ids: list[str] | tuple[str, ...],
    ) -> list[dict[str, Any]]:
        """Fetches current versions of specific transactions for a configured Item."""
        return await asyncio.to_thread(
            self._fetch_transactions_by_ids,
            item_id,
            account_id,
            tuple(transaction_ids),
        )

    async def fetch_transactions_created_since(
        self,
        *,
        item_id: str,
        account_id: str,
        created_at_from: str,
    ) -> list[dict[str, Any]]:
        """Fetches transactions created since a timestamp without accepting a URL."""
        return await asyncio.to_thread(
            self._fetch_transactions_created_since,
            item_id,
            account_id,
            created_at_from,
        )

    def _collect(
        self,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        api_key = self._authenticate()
        records: list[dict[str, Any]] = []
        accounts: list[dict[str, Any]] = []
        investments: list[dict[str, Any]] = []
        account_investments: list[dict[str, Any]] = []
        for item_id in self.config.item_ids:
            item_accounts = self._list_accounts(api_key, item_id)
            for account in item_accounts:
                accounts.append(self._account_record(item_id, account))
                account_investments.extend(
                    self._account_investment_records(item_id, account)
                )
                records.extend(self._list_transactions(api_key, item_id, account))
            # Alguns conectores não oferecem investimentos. Isso não pode
            # impedir a sincronização bancária de uma conexão válida.
            try:
                investments.extend(self._list_investments(api_key, item_id))
            except PluggyApiError:
                pass
        return records, accounts, investments, account_investments

    def _authenticate(self) -> str:
        payload = self._request(
            "POST",
            "/auth",
            body={
                "clientId": self.config.client_id,
                "clientSecret": self.config.client_secret,
            },
        )
        api_key = payload.get("apiKey") or payload.get("accessToken")
        if not api_key:
            raise PluggyApiError("A autenticação do Pluggy não retornou uma chave de API")
        return str(api_key)

    def _list_accounts(self, api_key: str, item_id: str) -> list[dict[str, Any]]:
        payload = self._request(
            "GET",
            "/accounts",
            params={"itemId": item_id},
            api_key=api_key,
        )
        return self._results(payload)

    def _list_transactions(
        self,
        api_key: str,
        item_id: str,
        account: dict[str, Any],
    ) -> list[dict[str, Any]]:
        account_id = str(account.get("id") or account.get("accountId") or "")
        if not account_id:
            return []
        account_type = str(account.get("type") or "BANK").upper()
        return self._list_transaction_pages(
            api_key,
            item_id,
            account,
            account_type,
            {"accountId": account_id},
        )

    def _list_transaction_pages(
        self,
        api_key: str,
        item_id: str,
        account: dict[str, Any],
        account_type: str,
        initial_params: dict[str, Any],
        *,
        requested_ids: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        account_id = str(account.get("id") or account.get("accountId") or "")
        if not account_id:
            raise PluggyApiError("A conta Pluggy não tem um identificador")
        params = dict(initial_params)
        records: list[dict[str, Any]] = []
        seen_cursors: set[str] = set()
        while True:
            payload = self._request(
                "GET",
                "/v2/transactions",
                params=params,
                api_key=api_key,
            )
            for transaction in self._results(payload):
                transaction_id = str(transaction.get("id") or "")
                transaction_account_id = str(transaction.get("accountId") or account_id)
                if transaction_account_id != account_id:
                    continue
                if requested_ids is not None and transaction_id not in requested_ids:
                    continue
                record = self._transaction_record(
                    transaction, item_id, account, account_type
                )
                if record:
                    records.append(record)
            next_cursor = payload.get("next")
            if not next_cursor:
                break
            next_cursor = str(next_cursor)
            if next_cursor in seen_cursors:
                raise PluggyApiError(
                    "A paginação de transações do Pluggy entrou em loop"
                )
            seen_cursors.add(next_cursor)
            next_params = self._next_params(next_cursor, account_id)
            if str(next_params.get("accountId") or account_id) != account_id:
                raise PluggyApiError("A paginação do Pluggy apontou para outra conta")
            after = next_params.get("after")
            if not after:
                raise PluggyApiError(
                    "A paginação do Pluggy não retornou um cursor válido"
                )
            params = {**initial_params, "after": after}
        return records

    def _fetch_transactions_by_ids(
        self,
        item_id: str,
        account_id: str,
        transaction_ids: tuple[str, ...],
    ) -> list[dict[str, Any]]:
        normalized_ids = self._normalize_transaction_ids(transaction_ids)
        if not normalized_ids:
            return []
        account_id = account_id.strip()
        api_key, account = self._query_context(item_id, account_id)
        account_type = str(account.get("type") or "BANK").upper()
        records: list[dict[str, Any]] = []
        for offset in range(0, len(normalized_ids), _MAX_TRANSACTION_IDS_PER_REQUEST):
            batch = normalized_ids[offset : offset + _MAX_TRANSACTION_IDS_PER_REQUEST]
            records.extend(
                self._list_transaction_pages(
                    api_key,
                    item_id,
                    account,
                    account_type,
                    {
                        "accountId": account_id,
                        "ids": ",".join(batch),
                        "pageSize": min(max(self.config.page_size, 1), 500),
                    },
                    requested_ids=set(batch),
                )
            )
        return records

    def _fetch_transactions_created_since(
        self,
        item_id: str,
        account_id: str,
        created_at_from: str,
    ) -> list[dict[str, Any]]:
        normalized_timestamp = self._normalize_created_at_from(created_at_from)
        account_id = account_id.strip()
        api_key, account = self._query_context(item_id, account_id)
        return self._list_transaction_pages(
            api_key,
            item_id,
            account,
            str(account.get("type") or "BANK").upper(),
            {
                "accountId": account_id,
                "createdAtFrom": normalized_timestamp,
                "pageSize": min(max(self.config.page_size, 1), 500),
            },
        )

    def _query_context(
        self,
        item_id: str,
        account_id: str,
    ) -> tuple[str, dict[str, Any]]:
        normalized_item_id = item_id.strip()
        normalized_account_id = account_id.strip()
        configured_items = {
            value.strip() for value in self.config.item_ids if value.strip()
        }
        if not normalized_item_id or normalized_item_id not in configured_items:
            raise PluggyApiError("O Item informado não está configurado neste conector")
        if not normalized_account_id:
            raise PluggyApiError("Informe uma conta Pluggy válida")
        api_key = self._authenticate()
        account = next(
            (
                candidate
                for candidate in self._list_accounts(api_key, normalized_item_id)
                if str(candidate.get("id") or candidate.get("accountId") or "")
                == normalized_account_id
            ),
            None,
        )
        if account is None:
            raise PluggyApiError("A conta informada não pertence ao Item configurado")
        return api_key, account

    @staticmethod
    def _normalize_transaction_ids(transaction_ids: tuple[str, ...]) -> tuple[str, ...]:
        normalized: list[str] = []
        seen: set[str] = set()
        for raw_id in transaction_ids:
            value = str(raw_id).strip()
            if not value:
                continue
            try:
                value = str(UUID(value))
            except (TypeError, ValueError, AttributeError) as exc:
                raise PluggyApiError(
                    "A consulta de transações recebeu um ID inválido"
                ) from exc
            if value not in seen:
                seen.add(value)
                normalized.append(value)
        return tuple(normalized)

    @staticmethod
    def _normalize_created_at_from(value: str) -> str:
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except (AttributeError, TypeError, ValueError) as exc:
            raise PluggyApiError("A data createdAtFrom do Pluggy é inválida") from exc
        if parsed.tzinfo is None:
            raise PluggyApiError("createdAtFrom precisa informar fuso horário")
        return (
            parsed.astimezone(UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z")
        )

    def _list_investments(self, api_key: str, item_id: str) -> list[dict[str, Any]]:
        page = 1
        records: list[dict[str, Any]] = []
        while True:
            payload = self._request(
                "GET",
                "/investments",
                params={"itemId": item_id, "page": page, "pageSize": self.config.page_size},
                api_key=api_key,
            )
            items = self._results(payload)
            records.extend(
                record
                for investment in items
                if (record := self._investment_record(investment, item_id)) is not None
            )
            total_pages = payload.get("totalPages")
            if not items or (isinstance(total_pages, int) and page >= total_pages):
                break
            page += 1
        return records

    @staticmethod
    def _investment_record(investment: dict[str, Any], item_id: str) -> dict[str, Any] | None:
        investment_id = investment.get("id")
        balance = investment.get("balance")
        if not investment_id or balance is None:
            return None
        try:
            numeric_balance = Decimal(str(balance))
        except (InvalidOperation, TypeError, ValueError):
            return None
        institution = investment.get("institution")
        institution = institution if isinstance(institution, dict) else {}
        return {
            "investment_id": str(investment_id),
            "item_id": item_id,
            "name": str(investment.get("name") or "Investimento sem nome"),
            "type": str(investment.get("type") or "OTHER"),
            "subtype": investment.get("subtype"),
            "institution": institution.get("name"),
            "balance": str(numeric_balance),
            "currency": str(investment.get("currencyCode") or "BRL"),
            "amount_original": investment.get("amountOriginal"),
            "amount_profit": investment.get("amountProfit"),
            "amount_withdrawal": investment.get("amountWithdrawal"),
            "due_date": PluggyApiConnector._timestamp_value(investment.get("dueDate")),
            "grace_period_date": PluggyApiConnector._timestamp_value(investment.get("gracePeriodDate")),
            "issuer": investment.get("issuer"),
            "rate": investment.get("rate"),
            "rate_type": investment.get("rateType"),
            "fixed_annual_rate": investment.get("fixedAnnualRate"),
            "investment_status": investment.get("status"),
            "annual_rate": investment.get("annualRate"),
            "last_month_rate": investment.get("lastMonthRate"),
            "last_twelve_months_rate": investment.get("lastTwelveMonthsRate"),
            "updated_at": PluggyApiConnector._timestamp_value(investment.get("updatedAt") or investment.get("date")),
            "raw": investment,
        }

    @staticmethod
    def _account_investment_records(
        item_id: str,
        account: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """Map investment amounts exposed on account resources, separately.

        Pluggy reports named reserved balances (for example, savings pockets)
        and automatically invested balances on /accounts. These are account
        aggregates and can overlap with the instrument-level /investments feed,
        so downstream analysis must display them separately from that portfolio.
        """
        account_id = str(account.get("id") or account.get("accountId") or "").strip()
        if not account_id:
            return []

        bank_data = account.get("bankData")
        bank_data = bank_data if isinstance(bank_data, dict) else {}
        currency = str(account.get("currencyCode") or "BRL").upper()
        account_name = str(
            account.get("marketingName") or account.get("name") or "Conta Pluggy"
        )
        institution = account.get("institution")
        if isinstance(institution, dict):
            institution = institution.get("name")
        institution = str(institution or "") or None
        updated_at = PluggyApiConnector._timestamp_value(account.get("updatedAt"))
        results: list[dict[str, Any]] = []

        def add_record(
            kind: str,
            name: str,
            balance: Decimal,
            raw_detail: Any,
            stable_key: str | None = None,
        ) -> None:
            if balance <= 0:
                return
            suffix = hashlib.sha256(
                f"{account_id}\0{kind}\0{stable_key or name}".encode()
            ).hexdigest()[:20]
            results.append(
                {
                    "investment_id": f"pluggy-account:{account_id}:{suffix}",
                    "item_id": item_id,
                    "name": name,
                    "type": "ACCOUNT_BALANCE",
                    "subtype": kind.upper(),
                    "institution": institution,
                    "balance": str(balance),
                    "currency": currency,
                    "amount_withdrawal": None,
                    "investment_status": "ACTIVE",
                    "updated_at": updated_at,
                    "raw": {
                        "snapshot_kind": "account_reported_balance",
                        "reported_kind": kind,
                        "account_name": account_name,
                        "account_id": account_id,
                        "balance_detail": raw_detail,
                    },
                }
            )

        reserved_balances = bank_data.get("reservedBalances")
        if not isinstance(reserved_balances, list):
            reserved_balances = account.get("reservedBalances")
        if isinstance(reserved_balances, list):
            for index, reserved in enumerate(reserved_balances):
                if not isinstance(reserved, dict):
                    continue
                amounts = reserved.get("availableAmounts")
                total = Decimal(0)
                if isinstance(amounts, list):
                    for amount in amounts:
                        if not isinstance(amount, dict) or amount.get("amount") is None:
                            continue
                        try:
                            total += Decimal(str(amount["amount"]))
                        except (InvalidOperation, TypeError, ValueError):
                            continue
                if total <= 0:
                    for key in ("balance", "amount", "availableAmount"):
                        if reserved.get(key) is None:
                            continue
                        try:
                            total = Decimal(str(reserved[key]))
                        except (InvalidOperation, TypeError, ValueError):
                            total = Decimal(0)
                        break
                name = str(reserved.get("name") or f"Saldo reservado {index + 1}")
                stable_key = str(reserved.get("id") or f"{index}:{name}")
                add_record("reserved_balance", name, total, reserved, stable_key)

        automatically_invested = bank_data.get("automaticallyInvestedBalance")
        if automatically_invested is None:
            automatically_invested = account.get("automaticallyInvestedBalance")
        if automatically_invested is not None:
            try:
                auto_balance = Decimal(str(automatically_invested))
            except (InvalidOperation, TypeError, ValueError):
                auto_balance = Decimal(0)
            add_record(
                "automatically_invested",
                f"Aplicação automática · {account_name}",
                auto_balance,
                {"automaticallyInvestedBalance": automatically_invested},
            )

        account_type = str(account.get("type") or "").upper()
        account_subtype = str(account.get("subtype") or "").upper()
        name_text = f"{account.get('name') or ''} {account.get('marketingName') or ''}".casefold()
        is_investment_account = (
            account_type in {"INVESTMENT", "INVESTMENT_ACCOUNT"}
            or account_subtype in {"INVESTMENT", "INVESTMENT_ACCOUNT", "INVESTMENTS"}
            or "conta investimento" in name_text
            or "conta de investimento" in name_text
            or "investment account" in name_text
        )
        if is_investment_account and not results:
            raw_balance = account.get("balance")
            if raw_balance is None:
                raw_balance = bank_data.get("closingBalance")
            try:
                balance = Decimal(str(raw_balance or "0"))
            except (InvalidOperation, TypeError, ValueError):
                balance = Decimal(0)
            add_record("investment_account", account_name, balance, {"balance": raw_balance})

        return results

    @staticmethod
    def _transaction_record(
        transaction: dict[str, Any],
        item_id: str,
        account: dict[str, Any],
        account_type: str,
    ) -> dict[str, Any] | None:
        transaction_id = transaction.get("id")
        occurred_at = PluggyApiConnector._timestamp_value(transaction.get("date"))
        occurred_on = occurred_at[:10] if occurred_at else None
        if not transaction_id or not occurred_on:
            return None
        amount = transaction.get("amount")
        if amount is None:
            return None
        merchant = transaction.get("merchant")
        merchant_name = merchant.get("name") if isinstance(merchant, dict) else None
        description = (
            transaction.get("description")
            or transaction.get("descriptionRaw")
            or merchant_name
            or "Transação Pluggy"
        )
        try:
            numeric_amount = Decimal(str(amount))
        except (InvalidOperation, TypeError, ValueError):
            return None
        if account_type == "CREDIT":
            direction = "debit" if numeric_amount >= 0 else "credit"
            kind = "card"
        else:
            direction = "credit" if str(transaction.get("type", "")).upper() == "CREDIT" else "debit"
            kind = "cash"
        payment_data = transaction.get("paymentData")
        payment_data = payment_data if isinstance(payment_data, dict) else {}
        payer = payment_data.get("payer") if isinstance(payment_data.get("payer"), dict) else {}
        receiver = payment_data.get("receiver") if isinstance(payment_data.get("receiver"), dict) else {}
        credit_card = transaction.get("creditCardMetadata")
        credit_card = credit_card if isinstance(credit_card, dict) else {}
        merchant = merchant if isinstance(merchant, dict) else {}
        return {
            "source": "pluggy_api",
            "external_id": f"pluggy-api:{transaction_id}",
            "account_id": str(account.get("id") or account.get("accountId")),
            "date": occurred_on,
            "occurred_at": occurred_at,
            "description": str(description),
            "amount": str(abs(numeric_amount)),
            "direction": direction,
            "currency": str(transaction.get("currencyCode") or "BRL"),
            "amount_in_account_currency": transaction.get("amountInAccountCurrency"),
            "account_currency": account.get("currencyCode"),
            "category": transaction.get("category"),
            "source_category_id": transaction.get("categoryId"),
            "status": str(transaction.get("status") or "pending").lower(),
            "provider_code": transaction.get("providerCode"),
            "provider_id": transaction.get("providerId"),
            "operation_type": transaction.get("operationType"),
            "operation_type_additional_info": transaction.get("operationTypeAdditionalInfo"),
            "payment_method": payment_data.get("paymentMethod"),
            "payer_name": payer.get("name"),
            "receiver_name": receiver.get("name"),
            "merchant_name": merchant.get("name"),
            "merchant_business_name": merchant.get("businessName"),
            "merchant_cnpj": merchant.get("cnpj"),
            "merchant_category": merchant.get("category"),
            "installment_number": credit_card.get("installmentNumber"),
            "total_installments": credit_card.get("totalInstallments"),
            "total_amount": credit_card.get("totalAmount"),
            "purchase_date": credit_card.get("purchaseDate"),
            "source_created_at": PluggyApiConnector._timestamp_value(transaction.get("createdAt")),
            "source_updated_at": PluggyApiConnector._timestamp_value(transaction.get("updatedAt")),
            "kind": kind,
            "raw": {
                "source": "pluggy_api",
                "item_id": item_id,
                "account": account,
                "transaction": transaction,
            },
        }

    @staticmethod
    def _account_record(item_id: str, account: dict[str, Any]) -> dict[str, Any]:
        bank_data = account.get("bankData")
        institution = account.get("institution")
        if not institution and isinstance(bank_data, dict):
            institution = bank_data.get("name")
        return {
            "account_id": str(account.get("id") or account.get("accountId") or ""),
            "source": "pluggy_api",
            "item_id": item_id,
            "institution": institution,
            "type": account.get("type"),
            "subtype": account.get("subtype"),
            "number": account.get("number"),
            "api_name": account.get("name"),
            "marketing_name": account.get("marketingName"),
            "currency": account.get("currencyCode"),
            "raw": account,
        }

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        api_key: str | None = None,
    ) -> dict[str, Any]:
        api_root = self.config.api_url.strip()
        parsed_root = urlsplit(api_root)
        if (
            not _is_allowed_pluggy_url(api_root)
            or parsed_root.path not in {"", "/"}
            or parsed_root.query
            or parsed_root.fragment
        ):
            raise PluggyApiError("A URL base da API Pluggy não está na allowlist HTTPS")
        url = f"https://{_PLUGGY_API_HOST}/{path.lstrip('/')}"
        if params:
            url = f"{url}?{urlencode(params, doseq=True)}"
        headers = {"Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if api_key:
            headers["X-API-KEY"] = api_key
        request = Request(url, data=data, headers=headers, method=method)
        for attempt in range(_REQUEST_MAX_ATTEMPTS):
            try:
                with _open_url(request, timeout=_REQUEST_TIMEOUT_SECONDS) as response:
                    payload = json.load(response)
                break
            except HTTPError as exc:
                delay = self._retry_delay(exc, attempt)
                if delay is None:
                    detail = self._error_detail(exc)
                    raise PluggyApiError(
                        f"Pluggy API respondeu HTTP {exc.code}: {detail}"
                    ) from exc
                exc.close()
                time.sleep(delay)
            except URLError as exc:
                if attempt + 1 >= _REQUEST_MAX_ATTEMPTS:
                    raise PluggyApiError(
                        f"Não foi possível acessar a API do Pluggy: {exc.reason}"
                    ) from exc
                time.sleep(self._retry_delay(None, attempt))
            except TimeoutError as exc:
                if attempt + 1 >= _REQUEST_MAX_ATTEMPTS:
                    raise PluggyApiError(
                        "A API do Pluggy demorou mais que o limite configurado"
                    ) from exc
                time.sleep(self._retry_delay(None, attempt))
        if not isinstance(payload, dict):
            raise PluggyApiError("A API do Pluggy retornou um formato inesperado")
        return payload

    @staticmethod
    def _retry_delay(error: HTTPError | None, attempt: int) -> float | None:
        if attempt + 1 >= _REQUEST_MAX_ATTEMPTS:
            return None
        backoff = min(
            _REQUEST_RETRY_BASE_SECONDS * (2**attempt),
            _REQUEST_RETRY_MAX_SECONDS,
        )
        if error is None:
            return backoff
        if error.code not in _RETRYABLE_HTTP_STATUSES:
            return None

        retry_after = error.headers.get("Retry-After") if error.headers else None
        if not retry_after:
            return backoff
        try:
            delay = float(retry_after)
        except ValueError:
            try:
                retry_at = parsedate_to_datetime(retry_after)
            except (TypeError, ValueError, OverflowError):
                return backoff
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=UTC)
            delay = (retry_at - datetime.now(UTC)).total_seconds()
        if delay > _REQUEST_RETRY_AFTER_MAX_SECONDS:
            return None
        return max(0.0, delay)

    @staticmethod
    def _error_detail(error: HTTPError) -> str:
        try:
            payload = json.load(error)
            if isinstance(payload, dict):
                return str(payload.get("message") or payload.get("error") or "erro não especificado")
        except (json.JSONDecodeError, OSError):
            pass
        return "erro não especificado"

    @staticmethod
    def _results(payload: dict[str, Any]) -> list[dict[str, Any]]:
        results = payload.get("results", payload.get("data", []))
        if isinstance(results, list):
            return [item for item in results if isinstance(item, dict)]
        return []

    @staticmethod
    def _next_params(next_cursor: str, account_id: str) -> dict[str, Any]:
        parsed = urlsplit(next_cursor)
        query = parse_qs(parsed.query if parsed.query else parsed.path.lstrip("?"))
        params = {key: values[-1] for key, values in query.items() if values}
        params.setdefault("accountId", account_id)
        return params

    @staticmethod
    def _date_value(value: Any) -> str | None:
        timestamp = PluggyApiConnector._timestamp_value(value)
        return timestamp[:10] if timestamp else None

    @staticmethod
    def _timestamp_value(value: Any) -> str | None:
        if not value:
            return None
        text = str(value).strip()
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if parsed.tzinfo is not None:
                parsed = parsed.astimezone(LOCAL_TIMEZONE)
            return parsed.isoformat(timespec="seconds")
        except ValueError:
            try:
                return date.fromisoformat(text).isoformat()
            except ValueError:
                return None
