"""Shared errors for document use cases and persistence adapters."""


class DocumentSchemaUnavailable(RuntimeError):
    """The document schema has not been explicitly initialized."""


class DocumentNotFound(LookupError):
    """The requested document does not exist in the owner's archive."""


class DocumentRevisionConflict(RuntimeError):
    """The document revision changed since the client loaded it."""


class DocumentGroupConflict(RuntimeError):
    """A document belongs to another group or group links disagree."""


class DocumentGroupRevisionConflict(RuntimeError):
    """The group revision changed since the client loaded it."""


class InvalidDocumentGroup(ValueError):
    """The documents cannot form the requested group."""


__all__ = [
    "DocumentGroupConflict",
    "DocumentGroupRevisionConflict",
    "DocumentNotFound",
    "DocumentRevisionConflict",
    "DocumentSchemaUnavailable",
    "InvalidDocumentGroup",
]
