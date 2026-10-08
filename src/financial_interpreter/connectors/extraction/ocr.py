"""Shared contract for local OCR engines."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


class OCRUnavailable(RuntimeError):
    """The local OCR engine or a required language model is unavailable."""


class OCRRecognitionError(RuntimeError):
    """A local OCR engine failed to recognize a prepared page."""


@dataclass(frozen=True)
class RecognizedPage:
    page_number: int
    text: str
    confidence: float | None = None
    method: str = "local_ocr"


class OCRProvider(Protocol):
    def recognize_image(self, path: str | Path) -> RecognizedPage: ...

    def recognize_pdf_pages(
        self, path: str | Path, page_numbers: Sequence[int]
    ) -> dict[int, RecognizedPage]: ...


__all__ = [
    "OCRProvider",
    "OCRRecognitionError",
    "OCRUnavailable",
    "RecognizedPage",
]
