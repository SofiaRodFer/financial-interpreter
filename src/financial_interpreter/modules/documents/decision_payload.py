"""Pure decision metadata shared by SQLite and PostgreSQL adapters."""

from __future__ import annotations

import hashlib
from typing import Any


def classification_decision_payload(
    revision: int,
    updated_values: dict[str, Any],
    category: str,
    rule_suggestion: dict[str, Any] | None,
) -> tuple[dict[str, Any], str]:
    suggestion = rule_suggestion or {}
    selected = suggestion.get("selected") if isinstance(suggestion, dict) else None
    reviewed_period = (
        updated_values.get("competence", "")
        if category == "Contas"
        else updated_values.get("organization_period", "")
    )
    suggestion_applied = bool(
        isinstance(selected, dict)
        and selected.get("target_id") == updated_values.get("target_id")
        and selected.get("category") == updated_values.get("category")
        and selected.get("document_type") == updated_values.get("document_type")
        and (selected.get("period") or "") == reviewed_period
    )
    selected_summary = None
    if isinstance(selected, dict):
        selected_summary = {
            key: selected.get(key)
            for key in (
                "category",
                "document_type",
                "target_id",
                "period",
                "period_field",
                "destination_preview",
                "rule_ids",
                "rule_versions",
                "strong_identity",
            )
        }
    suggestion_summary = (
        {
            "status": suggestion.get("status"),
            "ruleset_hash": suggestion.get("ruleset_hash"),
            "candidates": [
                {
                    key: candidate.get(key)
                    for key in ("rule_id", "rule_name", "rule_version", "decision")
                }
                for candidate in suggestion.get("candidates", [])
                if isinstance(candidate, dict)
            ],
            "selected": selected_summary,
            "requires_human_confirmation": True,
            "automatic_archive": False,
        }
        if suggestion
        else None
    )
    result = {
        "classification_revision": revision,
        "rule_suggestion": suggestion_summary,
        "suggestion_applied": suggestion_applied,
    }
    ruleset_hash = str(
        suggestion.get("ruleset_hash") or hashlib.sha256(b"[]").hexdigest()
    )
    return result, ruleset_hash


__all__ = ["classification_decision_payload"]
