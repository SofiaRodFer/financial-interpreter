"""Sugestões locais de classificação baseadas no histórico da própria usuária."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from math import log1p
from typing import Any

from financial_interpreter.modules.finance.domain import (
    Transaction,
    normalize_description,
)

CategoryPath = tuple[str, str, str]


@dataclass(frozen=True)
class _Seed:
    terms: tuple[str, ...]
    path: CategoryPath
    reason: str


_IGNORED_TOKENS = {
    "COMPRA", "DEBITO", "CREDITO", "PAGAMENTO", "PAGTO", "PIX", "RECEBIDO",
    "RECEBIDA", "ENVIADO", "ENVIADA", "TRANSFERENCIA", "COM", "SALDO", "BRASIL",
}

_SEEDS = (
    _Seed(("GROCERIES", "SUPERMERC", "MERCADO", "HIPERMERC"), ("Despesas variáveis", "Alimentação", "Supermercado"), "mercado ou categoria Groceries"),
    _Seed(("PADARIA", "PANIFIC"), ("Despesas variáveis", "Alimentação", "Padaria"), "padaria identificada"),
    _Seed(("IFOOD", "DELIVERY", "RAPPI"), ("Despesas adicionais", "Lazer", "Delivery"), "serviço de delivery identificado"),
    _Seed(("EATING OUT", "RESTAUR", "BAR ", "LANCHONETE"), ("Despesas adicionais", "Lazer", "Restaurante/bares"), "restaurante ou bar identificado"),
    _Seed(("UBER", "99APP", "99 POP", "RIDE HAILING"), ("Despesas variáveis", "Transporte", "Transporte por app"), "transporte por aplicativo identificado"),
    _Seed(("POSTO", "COMBUST", "FUEL", "GAS STATION"), ("Despesas variáveis", "Transporte", "Combustível"), "combustível identificado"),
    _Seed(("FARMAC", "DROGA", "PHARMACY", "MEDICAMENTO"), ("Despesas variáveis", "Saúde", "Medicamentos"), "farmácia ou medicamento identificado"),
    _Seed(("PET", "VETERIN", "DOG", "CACHORRO"), ("Despesas variáveis", "Habitação", "Cachorro"), "despesa com cachorro identificada"),
    _Seed(("ACADEMIA", "PILATES", "GYM"), ("Despesas variáveis", "Cuidados pessoais", "Academia/pilates"), "academia ou pilates identificado"),
    _Seed(("SALAO", "BEAUTY", "CABELO", "MANICURE"), ("Despesas variáveis", "Cuidados pessoais", "Salão"), "cuidado pessoal identificado"),
    _Seed(("CELESC", "ENERGIA", "ELETRIC"), ("Despesas variáveis", "Habitação", "Luz"), "energia elétrica identificada"),
    _Seed(("CASAN", "SANEAMENTO", "AGUA"), ("Despesas variáveis", "Habitação", "Água"), "água ou saneamento identificado"),
    _Seed(("NETFLIX", "SPOTIFY", "YOUTUBE PREMIUM", "DIGITAL SERVICES", "SUBSCRIPTION"), ("Despesas variáveis", "Habitação", "Outras assinaturas"), "assinatura digital identificada"),
    _Seed(("CLARO", "VIVO", "TIM ", "TELEFONE", "CELULAR"), ("Despesas variáveis", "Habitação", "Telefone celular"), "telefonia identificada"),
    _Seed(("INTERNET", "BANDA LARGA"), ("Despesas variáveis", "Habitação", "Internet"), "internet identificada"),
    _Seed(("CONDOMINIO",), ("Despesas fixas", "Habitação", "Condomínio"), "condomínio identificado"),
    _Seed(("ALUGUEL", "LANDLORD"), ("Despesas fixas", "Habitação", "Aluguel"), "aluguel identificado"),
    _Seed(("IPVA",), ("Despesas fixas", "Impostos", "IPVA"), "IPVA identificado"),
    _Seed(("IPTU",), ("Despesas fixas", "Impostos", "IPTU"), "IPTU identificado"),
    _Seed(("FACULDADE", "UNIVERSIDADE"), ("Despesas fixas", "Educação", "Faculdade"), "faculdade identificada"),
    _Seed(("DENTISTA", "ODONTO"), ("Despesas extras", "Saúde", "Dentista"), "atendimento odontológico identificado"),
    _Seed(("CINEMA", "TEATRO"), ("Despesas adicionais", "Lazer", "Cinema/teatro/outros"), "cinema ou teatro identificado"),
    _Seed(("ROUPA", "CLOTHING", "VESTUARIO"), ("Despesas adicionais", "Vestuário", "Roupas"), "vestuário identificado"),
    _Seed(("CALCADO", "SAPATO", "SHOES"), ("Despesas adicionais", "Vestuário", "Calçados"), "calçado identificado"),
)


def _path(transaction: Transaction) -> CategoryPath | None:
    if not (
        transaction.expense_category
        and transaction.transaction_category
        and transaction.transaction_subcategory
        and transaction.classification_origin in {"manual", "rule"}
    ):
        return None
    return (
        transaction.expense_category,
        transaction.transaction_category,
        transaction.transaction_subcategory,
    )


def _text(transaction: Transaction) -> str:
    values = (
        transaction.description,
        transaction.merchant_name,
        transaction.merchant_business_name,
        transaction.merchant_category,
        transaction.source_category,
        transaction.operation_type,
        transaction.operation_type_additional_info,
        transaction.payment_method,
    )
    return normalize_description(" ".join(str(value) for value in values if value))


def _tokens(transaction: Transaction) -> set[str]:
    return {
        token
        for token in _text(transaction).split()
        if len(token) >= 3 and token not in _IGNORED_TOKENS
    }


def _is_valid(path: CategoryPath, catalog: dict[str, dict[str, list[str]]]) -> bool:
    expense, category, subcategory = path
    return subcategory in catalog.get(expense, {}).get(category, [])


def _matches_cash_flow(path: CategoryPath, transaction: Transaction) -> bool:
    """Evita sugerir gastos para entradas, e receitas para saídas."""
    is_income = transaction.amount > 0
    is_revenue_path = path[0] == "Receitas"
    return is_revenue_path if is_income else not is_revenue_path


def _similarity(target: Transaction, example: Transaction) -> tuple[float, list[str]]:
    score = 0.0
    reasons: list[str] = []
    target_description = normalize_description(target.description)
    example_description = normalize_description(example.description)
    if target_description and target_description == example_description:
        score += 12
        reasons.append("mesma descrição já classificada")
    if target.merchant_cnpj and target.merchant_cnpj == example.merchant_cnpj:
        score += 15
        reasons.append("mesmo CNPJ")
    target_merchant = normalize_description(target.merchant_name or target.merchant_business_name or "")
    example_merchant = normalize_description(example.merchant_name or example.merchant_business_name or "")
    if target_merchant and target_merchant == example_merchant:
        score += 10
        reasons.append("mesmo estabelecimento")
    target_tokens = _tokens(target)
    example_tokens = _tokens(example)
    if target_tokens and example_tokens:
        overlap = len(target_tokens & example_tokens) / len(target_tokens | example_tokens)
        if overlap:
            score += overlap * 7
            reasons.append("nome semelhante ao histórico")
    if target.source_category and normalize_description(target.source_category) == normalize_description(example.source_category or ""):
        score += 2.5
        reasons.append("mesma categoria original da Pluggy")
    if target.operation_type and target.operation_type == example.operation_type:
        score += 0.75
    return score, reasons


def suggest_categories(
    transaction: Transaction,
    history: Iterable[Transaction],
    catalog: dict[str, dict[str, list[str]]],
    *,
    limit: int = 3,
) -> list[dict[str, Any]]:
    """Retorna sugestões explicáveis sem alterar a classificação da transação."""
    scores: dict[CategoryPath, float] = defaultdict(float)
    reasons: dict[CategoryPath, set[str]] = defaultdict(set)
    evidence: dict[CategoryPath, int] = defaultdict(int)

    for example in history:
        path = _path(example)
        if (
            example.id == transaction.id
            or path is None
            or not _is_valid(path, catalog)
            or not _matches_cash_flow(path, transaction)
        ):
            continue
        score, matches = _similarity(transaction, example)
        if score < 1.5:
            continue
        scores[path] = max(scores[path], score) + min(score, 4) * 0.12
        reasons[path].update(matches)
        evidence[path] += 1

    searchable = f" {_text(transaction)} "
    for seed in _SEEDS:
        if not _is_valid(seed.path, catalog) or not _matches_cash_flow(seed.path, transaction):
            continue
        if any(term in searchable for term in seed.terms):
            scores[seed.path] += 5.5
            reasons[seed.path].add(seed.reason)

    for path, count in evidence.items():
        scores[path] += min(log1p(count), 2.0)

    ranked = sorted(scores, key=lambda path: (-scores[path], path))[: max(1, limit)]
    result = []
    for path in ranked:
        score = round(scores[path], 2)
        confidence = "high" if score >= 9 else "medium" if score >= 5 else "low"
        result.append(
            {
                "expense_category": path[0],
                "transaction_category": path[1],
                "transaction_subcategory": path[2],
                "score": score,
                "confidence": confidence,
                "reasons": sorted(reasons[path]),
                "evidence_count": evidence[path],
            }
        )
    return result
