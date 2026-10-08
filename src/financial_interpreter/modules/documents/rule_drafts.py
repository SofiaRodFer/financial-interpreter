"""Shared use case for listing and editing deterministic rule drafts."""

from __future__ import annotations

from typing import Any, Protocol

from .rule_engine import content_hash, validate_rule
from .target_errors import RuleNotFound, RuleRevisionConflict, RulesSchemaUnavailable


class DocumentRuleDraftRepository(Protocol):
    def is_ready(self) -> bool: ...

    def list_rules(self) -> list[dict[str, Any]]: ...

    def get_rule(self, rule_id: str) -> dict[str, Any]: ...

    def save_draft(
        self,
        rule: dict[str, Any],
        draft_hash: str,
        rule_id: str | None = None,
        expected_revision: int | None = None,
    ) -> dict[str, Any]: ...


class DocumentRuleDraftService:
    def __init__(self, repository: DocumentRuleDraftRepository) -> None:
        self.repository = repository

    def is_ready(self) -> bool:
        return self.repository.is_ready()

    def list_rules(self) -> list[dict[str, Any]]:
        return self.repository.list_rules()

    def get_rule(self, rule_id: str) -> dict[str, Any]:
        return self.repository.get_rule(rule_id)

    def save_draft(
        self,
        value: dict[str, Any],
        rule_id: str | None = None,
        expected_revision: int | None = None,
    ) -> dict[str, Any]:
        rule = validate_rule(value)
        return self.repository.save_draft(
            rule,
            content_hash(rule),
            rule_id=rule_id,
            expected_revision=expected_revision,
        )


def rule_summary(
    *,
    rule_id: str,
    name: str,
    revision: int,
    current_version: int,
    enabled: bool,
    draft: Any,
    draft_hash: str | None,
    published: Any,
    published_hash: str | None,
    last_test_at: str | None = None,
) -> dict[str, Any]:
    return {
        "id": rule_id,
        "name": name,
        "revision": int(revision),
        "current_version": int(current_version),
        "enabled": bool(enabled),
        "draft": _json_object(draft),
        "draft_hash": draft_hash,
        "published": _json_object(published),
        "published_hash": published_hash,
        "last_test_at": last_test_at,
        "automatic_archive": False,
    }


def _json_object(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if isinstance(value, str):
        import json

        value = json.loads(value)
    return dict(value)


__all__ = [
    "DocumentRuleDraftRepository",
    "DocumentRuleDraftService",
    "RuleNotFound",
    "RuleRevisionConflict",
    "RulesSchemaUnavailable",
]
