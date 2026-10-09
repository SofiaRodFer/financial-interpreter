#!/usr/bin/env python3
"""Read-only hosted smoke: private API, both TLS databases, one synthetic OCR page.

Run inside the runtime image with its Vault references and public CA mounted.
No application rows are read or written. Provider errors never reach stdout.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import urlopen


def check_api() -> None:
    with urlopen('http://127.0.0.1:8080/healthz', timeout=5) as response:
        assert response.status == 200
    try:
        with urlopen('http://127.0.0.1:8080/api/transactions', timeout=5):
            raise RuntimeError('Unauthenticated API accepted request')
    except HTTPError as error:
        if error.code != 401:
            raise RuntimeError('Unexpected authorization response') from None


def check_databases() -> None:
    import psycopg

    from financial_interpreter.infrastructure.oci_vault import OciVaultSecretReader

    vault = OciVaultSecretReader()
    for domain in ('FINANCE', 'DOCUMENTS'):
        dsn = vault.get(os.environ[f'{domain}_DATABASE_SECRET_OCID'])
        with psycopg.connect(dsn, sslmode='verify-full',
                              sslrootcert=os.environ['POSTGRES_SSL_ROOT_CERT'],
                              connect_timeout=15) as connection:
            connection.execute('SET TRANSACTION READ ONLY')
            connection.execute('SET LOCAL ROLE fi_app')
            # pg_stat_ssl can describe the pooler -> database hop, not this client.
            if connection.info.get_parameters().get('sslmode') != 'verify-full':
                raise RuntimeError('TLS verification required')
            if connection.execute('SELECT 1').fetchone() != (1,):
                raise RuntimeError('Database probe failed')
        print(json.dumps({'check': domain.lower() + '_tls', 'ok': True}), flush=True)


def check_ocr() -> None:
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    from financial_interpreter.connectors.extraction.tesseract_ocr import TesseractOCR

    with TemporaryDirectory(prefix='fi-smoke-') as temporary:
        path = Path(temporary) / 'synthetic.pdf'
        writer = PdfWriter()
        page = writer.add_blank_page(width=595, height=842)
        font = DictionaryObject({NameObject('/Type'): NameObject('/Font'),
                                 NameObject('/Subtype'): NameObject('/Type1'),
                                 NameObject('/BaseFont'): NameObject('/Helvetica')})
        page[NameObject('/Resources')] = DictionaryObject({
            NameObject('/Font'): DictionaryObject({NameObject('/F1'): writer._add_object(font)})})
        stream = DecodedStreamObject()
        stream.set_data(b'BT /F1 24 Tf 40 760 Td (FATURA SINTETICA 12345) Tj ET')
        page[NameObject('/Contents')] = writer._add_object(stream)
        writer.write(path)
        text = TesseractOCR().recognize_pdf_pages(path, [1])[1].text.upper()
        if 'FATURA' not in text or '12345' not in text:
            raise RuntimeError('Synthetic OCR mismatch')


def main() -> int:
    failures = 0
    for name, check in (('api_auth', check_api), ('databases', check_databases),
                        ('portuguese_ocr', check_ocr)):
        try:
            check()
        except Exception as error:  # noqa: BLE001 - redact provider messages.
            print(json.dumps({'check': name, 'ok': False,
                              'error_type': type(error).__name__}), flush=True)
            failures += 1
        else:
            print(json.dumps({'check': name, 'ok': True}), flush=True)
    return int(bool(failures))


if __name__ == '__main__':
    raise SystemExit(main())
