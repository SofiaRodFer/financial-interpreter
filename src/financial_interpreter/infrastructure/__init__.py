"""Infraestrutura local para funcionalidades novas do aplicativo.

Importar este pacote não abre o banco, não altera o filesystem e não inicia
trabalhadores. A composição explícita acontece na fábrica do aplicativo.
"""

from .composition import DocumentInfrastructure, build_document_infrastructure
from .paths import resolve_documents_root

__all__ = [
    "DocumentInfrastructure",
    "build_document_infrastructure",
    "resolve_documents_root",
]
