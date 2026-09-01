from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen

from ..normalization import LOCAL_TIMEZONE


class PluggyApiError(RuntimeError):
    """Erro de comunicação ou resposta inválida da API oficial do Pluggy."""


@dataclass(frozen=True)
class PluggyApiConfig:
    api_url: str
    client_id: str
    client_secret: str
    item_ids: tuple[str, ...]
    page_size: int = 500


@dataclass(frozen=True)
class PluggyApiSyncResult:
    status: str
    records: list[dict[str, Any]]
    message: str = ""


class PluggyApiConnector:
    """Coleta contas e transações usando a API oficial do Pluggy."""

    def __init__(self, config: PluggyApiConfig) -> None:
        self.config = config

    async def sync(self) -> PluggyApiSyncResult:
        records = await asyncio.to_thread(self._collect)
        if not records:
            raise PluggyApiError("A API do Pluggy não retornou transações")
        return PluggyApiSyncResult(status="synchronized", records=records)

    def _collect(self) -> list[dict[str, Any]]:
        api_key = self._authenticate()
        records: list[dict[str, Any]] = []
        for item_id in self.config.item_ids:
            accounts = self._list_accounts(api_key, item_id)
            for account in accounts:
                records.extend(self._list_transactions(api_key, item_id, account))
        return records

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
        params: dict[str, Any] = {
            "accountId": account_id,
        }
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
                record = self._transaction_record(transaction, item_id, account, account_type)
                if record:
                    records.append(record)
            next_cursor = payload.get("next")
            if not next_cursor:
                break
            next_cursor = str(next_cursor)
            if next_cursor in seen_cursors:
                raise PluggyApiError("A paginação de transações do Pluggy entrou em loop")
            seen_cursors.add(next_cursor)
            params = self._next_params(next_cursor, account_id)
        return records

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
            "category": transaction.get("category"),
            "kind": kind,
            "raw": {
                "source": "pluggy_api",
                "item_id": item_id,
                "account": {"id": account.get("id"), "type": account_type},
                "transaction": transaction,
            },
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
        url = f"{self.config.api_url.rstrip('/')}/{path.lstrip('/')}"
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
        try:
            with urlopen(request, timeout=60) as response:
                payload = json.load(response)
        except HTTPError as exc:
            detail = self._error_detail(exc)
            raise PluggyApiError(f"Pluggy API respondeu HTTP {exc.code}: {detail}") from exc
        except URLError as exc:
            raise PluggyApiError(f"Não foi possível acessar a API do Pluggy: {exc.reason}") from exc
        except TimeoutError as exc:
            raise PluggyApiError("A API do Pluggy demorou mais que o limite configurado") from exc
        if not isinstance(payload, dict):
            raise PluggyApiError("A API do Pluggy retornou um formato inesperado")
        return payload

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
