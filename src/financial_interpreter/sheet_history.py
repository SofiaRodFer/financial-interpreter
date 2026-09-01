"""Leitura idempotente do histórico mensal agregado da planilha financeira.

As células da planilha podem conter expressões como ``=243+21,7``. O módulo
deliberadamente não usa ``eval``: ele aceita somente aritmética literal e
preserva fórmulas com referências/funções para revisão manual.
"""

from __future__ import annotations

import json
import re
import zipfile
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, ClassVar
from xml.etree import ElementTree as ET


class FormulaParseError(ValueError):
    pass


@dataclass(frozen=True)
class FormulaComponent:
    amount: Decimal
    index: int


@dataclass(frozen=True)
class HistoricalEntry:
    source_document_id: str
    source_sheet_id: str
    source_sheet_name: str
    source_cell: str
    period: str
    date_precision: str
    expense_category: str
    transaction_category: str
    transaction_subcategory: str
    component_index: int
    amount: Decimal
    formula: str | None
    effective_cell_value: Decimal
    parse_status: str = "parsed"

    @property
    def fingerprint(self) -> str:
        return ":".join(
            (
                self.source_document_id,
                self.source_sheet_id,
                self.source_cell,
                str(self.component_index),
            )
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "source_document_id": self.source_document_id,
            "source_sheet_id": self.source_sheet_id,
            "source_sheet_name": self.source_sheet_name,
            "source_cell": self.source_cell,
            "period": self.period,
            "date_precision": self.date_precision,
            "expense_category": self.expense_category,
            "transaction_category": self.transaction_category,
            "transaction_subcategory": self.transaction_subcategory,
            "component_index": self.component_index,
            "amount": str(self.amount),
            "formula": self.formula,
            "effective_cell_value": str(self.effective_cell_value),
            "parse_status": self.parse_status,
            "fingerprint": self.fingerprint,
        }


@dataclass(frozen=True)
class ParseIssue:
    source_cell: str
    formula: str | None
    message: str
    effective_cell_value: Decimal | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "source_cell": self.source_cell,
            "formula": self.formula,
            "message": self.message,
            "effective_cell_value": (
                str(self.effective_cell_value) if self.effective_cell_value is not None else None
            ),
        }


@dataclass(frozen=True)
class HistoryParseResult:
    entries: tuple[HistoricalEntry, ...]
    issues: tuple[ParseIssue, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "entries": [entry.as_dict() for entry in self.entries],
            "issues": [issue.as_dict() for issue in self.issues],
            "summary": {
                "entries": len(self.entries),
                "issues": len(self.issues),
            },
        }


@dataclass(frozen=True)
class WorksheetGrid:
    name: str
    values: list[list[Any]]
    formulas: list[list[str | None]]
    sheet_id: str = ""


_TOKEN_RE = re.compile(r"\s*(?:(\d+(?:[.,]\d+)*)|([+\-*/()]))")
_MONTHS = {
    "janeiro": "01",
    "fevereiro": "02",
    "março": "03",
    "marco": "03",
    "abril": "04",
    "maio": "05",
    "junho": "06",
    "julho": "07",
    "agosto": "08",
    "setembro": "09",
    "outubro": "10",
    "novembro": "11",
    "dezembro": "12",
}
_EXPENSE_ALIASES = {
    "fixas": "Despesas fixas",
    "variaveis": "Despesas variáveis",
    "variáveis": "Despesas variáveis",
    "extras": "Despesas extras",
    "adicionais": "Despesas adicionais",
}
_SUMMARY_RE = re.compile(
    r"^(?:total|%|sobre receita|economia|saldo|receita|investimentos|despesas|balan[cç]o)",
    re.IGNORECASE,
)


def _decimal_number(text: str) -> Decimal:
    text = text.strip()
    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        text = text.replace(",", ".")
    elif text.count(".") > 1:
        text = text.replace(".", "")
    try:
        return Decimal(text)
    except InvalidOperation as exc:
        raise FormulaParseError(f"Número inválido: {text!r}") from exc


class _ExpressionParser:
    def __init__(self, expression: str) -> None:
        self.expression = expression
        self.tokens: list[tuple[str, str]] = []
        position = 0
        while position < len(expression):
            match = _TOKEN_RE.match(expression, position)
            if not match:
                raise FormulaParseError("A fórmula contém referência, função ou símbolo não suportado")
            number, operator = match.groups()
            self.tokens.append(("number", number) if number else (operator, operator))
            position = match.end()
        self.position = 0

    def parse(self) -> tuple[str, Any]:
        result = self._additive()
        if self.position != len(self.tokens):
            raise FormulaParseError("Tokens extras ao final da fórmula")
        return result

    def _additive(self) -> tuple[str, Any]:
        result = self._multiplicative()
        while self._peek("+") or self._peek("-"):
            operator = self._consume()[0]
            result = (operator, result, self._multiplicative())
        return result

    def _multiplicative(self) -> tuple[str, Any]:
        result = self._unary()
        while self._peek("*") or self._peek("/"):
            operator = self._consume()[0]
            result = (operator, result, self._unary())
        return result

    def _unary(self) -> tuple[str, Any]:
        if self._peek("+") or self._peek("-"):
            operator = self._consume()[0]
            return ("unary", operator, self._unary())
        if self._peek("("):
            self._consume()
            result = self._additive()
            if not self._peek(")"):
                raise FormulaParseError("Parêntese não fechado")
            self._consume()
            return result
        if self.position >= len(self.tokens) or self.tokens[self.position][0] != "number":
            raise FormulaParseError("Era esperado um número")
        return ("number", _decimal_number(self._consume()[1]))

    def _peek(self, token: str) -> bool:
        return self.position < len(self.tokens) and self.tokens[self.position][0] == token

    def _consume(self) -> tuple[str, str]:
        token = self.tokens[self.position]
        self.position += 1
        return token


def _evaluate(node: tuple[str, Any]) -> Decimal:
    operator = node[0]
    if operator == "number":
        return node[1]
    if operator == "unary":
        value = _evaluate(node[2])
        return -value if node[1] == "-" else value
    left = _evaluate(node[1])
    right = _evaluate(node[2])
    if operator == "+":
        return left + right
    if operator == "-":
        return left - right
    if operator == "*":
        return left * right
    if right == 0:
        raise FormulaParseError("Divisão por zero")
    return left / right


def _components(node: tuple[str, Any], sign: Decimal = Decimal(1)) -> list[Decimal]:
    operator = node[0]
    if operator == "+":
        return _components(node[1], sign) + _components(node[2], sign)
    if operator == "-":
        return _components(node[1], sign) + _components(node[2], -sign)
    if operator == "unary" and node[1] in {"+", "-"}:
        return _components(node[2], sign if node[1] == "+" else -sign)
    return [sign * _evaluate(node)]


def parse_formula_components(formula: str) -> tuple[Decimal, ...]:
    if not isinstance(formula, str) or not formula.strip().startswith("="):
        raise FormulaParseError("O conteúdo não é uma fórmula")
    expression = formula.strip()[1:]
    if not expression:
        raise FormulaParseError("Fórmula vazia")
    return tuple(_components(_ExpressionParser(expression).parse()))


def _cell_number(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation:
        try:
            return _decimal_number(str(value))
        except FormulaParseError:
            return None


def _canonical_expense(value: str) -> str:
    first_line = value.strip().splitlines()[0].strip()
    normalized = first_line.lower()
    if normalized in _EXPENSE_ALIASES:
        return _EXPENSE_ALIASES[normalized]
    for alias, canonical in _EXPENSE_ALIASES.items():
        if alias in normalized:
            return canonical
    return first_line


def _period(year: int, month: Any) -> str | None:
    text = str(month or "").strip().lower()
    number = _MONTHS.get(text)
    return f"{year:04d}-{number}" if number else None


def parse_grid(
    grid: WorksheetGrid,
    *,
    source_document_id: str,
    year: int,
    expense_column: int = 1,
    transaction_column: int = 2,
    subcategory_column: int = 3,
    first_month_column: int = 4,
) -> HistoryParseResult:
    values = grid.values
    formulas = grid.formulas
    if not values:
        return HistoryParseResult((), ())
    months = values[0]
    entries: list[HistoricalEntry] = []
    issues: list[ParseIssue] = []
    current_expense = ""
    current_transaction = ""
    for row_index, row in enumerate(values):
        expense_value = str(row[expense_column] or "").strip() if len(row) > expense_column else ""
        transaction_value = str(row[transaction_column] or "").strip() if len(row) > transaction_column else ""
        subcategory = str(row[subcategory_column] or "").strip() if len(row) > subcategory_column else ""
        if expense_value:
            current_expense = _canonical_expense(expense_value)
        if transaction_value and not _SUMMARY_RE.match(transaction_value):
            current_transaction = transaction_value
        if not current_expense or not current_transaction or not subcategory:
            continue
        if _SUMMARY_RE.match(subcategory):
            continue
        for column_index in range(first_month_column, len(row)):
            value = row[column_index] if column_index < len(row) else None
            formula = formulas[row_index][column_index] if row_index < len(formulas) and column_index < len(formulas[row_index]) else None
            effective = _cell_number(value)
            if effective is None or effective == 0:
                continue
            period = _period(year, months[column_index] if column_index < len(months) else None)
            if period is None:
                continue
            cell = f"{_column_name(column_index + 1)}{row_index + 1}"
            try:
                components = (
                    parse_formula_components(formula)
                    if formula
                    else (effective,)
                )
                if abs(sum(components, Decimal(0)) - effective) > Decimal("0.01"):
                    raise FormulaParseError("A soma dos componentes não confere com o valor efetivo")
            except FormulaParseError as exc:
                issues.append(ParseIssue(cell, formula, str(exc), effective))
                continue
            for component_index, amount in enumerate(components):
                entries.append(
                    HistoricalEntry(
                        source_document_id=source_document_id,
                        source_sheet_id=grid.sheet_id or grid.name,
                        source_sheet_name=grid.name,
                        source_cell=cell,
                        period=period,
                        date_precision="month",
                        expense_category=current_expense,
                        transaction_category=current_transaction,
                        transaction_subcategory=subcategory,
                        component_index=component_index,
                        amount=amount,
                        formula=formula,
                        effective_cell_value=effective,
                    )
                )
    return HistoryParseResult(tuple(entries), tuple(issues))


def _column_name(number: int) -> str:
    result = ""
    while number:
        number, remainder = divmod(number - 1, 26)
        result = chr(65 + remainder) + result
    return result


class XlsxHistoryReader:
    """Leitor mínimo de XLSX voltado a fórmulas e valores de células."""

    _NS: ClassVar[dict[str, str]] = {
        "main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
        "rel": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
        "pkg": "http://schemas.openxmlformats.org/package/2006/relationships",
    }

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def worksheets(self) -> list[WorksheetGrid]:
        with zipfile.ZipFile(self.path) as archive:
            shared_strings = self._shared_strings(archive)
            workbook = ET.fromstring(archive.read("xl/workbook.xml"))
            relationships = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
            targets = {
                relationship.attrib["Id"]: relationship.attrib["Target"]
                for relationship in relationships.findall("pkg:Relationship", self._NS)
            }
            result: list[WorksheetGrid] = []
            for sheet in workbook.findall("main:sheets/main:sheet", self._NS):
                relationship_id = sheet.attrib.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")
                target = targets.get(relationship_id or "")
                if not target:
                    continue
                target = target.lstrip("/")
                if not target.startswith("xl/"):
                    target = f"xl/{target}"
                result.append(self._worksheet(archive, target, sheet.attrib["name"], shared_strings))
            return result

    @staticmethod
    def _shared_strings(archive: zipfile.ZipFile) -> list[str]:
        try:
            root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
        except KeyError:
            return []
        values: list[str] = []
        for item in root.findall("{*}si"):
            values.append("".join(text.text or "" for text in item.findall(".//{*}t")))
        return values

    def _worksheet(self, archive: zipfile.ZipFile, target: str, name: str, shared: list[str]) -> WorksheetGrid:
        root = ET.fromstring(archive.read(target))
        cells: dict[tuple[int, int], tuple[Any, str | None]] = {}
        max_row = 0
        max_column = 0
        for cell in root.findall(".//{*}c"):
            reference = cell.attrib.get("r", "")
            row_number, column_number = _split_cell(reference)
            if not row_number:
                continue
            formula_element = cell.find("{*}f")
            formula = f"={formula_element.text}" if formula_element is not None and formula_element.text else None
            value_element = cell.find("{*}v")
            raw_value = value_element.text if value_element is not None else None
            if cell.attrib.get("t") == "s" and raw_value is not None:
                value: Any = shared[int(raw_value)]
            elif cell.attrib.get("t") == "b":
                value = raw_value == "1"
            else:
                value = raw_value
            cells[(row_number - 1, column_number - 1)] = (value, formula)
            max_row = max(max_row, row_number)
            max_column = max(max_column, column_number)
        values = [[None for _ in range(max_column)] for _ in range(max_row)]
        formulas = [[None for _ in range(max_column)] for _ in range(max_row)]
        for (row, column), (value, formula) in cells.items():
            values[row][column] = value
            formulas[row][column] = formula
        return WorksheetGrid(name=name, values=values, formulas=formulas, sheet_id=name)


def _split_cell(reference: str) -> tuple[int, int]:
    match = re.fullmatch(r"([A-Z]+)(\d+)", reference.upper())
    if not match:
        return 0, 0
    column = 0
    for character in match.group(1):
        column = column * 26 + ord(character) - 64
    return int(match.group(2)), column


def parse_xlsx(path: str | Path, *, sheet_name: str, year: int, source_document_id: str | None = None) -> HistoryParseResult:
    source_id = source_document_id or str(Path(path).resolve())
    worksheets = XlsxHistoryReader(path).worksheets()
    try:
        worksheet = next(sheet for sheet in worksheets if sheet.name == sheet_name)
    except StopIteration as exc:
        raise ValueError(f"A aba {sheet_name!r} não foi encontrada no arquivo") from exc
    return parse_grid(worksheet, source_document_id=source_id, year=year)


def dumps_result(result: HistoryParseResult) -> str:
    return json.dumps(result.as_dict(), ensure_ascii=False, indent=2)
