from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import DecimalException
from typing import Any
from urllib.parse import urldefrag, urljoin, urlparse

from financial_interpreter.modules.finance.normalization import parse_date, parse_money

_ROUTE_HINT = re.compile(
    r"cash|credit|card|cart[aã]o|trans|moviment|invest|saldo|conta|fatura",
    re.I,
)
_DATE_HINT = re.compile(r"data|date|lan[cç]amento|compra|transa[cç][aã]o", re.I)
_DESCRIPTION_HINT = re.compile(
    r"descri[cç][aã]o|description|estabelecimento|merchant|hist[oó]rico|nome|detalhe",
    re.I,
)
_AMOUNT_HINT = re.compile(r"valor|amount|total|pre[cç]o|price", re.I)
_CREDIT_HINT = re.compile(r"cr[eé]dito|entrada|recebid|dep[oó]sito|estorno", re.I)
_DEBIT_HINT = re.compile(r"d[eé]bito|sa[ií]da|compra|pagamento|despesa", re.I)
_NEXT_HINT = re.compile(r"pr[oó]xim|next|carregar mais|load more|mais", re.I)


@dataclass(frozen=True)
class ParsedTable:
    headers: list[str]
    rows: list[list[str]]


class MeuPluggyPageCollector:
    """Coleta dados apresentados nas páginas autenticadas do Meu Pluggy.

    O coletor lê somente o DOM que o próprio navegador renderizou. Não acessa
    cookies, localStorage, cabeçalhos de autenticação ou endpoints privados.
    """

    max_routes = 12
    max_pages_per_route = 50
    max_cash_months = 36

    async def collect(self, page: Any) -> list[dict[str, Any]]:
        await self._wait_for_navigation(page)
        routes = await self._discover_routes(page)
        records: list[dict[str, Any]] = []
        seen: set[str] = set()

        for route in routes[: self.max_routes]:
            await page.goto(route, wait_until="domcontentloaded", timeout=30_000)
            await page.wait_for_timeout(2_000)
            await self._ensure_values_visible(page)
            if urlparse(route).path.rstrip("/") == "/cash":
                await self._wait_for_cash_view(page)
                await self._collect_cash(page, route, records, seen)
                continue
            for _ in range(self.max_pages_per_route):
                tables = await self._read_tables(page)
                for table in tables:
                    for record in self._records_from_table(table, route):
                        key = record["external_id"]
                        if key not in seen:
                            seen.add(key)
                            records.append(record)
                if not await self._next_page(page):
                    break

        return records

    async def _wait_for_navigation(self, page: Any) -> None:
        links = page.locator("a[href]")
        try:
            await links.first.wait_for(state="visible", timeout=10_000)
        except Exception:
            await page.wait_for_timeout(1_000)

    async def _collect_cash(
        self,
        page: Any,
        route: str,
        records: list[dict[str, Any]],
        seen: set[str],
    ) -> None:
        await self._wait_for_cash_view(page)
        for _ in range(self.max_cash_months):
            for record in await self._cash_records_on_page(page, route):
                key = record["external_id"]
                if key not in seen:
                    seen.add(key)
                    records.append(record)
            previous = page.locator("button:has(svg.lucide-chevron-left)")
            if await previous.count() == 0 or not await previous.first.is_enabled():
                break
            await previous.first.click()
            await self._wait_for_cash_view(page)

    async def _cash_records_on_page(self, page: Any, route: str) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        month_label = await self._cash_month_label(page)
        items = page.locator("p.truncate")
        for index in range(await items.count()):
            item = items.nth(index)
            row = item.locator("xpath=../../..")
            description = " ".join((await item.inner_text()).split())
            amount_nodes = row.locator(":scope > span")
            if not description or await amount_nodes.count() == 0:
                continue
            amount_text = " ".join((await amount_nodes.last.inner_text()).split())
            meta = row.locator("p.truncate + div span")
            meta_values = [" ".join(value.split()) for value in await meta.all_inner_texts()]
            date_text = await self._cash_group_date_text(row, month_label)
            occurred_on = self._parse_pluggy_date(date_text)
            if occurred_on is None:
                continue
            try:
                parsed_amount = parse_money(amount_text)
            except (DecimalException, TypeError, ValueError):
                continue
            if parsed_amount == 0:
                continue
            institution = meta_values[0] if meta_values else "meu-pluggy"
            if await row.locator("svg.lucide-arrow-up-right").count() > 0:
                direction = "debit"
            elif await row.locator("svg.lucide-arrow-down-right").count() > 0:
                direction = "credit"
            else:
                direction = "credit" if parsed_amount >= 0 else "debit"
            fingerprint = hashlib.sha256(
                f"{route}|{occurred_on.isoformat()}|{description}|{amount_text}|{institution}".encode()
            ).hexdigest()
            records.append(
                {
                    "external_id": f"meu-pluggy:{fingerprint}",
                    "account_id": institution,
                    "date": occurred_on.isoformat(),
                    "description": description,
                    "amount": str(abs(parsed_amount)),
                    "direction": direction,
                    "currency": "BRL",
                    "kind": "cash",
                    "raw": {"source_url": route, "institution": institution, "date_text": date_text},
                }
            )
        return records

    async def _cash_month_label(self, page: Any) -> str:
        label = page.locator("button:has(svg.lucide-chevron-left) + span")
        if await label.count() == 0:
            return ""
        return " ".join((await label.first.inner_text()).split())

    async def _cash_group_date_text(self, row: Any, month_label: str) -> str:
        group = row.locator("xpath=..").locator(":scope > div").first
        header_values = [" ".join(value.split()) for value in await group.locator("span").all_inner_texts()]
        if header_values and month_label:
            return f"{header_values[0]} {month_label}"
        return ""

    async def _ensure_values_visible(self, page: Any) -> None:
        show_values = page.get_by_role("button", name=re.compile(r"mostrar valores|show values", re.I))
        if await show_values.count() > 0 and await show_values.first.is_visible():
            await show_values.first.click()
            await page.wait_for_timeout(300)

    async def _wait_for_cash_view(self, page: Any) -> None:
        ready = page.locator("button:has(svg.lucide-chevron-left) + span")
        try:
            await ready.first.wait_for(state="visible", timeout=10_000)
        except Exception:
            await page.wait_for_timeout(1_000)

    @staticmethod
    def _parse_pluggy_date(value: str) -> date | None:
        text = " ".join(value.strip().lower().split())
        if not text:
            return None
        today = date.today()
        if text in {"hoje", "today"}:
            return today
        if text in {"ontem", "yesterday"}:
            return today.fromordinal(today.toordinal() - 1)
        try:
            return parse_date(text)
        except ValueError:
            pass

        months = {
            "jan": 1, "janeiro": 1, "fev": 2, "fevereiro": 2, "mar": 3, "março": 3,
            "abr": 4, "abril": 4, "mai": 5, "maio": 5, "jun": 6, "junho": 6,
            "jul": 7, "julho": 7, "ago": 8, "agosto": 8, "set": 9, "setembro": 9,
            "out": 10, "outubro": 10, "nov": 11, "novembro": 11, "dez": 12, "dezembro": 12,
        }
        match = re.search(
            r"(?P<day>\d{1,2})(?:\s+de)?\s+(?P<month>[a-zç]+)\.?"
            r"(?:\s+de|,)?\s*(?P<year>\d{4})?",
            text,
        )
        if not match:
            return None
        month = months.get(match.group("month"))
        if month is None:
            return None
        year = int(match.group("year") or today.year)
        try:
            return datetime(year, month, int(match.group("day"))).date()
        except ValueError:
            return None

    async def _discover_routes(self, page: Any) -> list[str]:
        current = urldefrag(page.url)[0]
        parsed_current = urlparse(current)
        hrefs = await page.locator("a[href]").evaluate_all(
            "elements => elements.map(element => ({href: element.href, text: element.innerText || ''}))"
        )
        candidates = [current]
        for item in hrefs:
            href = urldefrag(urljoin(current, str(item.get("href") or "")))[0]
            parsed = urlparse(href)
            label = f"{item.get('text', '')} {parsed.path}"
            if parsed.netloc != parsed_current.netloc:
                continue
            if href != current and _ROUTE_HINT.search(label):
                candidates.append(href)
        return list(dict.fromkeys(candidates))

    async def _read_tables(self, page: Any) -> list[ParsedTable]:
        tables: list[ParsedTable] = []
        locator = page.locator("table")
        for index in range(await locator.count()):
            table = locator.nth(index)
            rows = await table.locator("tr").all()
            values = [
                [cell.strip() for cell in await row.locator("th, td").all_inner_texts()]
                for row in rows
            ]
            values = [row for row in values if any(row)]
            if len(values) >= 2:
                tables.append(self._split_header(values))

        if tables:
            return tables

        role_rows = page.locator("[role='row']")
        values = [
            [cell.strip() for cell in await role_rows.nth(index).locator("[role='cell'], [role='gridcell'], [role='columnheader']").all_inner_texts()]
            for index in range(await role_rows.count())
        ]
        values = [row for row in values if any(row)]
        return [self._split_header(values)] if len(values) >= 2 else []

    @staticmethod
    def _split_header(values: list[list[str]]) -> ParsedTable:
        first = values[0]
        header_like = any(
            _DATE_HINT.search(cell) or _DESCRIPTION_HINT.search(cell) or _AMOUNT_HINT.search(cell)
            for cell in first
        )
        return ParsedTable(first if header_like else [], values[1:] if header_like else values)

    def _records_from_table(self, table: ParsedTable, route: str) -> list[dict[str, Any]]:
        date_index = self._find_index(table.headers, _DATE_HINT)
        description_index = self._find_index(table.headers, _DESCRIPTION_HINT)
        amount_index = self._find_index(table.headers, _AMOUNT_HINT)
        records: list[dict[str, Any]] = []
        for row_index, row in enumerate(table.rows):
            if not row:
                continue
            date_value = self._value_at(row, date_index) or self._first_date(row)
            amount_value = self._value_at(row, amount_index) or self._last_amount(row)
            description = self._value_at(row, description_index)
            if not description:
                description = self._first_description(row, date_value, amount_value)
            if not date_value or not amount_value or not description:
                continue
            try:
                occurred_on = parse_date(date_value)
                parsed_amount = parse_money(amount_value)
            except (TypeError, ValueError):
                continue
            if parsed_amount == 0:
                continue
            row_text = " ".join(row)
            route_kind = self._kind_for_route(route)
            direction = self._direction(row_text, route_kind, parsed_amount)
            fingerprint = hashlib.sha256(
                f"{route}|{occurred_on.isoformat()}|{description}|{amount_value}|{row_text}".encode()
            ).hexdigest()
            records.append(
                {
                    "external_id": f"meu-pluggy:{fingerprint}",
                    "account_id": self._account_id(route),
                    "date": occurred_on.isoformat(),
                    "description": description,
                    "amount": str(abs(parsed_amount)),
                    "direction": direction,
                    "currency": "BRL",
                    "kind": route_kind,
                    "raw": {"source_url": route, "headers": table.headers, "cells": row},
                }
            )
        return records

    @staticmethod
    def _find_index(headers: list[str], pattern: re.Pattern[str]) -> int | None:
        for index, header in enumerate(headers):
            if pattern.search(header):
                return index
        return None

    @staticmethod
    def _value_at(row: list[str], index: int | None) -> str | None:
        return row[index] if index is not None and index < len(row) and row[index] else None

    @staticmethod
    def _first_date(row: list[str]) -> str | None:
        for value in row:
            try:
                parse_date(value)
                return value
            except (TypeError, ValueError):
                continue
        return None

    @staticmethod
    def _last_amount(row: list[str]) -> str | None:
        for value in reversed(row):
            try:
                parsed = parse_money(value)
            except (TypeError, ValueError):
                continue
            if parsed != 0:
                return value
        return None

    @staticmethod
    def _first_description(row: list[str], date_value: str | None, amount_value: str | None) -> str | None:
        for value in row:
            if value not in {date_value, amount_value} and not _DATE_HINT.fullmatch(value):
                if re.search(r"[A-Za-zÀ-ÿ]", value):
                    return value
        return None

    @staticmethod
    def _kind_for_route(route: str) -> str:
        route_text = route.lower()
        if re.search(r"invest", route_text):
            return "investment"
        if re.search(r"card|cart[aã]o|credit|fatura", route_text):
            return "card"
        if re.search(r"cash|conta|trans|moviment", route_text):
            return "cash"
        return "unknown"

    @staticmethod
    def _direction(row_text: str, route_kind: str, amount: Any) -> str:
        if _CREDIT_HINT.search(row_text):
            return "credit"
        if _DEBIT_HINT.search(row_text) or route_kind == "card":
            return "debit"
        return "credit" if parse_money(amount) >= 0 else "debit"

    @staticmethod
    def _account_id(route: str) -> str:
        path = urlparse(route).path.strip("/").replace("/", ":")
        return path or "meu-pluggy"

    async def _next_page(self, page: Any) -> bool:
        buttons = page.get_by_role("button", name=_NEXT_HINT)
        for index in range(await buttons.count()):
            button = buttons.nth(index)
            if await button.is_enabled() and await button.is_visible():
                before = (await page.locator("body").inner_text())[:3000]
                await button.click()
                await page.wait_for_timeout(700)
                after = (await page.locator("body").inner_text())[:3000]
                return before != after
        return False
