from __future__ import annotations

import json
from pathlib import Path
from typing import Any

DEFAULT_CATEGORIES_PATH = Path(__file__).resolve().parents[2] / "resources" / "categories.json"


def load_category_catalog(path: str | Path = DEFAULT_CATEGORIES_PATH) -> dict[str, dict[str, list[str]]]:
    source = Path(path)
    with source.open(encoding="utf-8") as file:
        catalog: Any = json.load(file)
    if not isinstance(catalog, dict):
        raise ValueError("O catálogo de categorias precisa ser um objeto")
    return catalog
