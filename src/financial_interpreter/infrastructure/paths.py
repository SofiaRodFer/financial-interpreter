"""Resolução determinística dos caminhos da biblioteca documental local."""

from __future__ import annotations

from pathlib import Path


def resolve_documents_root(
    database_path: str | Path,
    configured_root: str | Path | None = None,
) -> Path:
    """Retorna a raiz documental absoluta, derivada do banco ou configurada.

    O padrão é uma pasta ``documents`` ao lado do banco financeiro. Resolver
    primeiro o caminho do banco garante que a biblioteca acompanhe a localização
    persistente do app, em vez de depender de uma chamada posterior a ``chdir``.
    A função é pura e não cria diretórios.
    """
    if configured_root is not None:
        root = Path(configured_root).expanduser()
        if not str(configured_root).strip():
            raise ValueError("O caminho da biblioteca documental não pode ser vazio")
        return root.resolve()

    database = Path(database_path).expanduser().resolve()
    return (database.parent / "documents").resolve()


__all__ = ["resolve_documents_root"]
