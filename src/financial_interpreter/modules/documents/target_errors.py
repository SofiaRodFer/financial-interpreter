"""Shared errors for document targets and rule management."""


class RulesSchemaUnavailable(RuntimeError):
    """The document target and rule schema has not been initialized."""


class RuleNotFound(LookupError):
    """A document target or rule does not exist in the current owner scope."""


class RuleRevisionConflict(RuntimeError):
    """The target or rule changed since the caller last read it."""


class RuleTestConflict(RuntimeError):
    """A published rule test no longer matches its draft or source data."""
