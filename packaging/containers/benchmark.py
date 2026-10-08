"""Offline capacity probe: real API/OCR, synthetic secrets, no database/network IO.

Run in the runtime container with a memory/CPU limit. Results are a sizing probe,
not proof of hosted integration, sustained production load or database latency.
"""
from __future__ import annotations

import json
import multiprocessing as mp
import os
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from urllib.error import HTTPError
from urllib.request import urlopen


def api():
    import uvicorn

    from financial_interpreter.api.app import create_app
    from financial_interpreter.bootstrap import hosted

    class SyntheticSecrets:
        def get(self, _reference):
            return "postgresql://runtime:synthetic@localhost:5432/postgres?sslmode=verify-full"

    hosted.OciVaultSecretReader = SyntheticSecrets
    os.environ.update(
        FINANCE_DATABASE_SECRET_OCID="syntheticfinance",
        DOCUMENTS_DATABASE_SECRET_OCID="syntheticdocuments",
        DOCUMENT_STAGING_NAMESPACE="syntheticnamespace",
        DOCUMENT_STAGING_BUCKET="synthetic-bucket",
        SUPABASE_AUTH_URL="https://synthetic.supabase.co",
        SUPABASE_AUTH_PUBLISHABLE_KEY="sb_publishable_synthetic",
    )
    uvicorn.run(create_app(), host="127.0.0.1", port=8080,
                access_log=False, log_level="error")


def drive_idle():
    # Load worker and provider modules as an idle process. No remote jobs are claimed.
    import oci.object_storage
    import oci.secrets  # noqa: F401

    import financial_interpreter.entrypoints.cli  # noqa: F401
    Event().wait()


def synthetic_pdf(path, count):
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
    writer = PdfWriter()
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                             NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    for number in range(count):
        page = writer.add_blank_page(width=595, height=842)
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})})
        lines = ["FATURA SINTETICA - TESTE DE CAPACIDADE", f"Pagina {number + 1}",
                 "Energia eletrica - Competencia 10/2026", "Valor total R$ 123,45"]
        lines += [f"Item demonstrativo {i}: consumo ficticio e valor de teste" for i in range(30)]
        stream = DecodedStreamObject()
        stream.set_data(("BT /F1 11 Tf 35 800 Td 18 TL " +
                         " ".join(f"({line}) Tj T*" for line in lines) + " ET").encode())
        page[NameObject("/Contents")] = writer._add_object(stream)
    writer.write(path)


def main():
    import oci.object_storage
    import oci.secrets  # noqa: F401

    from financial_interpreter.connectors.extraction.tesseract_ocr import TesseractOCR

    children = [mp.Process(target=api), mp.Process(target=drive_idle)]
    stop = Event()
    latencies = []
    errors = []
    started = time.monotonic()
    for child in children:
        child.start()
    try:
        deadline = time.monotonic() + 120
        while True:
            try:
                with urlopen("http://127.0.0.1:8080/healthz", timeout=10) as response:
                    assert response.status == 200
                break
            except OSError:
                if not children[0].is_alive():
                    raise RuntimeError("API process exited during startup") from None
                if time.monotonic() >= deadline:
                    raise RuntimeError("API did not start") from None
                time.sleep(1)

        def probe():
            while not stop.is_set():
                before = time.monotonic()
                try:
                    with urlopen("http://127.0.0.1:8080/documents/", timeout=10) as response:
                        assert response.status == 200
                    try:
                        urlopen("http://127.0.0.1:8080/api/transactions", timeout=10)
                        errors.append("unprotected API")
                    except HTTPError as error:
                        assert error.code == 401
                    latencies.append(time.monotonic() - before)
                except (OSError, AssertionError) as error:
                    errors.append(type(error).__name__)
                stop.wait(0.5)

        thread = Thread(target=probe, daemon=True)
        thread.start()
        with TemporaryDirectory() as directory:
            pdf = Path(directory) / "synthetic.pdf"
            pages = int(os.getenv("BENCHMARK_PAGES", "30"))
            synthetic_pdf(pdf, pages)
            before = time.monotonic()
            recognized = TesseractOCR().recognize_pdf_pages(pdf, list(range(1, pages + 1)))
            assert len(recognized) == pages
            assert all("FATURA" in page.text for page in recognized.values())
            ocr_seconds = time.monotonic() - before
        stop.set()
        thread.join(timeout=12)
        assert not errors, errors
        cgroup = Path("/sys/fs/cgroup")
        stats = {name: (cgroup / name).read_text().strip()
                 for name in ("memory.peak", "memory.max", "memory.events", "cpu.max")}
        print(json.dumps({"pages": pages, "ocr_seconds": round(ocr_seconds, 2),
                          "api_probes": len(latencies), "api_max_seconds": round(max(latencies), 3),
                          "api_errors": errors, "elapsed_seconds": round(time.monotonic() - started, 2),
                          "cgroup": stats, "scope": "offline synthetic; external services not exercised"}))
    finally:
        stop.set()
        for child in children:
            child.terminate()
            child.join(timeout=10)


if __name__ == "__main__":
    mp.set_start_method("spawn")
    main()
