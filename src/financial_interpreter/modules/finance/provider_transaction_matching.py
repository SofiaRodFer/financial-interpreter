from __future__ import annotations

from collections.abc import Iterable

from financial_interpreter.modules.finance.domain import (
    Transaction,
    normalize_description,
)

_IGNORED_DESCRIPTION_TOKENS = {
    "A",
    "AS",
    "DA",
    "DAS",
    "DE",
    "DO",
    "DOS",
    "EM",
    "NA",
    "NO",
    "PARA",
    "PAGAMENTO",
    "PAGTO",
    "PIX",
    "RECEBIDA",
    "RECEBIDO",
    "TRANSFERENCIA",
    "ENVIADA",
    "ENVIADO",
    "COMPRA",
}


def match_provider_transaction_candidates(
    transaction: Transaction,
    candidates: Iterable[Transaction],
) -> list[Transaction]:
    """Choose same-value provider rows using date and normalized description."""
    nearby = [
        candidate
        for candidate in candidates
        if abs((candidate.occurred_on - transaction.occurred_on).days) <= 1
    ]
    if not nearby:
        return []

    exact_matches = [
        candidate
        for candidate in nearby
        if normalize_description(candidate.description)
        == normalize_description(transaction.description)
    ]
    if exact_matches:
        matches = exact_matches
    else:
        matches = [
            candidate
            for candidate in nearby
            if candidate.kind == transaction.kind
            and provider_descriptions_match(
                candidate.description, transaction.description
            )
        ]

    if len(matches) <= 1:
        return matches

    nearest_distance = min(
        abs((candidate.occurred_on - transaction.occurred_on).days)
        for candidate in matches
    )
    return [
        candidate
        for candidate in matches
        if abs((candidate.occurred_on - transaction.occurred_on).days)
        == nearest_distance
    ]


def provider_descriptions_match(left: str, right: str) -> bool:
    left_normalized = normalize_description(left)
    right_normalized = normalize_description(right)
    if left_normalized == right_normalized:
        return True
    left_tokens = {
        token
        for token in left_normalized.split()
        if token not in _IGNORED_DESCRIPTION_TOKENS
    }
    right_tokens = {
        token
        for token in right_normalized.split()
        if token not in _IGNORED_DESCRIPTION_TOKENS
    }
    shared = left_tokens & right_tokens
    return len(shared) >= 2 or any(len(token) >= 6 for token in shared)
