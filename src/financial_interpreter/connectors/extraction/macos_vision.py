"""OCR local opcional usando o framework Vision do macOS."""

from __future__ import annotations

import platform
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MAX_RASTER_EDGE = 2400
MAX_RASTER_PIXELS = 18_000_000
PDF_SCALE = 2.0


class VisionUnavailable(RuntimeError):
    """O framework Vision não está disponível neste runtime."""


class VisionRecognitionError(RuntimeError):
    """O Vision falhou ao analisar uma imagem local."""


@dataclass(frozen=True)
class RecognizedPage:
    page_number: int
    text: str
    confidence: float


def is_available() -> bool:
    if platform.system() != "Darwin":
        return False
    try:
        import Quartz  # noqa: F401
        import Vision  # noqa: F401
    except ImportError:
        return False
    return True


def recognize_image(path: str | Path) -> RecognizedPage:
    """Reconhece uma imagem redimensionada para limitar memória de entrada."""
    Vision, Quartz, Foundation = _frameworks()
    import objc

    try:
        with objc.autorelease_pool():
            source = Quartz.CGImageSourceCreateWithURL(
                Foundation.NSURL.fileURLWithPath_(str(Path(path).resolve())), None
            )
            if source is None or Quartz.CGImageSourceGetCount(source) < 1:
                raise VisionRecognitionError(
                    "A imagem não pôde ser aberta pelo ImageIO"
                )
            options = {
                Quartz.kCGImageSourceCreateThumbnailFromImageAlways: True,
                Quartz.kCGImageSourceCreateThumbnailWithTransform: True,
                Quartz.kCGImageSourceThumbnailMaxPixelSize: MAX_RASTER_EDGE,
            }
            image = Quartz.CGImageSourceCreateThumbnailAtIndex(source, 0, options)
            if image is None:
                raise VisionRecognitionError("A imagem não pôde ser preparada para OCR")
            return _recognize_image(Vision, image, page_number=1)
    except (VisionUnavailable, VisionRecognitionError):
        raise
    except Exception as error:  # noqa: BLE001 - traduz falhas nativas sem vazar dados.
        raise VisionRecognitionError(
            "A imagem não pôde ser analisada pelo Vision"
        ) from error


def recognize_pdf_pages(
    path: str | Path,
    page_numbers: Sequence[int],
) -> dict[int, RecognizedPage]:
    """Renderiza seletivamente páginas PDF e as analisa localmente."""
    Vision, Quartz, Foundation = _frameworks()
    import objc

    url = Foundation.NSURL.fileURLWithPath_(str(Path(path).resolve()))
    document = Quartz.CGPDFDocumentCreateWithURL(url)
    if document is None:
        raise VisionRecognitionError("O PDF não pôde ser aberto para OCR")
    page_count = int(Quartz.CGPDFDocumentGetNumberOfPages(document))
    output: dict[int, RecognizedPage] = {}
    for page_number in page_numbers:
        if page_number < 1 or page_number > page_count:
            raise VisionRecognitionError("O número da página PDF não é válido")
        page = Quartz.CGPDFDocumentGetPage(document, page_number)
        if page is None:
            continue
        try:
            with objc.autorelease_pool():
                image = _render_pdf_page(Quartz, page)
                if image is None:
                    continue
                output[page_number] = _recognize_image(Vision, image, page_number)
        except (VisionUnavailable, VisionRecognitionError):
            raise
        except Exception as error:  # noqa: BLE001 - traduz falhas nativas sem vazar dados.
            raise VisionRecognitionError(
                "Uma página PDF não pôde ser analisada pelo Vision"
            ) from error
    return output


def _frameworks() -> tuple[Any, Any, Any]:
    if platform.system() != "Darwin":
        raise VisionUnavailable("O OCR Vision exige macOS")
    try:
        import Foundation
        import Quartz
        import Vision
    except ImportError as error:
        raise VisionUnavailable(
            "Instale o extra desktop com suporte a Vision"
        ) from error
    return Vision, Quartz, Foundation


def _recognize_image(vision: Any, image: Any, page_number: int) -> RecognizedPage:
    try:
        request = vision.VNRecognizeTextRequest.alloc().init()
        supported, error = request.supportedRecognitionLanguagesAndReturnError_(None)
        if error is not None or "pt-BR" not in supported:
            raise VisionUnavailable("O idioma português brasileiro não está disponível")
        request.setRecognitionLevel_(vision.VNRequestTextRecognitionLevelAccurate)
        request.setRecognitionLanguages_(["pt-BR"])
        request.setUsesLanguageCorrection_(True)
        request.setMinimumTextHeight_(0.005)
        handler = vision.VNImageRequestHandler.alloc().initWithCGImage_options_(
            image, None
        )
        succeeded, error = handler.performRequests_error_([request], None)
        if not succeeded or error is not None:
            raise VisionRecognitionError("O reconhecimento local falhou")
    except (VisionUnavailable, VisionRecognitionError):
        raise
    except Exception as error:  # noqa: BLE001 - traduz falhas nativas sem vazar dados.
        raise VisionRecognitionError("O reconhecimento local falhou") from error

    lines: list[str] = []
    confidences: list[float] = []
    for observation in request.results() or []:
        candidates = observation.topCandidates_(1)
        if not candidates:
            continue
        candidate = candidates[0]
        text = str(candidate.string()).strip()
        if text:
            lines.append(text)
            confidences.append(float(candidate.confidence()))
    return RecognizedPage(
        page_number=page_number,
        text="\n".join(lines)[:300_000],
        confidence=sum(confidences) / len(confidences) if confidences else 0.0,
    )


def _render_pdf_page(quartz: Any, page: Any) -> Any | None:
    crop_box = quartz.kCGPDFCropBox
    bounds = quartz.CGPDFPageGetBoxRect(page, crop_box)
    if quartz.CGRectGetWidth(bounds) <= 0 or quartz.CGRectGetHeight(bounds) <= 0:
        crop_box = quartz.kCGPDFMediaBox
        bounds = quartz.CGPDFPageGetBoxRect(page, crop_box)
    page_width = quartz.CGRectGetWidth(bounds)
    page_height = quartz.CGRectGetHeight(bounds)
    rotation = int(quartz.CGPDFPageGetRotationAngle(page)) % 360
    if rotation in {90, 270}:
        page_width, page_height = page_height, page_width
    if page_width <= 0 or page_height <= 0:
        return None

    scale = min(PDF_SCALE, MAX_RASTER_EDGE / max(page_width, page_height))
    scale = min(scale, (MAX_RASTER_PIXELS / (page_width * page_height)) ** 0.5)
    width = max(1, round(page_width * scale))
    height = max(1, round(page_height * scale))
    color_space = quartz.CGColorSpaceCreateDeviceRGB()
    context = quartz.CGBitmapContextCreate(
        None,
        width,
        height,
        8,
        width * 4,
        color_space,
        quartz.kCGImageAlphaPremultipliedLast,
    )
    if context is None:
        raise VisionRecognitionError("Não foi possível preparar a página para OCR")
    quartz.CGContextSetRGBFillColor(context, 1, 1, 1, 1)
    quartz.CGContextFillRect(context, quartz.CGRectMake(0, 0, width, height))
    destination = quartz.CGRectMake(0, 0, width, height)
    transform = quartz.CGPDFPageGetDrawingTransform(
        page, crop_box, destination, 0, True
    )
    quartz.CGContextConcatCTM(context, transform)
    quartz.CGContextDrawPDFPage(context, page)
    return quartz.CGBitmapContextCreateImage(context)


__all__ = [
    "RecognizedPage",
    "VisionRecognitionError",
    "VisionUnavailable",
    "is_available",
    "recognize_image",
    "recognize_pdf_pages",
]
