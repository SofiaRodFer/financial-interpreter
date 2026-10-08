"""Self-hosted Linux OCR with Tesseract and Poppler command-line tools."""

from __future__ import annotations

import shutil
import struct
import subprocess
from collections.abc import Sequence
from pathlib import Path
from tempfile import TemporaryDirectory

from .local_documents import (
    ExtractionResult,
    extract_document_with_ocr,
)
from .ocr import OCRRecognitionError, OCRUnavailable, RecognizedPage

MAX_OCR_PAGES = 30
MAX_RASTER_PIXELS = 18_000_000
MAX_RASTER_EDGE = 10_000
PDF_RENDER_EDGE = 2_400
MAX_IMAGE_HEADER_BYTES = 1_000_000


class TesseractOCR:
    """Run Portuguese OCR without uploading a document to an external service."""

    def __init__(
        self,
        *,
        language: str = "por",
        max_pages: int = MAX_OCR_PAGES,
        timeout_seconds: float = 30.0,
        tesseract_binary: str = "tesseract",
        pdftoppm_binary: str = "pdftoppm",
    ) -> None:
        if language != "por":
            raise ValueError("O OCR hosted exige o modelo português")
        if max_pages < 1 or max_pages > 200:
            raise ValueError("max_pages precisa estar entre 1 e 200")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds precisa ser positivo")
        self.language = language
        self.max_pages = max_pages
        self.timeout_seconds = timeout_seconds
        self.tesseract_binary = tesseract_binary
        self.pdftoppm_binary = pdftoppm_binary
        self._tesseract_path: str | None = None
        self._pdftoppm_path: str | None = None

    def assert_ready(self) -> None:
        """Fail startup unless Tesseract, Poppler and Portuguese data are present."""
        if self._tesseract_path and self._pdftoppm_path:
            return
        tesseract = shutil.which(self.tesseract_binary)
        pdftoppm = shutil.which(self.pdftoppm_binary)
        if tesseract is None or pdftoppm is None:
            raise OCRUnavailable(
                "Instale Tesseract, dados por e Poppler no worker Linux"
            )
        try:
            result = subprocess.run(
                [tesseract, "--list-langs"],
                capture_output=True,
                text=True,
                timeout=min(self.timeout_seconds, 10.0),
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise OCRUnavailable("Não foi possível validar o OCR local") from None
        if result.returncode != 0 or self.language not in {
            line.strip() for line in result.stdout.splitlines()
        }:
            raise OCRUnavailable("O modelo português do Tesseract não está instalado")
        self._tesseract_path = tesseract
        self._pdftoppm_path = pdftoppm

    def recognize_image(self, path: str | Path) -> RecognizedPage:
        self.assert_ready()
        image_path = Path(path)
        _validate_raster_dimensions(image_path)
        return self._recognize_file(image_path, page_number=1)

    def recognize_pdf_pages(
        self, path: str | Path, page_numbers: Sequence[int]
    ) -> dict[int, RecognizedPage]:
        if not page_numbers:
            return {}
        self.assert_ready()
        output: dict[int, RecognizedPage] = {}
        with TemporaryDirectory(prefix="financial-interpreter-ocr-") as temporary:
            temp_root = Path(temporary)
            for page_number in page_numbers[: self.max_pages]:
                if page_number < 1:
                    raise OCRRecognitionError("O número da página PDF é inválido")
                output_base = temp_root / f"page-{page_number}"
                try:
                    result = subprocess.run(
                        [
                            self._pdftoppm_path or self.pdftoppm_binary,
                            "-f",
                            str(page_number),
                            "-l",
                            str(page_number),
                            "-singlefile",
                            "-scale-to",
                            str(PDF_RENDER_EDGE),
                            "-png",
                            str(Path(path)),
                            str(output_base),
                        ],
                        capture_output=True,
                        text=True,
                        timeout=self.timeout_seconds,
                        check=False,
                    )
                except (OSError, subprocess.TimeoutExpired):
                    raise OCRRecognitionError(
                        "O render local do PDF excedeu o limite"
                    ) from None
                if result.returncode != 0:
                    raise OCRRecognitionError("Não foi possível preparar a página PDF")
                image_path = output_base.with_suffix(".png")
                if not image_path.is_file():
                    raise OCRRecognitionError("A página PDF não foi renderizada")
                output[page_number] = self._recognize_file(
                    image_path, page_number=page_number
                )
                # /tmp may be memory-backed: retain text, not every rasterized page.
                image_path.unlink()
        return output

    def _recognize_file(self, path: Path, *, page_number: int) -> RecognizedPage:
        try:
            result = subprocess.run(
                [
                    self._tesseract_path or self.tesseract_binary,
                    str(path),
                    "stdout",
                    "-l",
                    self.language,
                    "--psm",
                    "3",
                ],
                capture_output=True,
                text=True,
                timeout=self.timeout_seconds,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise OCRRecognitionError(
                "O reconhecimento local excedeu o limite"
            ) from None
        if result.returncode != 0:
            raise OCRRecognitionError("O reconhecimento local falhou")
        return RecognizedPage(
            page_number=page_number,
            text=result.stdout[:300_000],
            confidence=None,
            method="tesseract_ocr",
        )


def extract_linux_document(
    path: str | Path,
    detected_mime: str,
    *,
    ocr_provider: TesseractOCR | None = None,
) -> ExtractionResult:
    """Run the shared document parser with the Linux Portuguese OCR provider."""
    return extract_document_with_ocr(
        path,
        detected_mime,
        ocr_provider or TesseractOCR(),
    )


def _validate_raster_dimensions(path: Path) -> tuple[int, int]:
    try:
        with path.open("rb") as image:
            prefix = image.read(24)
            if prefix.startswith(b"\x89PNG\r\n\x1a\n"):
                if prefix[12:16] != b"IHDR":
                    raise OCRRecognitionError("O cabeçalho PNG não é válido")
                width, height = struct.unpack(">II", prefix[16:24])
            elif prefix.startswith(b"\xff\xd8"):
                image.seek(2)
                width, height = _jpeg_dimensions(image)
            else:
                raise OCRRecognitionError("O arquivo de imagem não é válido")
    except OCRRecognitionError:
        raise
    except OSError:
        raise OCRRecognitionError("O arquivo de imagem não pôde ser aberto") from None

    if (
        width < 1
        or height < 1
        or width > MAX_RASTER_EDGE
        or height > MAX_RASTER_EDGE
        or width * height > MAX_RASTER_PIXELS
    ):
        raise OCRRecognitionError("A imagem excede o limite local de pixels")
    return width, height


def _jpeg_dimensions(image) -> tuple[int, int]:
    scanned = 2
    start_of_frame_markers = {
        0xC0,
        0xC1,
        0xC2,
        0xC3,
        0xC5,
        0xC6,
        0xC7,
        0xC9,
        0xCA,
        0xCB,
        0xCD,
        0xCE,
        0xCF,
    }
    while scanned < MAX_IMAGE_HEADER_BYTES:
        marker_start = image.read(1)
        if not marker_start:
            break
        scanned += 1
        if marker_start != b"\xff":
            raise OCRRecognitionError("O cabeçalho JPEG não é válido")
        marker = image.read(1)
        while marker == b"\xff":
            marker = image.read(1)
            scanned += 1
        scanned += 1
        if not marker or marker in {b"\x00", b"\xd8", b"\xd9"}:
            continue
        if b"\xd0" <= marker <= b"\xd7":
            continue
        length_bytes = image.read(2)
        if len(length_bytes) != 2:
            break
        segment_length = struct.unpack(">H", length_bytes)[0]
        scanned += 2
        if segment_length < 2:
            raise OCRRecognitionError("O segmento JPEG não é válido")
        if marker[0] in start_of_frame_markers:
            frame = image.read(segment_length - 2)
            if len(frame) < 5:
                break
            height, width = struct.unpack(">HH", frame[1:5])
            return width, height
        image.seek(segment_length - 2, 1)
        scanned += segment_length - 2
        if marker == b"\xda":
            break
    raise OCRRecognitionError("As dimensões JPEG não puderam ser verificadas")


__all__ = [
    "MAX_OCR_PAGES",
    "MAX_RASTER_EDGE",
    "MAX_RASTER_PIXELS",
    "PDF_RENDER_EDGE",
    "TesseractOCR",
    "extract_linux_document",
]
