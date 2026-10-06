from __future__ import annotations

from .ports import TransactionRuleReapplicationRepository
from .rule_application import TransactionRuleApplicationService


class TransactionRuleReapplicationService:
    """Re-evaluates stored automatic decisions after the active rules change."""

    def __init__(
        self,
        repository: TransactionRuleReapplicationRepository,
        rule_application: TransactionRuleApplicationService,
    ) -> None:
        self.repository = repository
        self.rule_application = rule_application

    def reapply_all(self) -> int:
        changed = 0
        for transaction in self.repository.list():
            if transaction.classification_origin in {"manual", "system"}:
                continue
            updated = self.rule_application.apply([transaction])[0]
            if updated != transaction:
                self.repository.upsert(
                    updated,
                    preserve_local=transaction.classification_origin != "exclusion_rule",
                )
                changed += 1
        return changed
