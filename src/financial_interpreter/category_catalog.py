from __future__ import annotations

import json
from pathlib import Path
from typing import Any


_SOURCE_CATEGORIES_PATH = Path(__file__).resolve().parents[2] / "config" / "categories.json"
_BUNDLED_CATEGORIES_PATH = Path(__file__).resolve().parents[1] / "config" / "categories.json"
DEFAULT_CATEGORIES_PATH = (
    _SOURCE_CATEGORIES_PATH
    if _SOURCE_CATEGORIES_PATH.exists()
    else _BUNDLED_CATEGORIES_PATH
)


def load_category_catalog(path: str | Path = DEFAULT_CATEGORIES_PATH) -> dict[str, dict[str, list[str]]]:
    source = Path(path)
    with source.open(encoding="utf-8") as file:
        catalog: Any = json.load(file)
    if not isinstance(catalog, dict):
        raise ValueError("O catálogo de categorias precisa ser um objeto")
    return catalog
