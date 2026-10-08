from __future__ import annotations

import struct
from pathlib import Path
from types import SimpleNamespace

import pytest

from financial_interpreter.connectors.extraction import tesseract_ocr
from financial_interpreter.connectors.extraction.ocr import OCRUnavailable

_PNG_HEADER = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
_OCR_TEXT = "FATURA DE ENERGIA\nCOMPETÊNCIA: 09/2026\nTOTAL A PAGAR R$ 184,90"


def _png(width: int = 1200, height: int = 1600) -> bytes:
    return _PNG_HEADER + struct.pack(">II", width, height)


def _install_fake_tools(monkeypatch, *, languages="eng\npor\n", text=_OCR_TEXT):
    calls: list[list[str]] = []

    def which(binary):
        return f"/synthetic-bin/{binary}"

    def run(args, **_options):
        command = list(args)
        calls.append(command)
        if command[1:] == ["--list-langs"]:
            return SimpleNamespace(returncode=0, stdout=languages, stderr="")
        if command[0].endswith("/pdftoppm"):
            Path(command[-1] + ".png").write_bytes(_png(1200, 1600))
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return SimpleNamespace(returncode=0, stdout=text, stderr="")

    monkeypatch.setattr(tesseract_ocr.shutil, "which", which)
    monkeypatch.setattr(tesseract_ocr.subprocess, "run", run)
    return calls


def test_linux_extractor_uses_local_portuguese_ocr_and_common_classification_rules(
    tmp_path, monkeypatch
):
    calls = _install_fake_tools(monkeypatch)
    image = tmp_path / "synthetic.png"
    image.write_bytes(_png())
    engine = tesseract_ocr.TesseractOCR()

    result = tesseract_ocr.extract_linux_document(
        image, "image/png", ocr_provider=engine
    )

    by_key = {field["field_key"]: field for field in result.fields}
    assert result.status == "succeeded"
    assert by_key["document_type"]["normalized_value"] == "bill"
    assert by_key["competence"]["normalized_value"] == "2026-09"
    assert by_key["amount"]["normalized_value"] == "184.90"
    assert by_key["amount"]["method"] == "tesseract_ocr"
    assert "OCR local Tesseract" in by_key["amount"]["evidence"]
    assert calls[0][1:] == ["--list-langs"]
    assert "-l" in calls[-1] and calls[-1][calls[-1].index("-l") + 1] == "por"


def test_pdf_rendering_is_page_limited_and_uses_bounded_resolution(
    tmp_path, monkeypatch
):
    calls = _install_fake_tools(monkeypatch)
    pdf = tmp_path / "synthetic.pdf"
    pdf.write_bytes(b"synthetic pdf bytes")
    engine = tesseract_ocr.TesseractOCR(max_pages=2)

    pages = engine.recognize_pdf_pages(pdf, [1, 2, 3])

    assert set(pages) == {1, 2}
    assert len([call for call in calls if call[0].endswith("/pdftoppm")]) == 2
    render = next(call for call in calls if call[0].endswith("/pdftoppm"))
    assert "-scale-to" in render
    assert render[render.index("-scale-to") + 1] == "2400"


def test_extractor_fails_closed_when_portuguese_model_is_missing(monkeypatch, tmp_path):
    _install_fake_tools(monkeypatch, languages="List of available languages\neng\n")
    image = tmp_path / "synthetic.png"
    image.write_bytes(_png())

    with pytest.raises(OCRUnavailable, match="modelo português"):
        tesseract_ocr.TesseractOCR().recognize_image(image)


def test_raster_limits_are_checked_before_starting_tesseract(tmp_path, monkeypatch):
    calls = _install_fake_tools(monkeypatch)
    image = tmp_path / "oversized.png"
    image.write_bytes(_png(10_000, 10_000))

    with pytest.raises(
        tesseract_ocr.OCRRecognitionError, match="limite local de pixels"
    ):
        tesseract_ocr.TesseractOCR().recognize_image(image)

    assert len(calls) == 1


def test_jpeg_dimensions_are_parsed_without_decoding_the_image(tmp_path):
    image = tmp_path / "synthetic.jpg"
    image.write_bytes(b"\xff\xd8\xff\xc0\x00\x07\x08" + struct.pack(">HH", 1600, 1200))

    assert tesseract_ocr._validate_raster_dimensions(image) == (1200, 1600)


def test_native_pdf_is_read_without_starting_ocr(tmp_path, monkeypatch):
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    page = writer.add_blank_page(width=595, height=842)
    font = DictionaryObject({NameObject('/Type'): NameObject('/Font'),
                             NameObject('/Subtype'): NameObject('/Type1'),
                             NameObject('/BaseFont'): NameObject('/Helvetica')})
    page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject({
        NameObject('/F1'): writer._add_object(font)})})
    stream = DecodedStreamObject()
    stream.set_data(b'BT /F1 12 Tf 30 700 Td (FATURA DE ENERGIA - TOTAL A PAGAR R$ 184,90) Tj ET')
    page[NameObject('/Contents')] = writer._add_object(stream)
    pdf = tmp_path / 'native.pdf'
    writer.write(pdf)

    def forbidden(*args, **kwargs):
        raise AssertionError('A text PDF must not start an OCR subprocess')

    monkeypatch.setattr(tesseract_ocr.subprocess, 'run', forbidden)
    result = tesseract_ocr.extract_linux_document(pdf, 'application/pdf')
    assert result.status == 'succeeded'
    amount = next(field for field in result.fields if field['field_key'] == 'amount')
    assert amount['normalized_value'] == '184.90'
    assert amount['method'] == 'native_pdf'


def test_pdf_releases_previous_raster_before_rendering_next_page(tmp_path, monkeypatch):
    _install_fake_tools(monkeypatch)
    original = tesseract_ocr.subprocess.run
    seen = []

    def bounded_run(args, **options):
        if args[0].endswith('/pdftoppm'):
            assert all(not path.exists() for path in seen)
            seen.append(Path(args[-1] + '.png'))
        return original(args, **options)

    monkeypatch.setattr(tesseract_ocr.subprocess, 'run', bounded_run)
    pages = tesseract_ocr.TesseractOCR().recognize_pdf_pages(tmp_path / 'synthetic.pdf', [1, 2])
    assert set(pages) == {1, 2}
    assert all(not path.exists() for path in seen)
