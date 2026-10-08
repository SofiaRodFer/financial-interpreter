"""Armazenamento privado e content-addressed dos arquivos originais."""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Protocol

DEFAULT_MAX_BYTES = 20_000_000
_CHUNK_SIZE = 64 * 1024
_XML_ROOT = re.compile(rb"<(?:\?xml\b[^>]*>\s*)?(?![!/])([A-Za-z_][A-Za-z0-9_.:-]*)\b")


class BlobStoreError(RuntimeError):
    """Não foi possível guardar ou validar um arquivo documental."""


class BlobTooLarge(BlobStoreError):
    """O arquivo excede o limite efetivo de bytes."""


class UnsupportedBlob(BlobStoreError):
    """O conteúdo não é um tipo de arquivo suportado pelo acervo atual."""


class BlobIntegrityError(BlobStoreError):
    """O conteúdo persistido não corresponde ao endereço derivado do hash."""


@dataclass(frozen=True)
class StoredBlob:
    sha256: str
    size_bytes: int
    detected_mime: str
    storage_key: str
    path: Path
    created: bool


class BlobReference(Protocol):
    """Metadados persistidos pelo ledger sem impor um caminho de filesystem."""

    sha256: str
    size_bytes: int
    detected_mime: str
    storage_key: str


class DocumentBlobStorePort(Protocol):
    """Contrato mínimo para salvar e reabrir bytes fora do repositório SQL."""

    def put(self, source: BinaryIO) -> BlobReference: ...

    def open_verified(
        self, storage_key: str, expected_sha256: str, expected_size: int
    ) -> BinaryIO: ...


def detect_supported_mime(prefix: bytes) -> str:
    """Detecta tipos V1 pelo conteúdo; o parser XML deve validar o documento inteiro."""
    if prefix.startswith(b"%PDF-"):
        return "application/pdf"
    if prefix.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if prefix.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"

    text = prefix.lstrip(b"\xef\xbb\xbf\x00\t\r\n ")
    lowered = text[:8192].lower()
    if text.startswith(b"<?xml") or _XML_ROOT.match(text):
        if b"<!doctype" in lowered or b"<!entity" in lowered:
            raise UnsupportedBlob("XML com DTD ou declarações de entidade não é aceito")
        if re.match(rb"<(?:\?xml\b[^>]*>\s*)?(?:svg|html)\b", text, re.IGNORECASE):
            raise UnsupportedBlob("SVG/HTML ativo não é um formato de arquivo aceito")
        return "application/xml"
    raise UnsupportedBlob("Formato não suportado; envie PDF, PNG, JPEG ou XML")


class DocumentBlobStore:
    """Grava bytes em chaves imutáveis SHA-256, sem caminhos fornecidos pelo usuário."""

    def __init__(self, root: str | Path, max_bytes: int = DEFAULT_MAX_BYTES) -> None:
        if max_bytes <= 0:
            raise ValueError("max_bytes deve ser positivo")
        self.root = Path(root).expanduser().resolve()
        self.max_bytes = max_bytes

    def _prepare(self) -> tuple[Path, Path]:
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary_dir = self.root / ".tmp"
        if temporary_dir.is_symlink():
            raise BlobIntegrityError("A pasta temporária não pode ser um link simbólico")
        temporary_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary_dir.chmod(0o700)
        return temporary_dir, self.root / "blobs"

    def put(self, source: BinaryIO) -> StoredBlob:
        temporary_dir, blob_root = self._prepare()
        fd, temporary_name = tempfile.mkstemp(prefix="incoming-", suffix=".part", dir=temporary_dir)
        temporary_path = Path(temporary_name)
        digest = hashlib.sha256()
        total = 0
        prefix = bytearray()
        xml_scan_tail = b""
        has_xml_declaration = False

        try:
            with os.fdopen(fd, "wb") as destination:
                while True:
                    chunk = source.read(_CHUNK_SIZE)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > self.max_bytes:
                        raise BlobTooLarge(f"O arquivo ultrapassa {self.max_bytes} bytes")
                    if len(prefix) < 16_384:
                        prefix.extend(chunk[: 16_384 - len(prefix)])
                    xml_scan = xml_scan_tail + chunk.lower()
                    has_xml_declaration = has_xml_declaration or any(
                        marker in xml_scan for marker in (b"<!doctype", b"<!entity")
                    )
                    xml_scan_tail = xml_scan[-16:]
                    digest.update(chunk)
                    destination.write(chunk)
                if total == 0:
                    raise UnsupportedBlob("O arquivo está vazio")
                destination.flush()
                os.fsync(destination.fileno())

            detected_mime = detect_supported_mime(bytes(prefix))
            if detected_mime == "application/xml" and has_xml_declaration:
                raise UnsupportedBlob("XML com DTD ou declarações de entidade não é aceito")
            sha256 = digest.hexdigest()
            storage_key = Path("blobs") / sha256[:2] / sha256[2:4] / f"{sha256}.bin"
            target = blob_root / sha256[:2] / sha256[2:4] / f"{sha256}.bin"
            for directory in (blob_root, blob_root / sha256[:2], target.parent):
                if directory.is_symlink():
                    raise BlobIntegrityError("A biblioteca não pode atravessar um link simbólico")
                directory.mkdir(parents=True, exist_ok=True, mode=0o700)
                directory.chmod(0o700)
            created = False
            try:
                # link() é atômico e falha se a chave já existe; os bytes não
                # substituem um blob existente nem sobrescrevem uma escrita concorrente.
                os.link(temporary_path, target)
                created = True
                _fsync_directory(target.parent)
            except FileExistsError:
                self._verify_path(target, expected_sha256=sha256, expected_size=total)
            return StoredBlob(
                sha256=sha256,
                size_bytes=total,
                detected_mime=detected_mime,
                storage_key=storage_key.as_posix(),
                path=target,
                created=created,
            )
        finally:
            temporary_path.unlink(missing_ok=True)

    def open(self, storage_key: str) -> BinaryIO:
        path = self._resolve_key(storage_key)
        if not path.is_file() or path.is_symlink():
            raise BlobIntegrityError("O blob não existe ou não é um arquivo regular")
        return path.open("rb")

    def open_verified(
        self, storage_key: str, expected_sha256: str, expected_size: int
    ) -> BinaryIO:
        """Confere o conteúdo persistido antes de entregá-lo ao consumidor."""
        if not self.verify(storage_key, expected_sha256, expected_size):
            raise BlobIntegrityError(
                "Os bytes guardados não passaram pela verificação de integridade"
            )
        return self.open(storage_key)

    def resolve_path(self, storage_key: str) -> Path:
        """Resolve uma chave apenas se o alvo for um arquivo regular existente."""
        path = self._resolve_key(storage_key)
        if not path.is_file() or path.is_symlink():
            raise BlobIntegrityError("O blob não existe ou não é um arquivo regular")
        return path

    def verify(self, storage_key: str, expected_sha256: str, expected_size: int) -> bool:
        path = self._resolve_key(storage_key)
        try:
            self._verify_path(path, expected_sha256=expected_sha256, expected_size=expected_size)
        except BlobIntegrityError:
            return False
        return True

    def _resolve_key(self, storage_key: str) -> Path:
        candidate = Path(storage_key)
        if candidate.is_absolute() or ".." in candidate.parts or "\\" in storage_key:
            raise BlobIntegrityError("storage_key inválida")
        if len(candidate.parts) != 4 or candidate.parts[0] != "blobs" or not candidate.name.endswith(".bin"):
            raise BlobIntegrityError("storage_key inválida")
        digest = candidate.name[:-4]
        if (
            not re.fullmatch(r"[0-9a-f]{64}", digest)
            or candidate.parts[1] != digest[:2]
            or candidate.parts[2] != digest[2:4]
        ):
            raise BlobIntegrityError("storage_key fora do formato SHA-256 esperado")
        unresolved = self.root / candidate
        cursor = self.root
        for segment in candidate.parts:
            cursor = cursor / segment
            if cursor.is_symlink():
                raise BlobIntegrityError("storage_key atravessa um link simbólico")
        resolved = unresolved.resolve(strict=False)
        if self.root not in resolved.parents:
            raise BlobIntegrityError("storage_key fora da biblioteca local")
        return resolved

    @staticmethod
    def _verify_path(path: Path, expected_sha256: str, expected_size: int) -> None:
        if path.is_symlink() or not path.is_file():
            raise BlobIntegrityError("O blob armazenado não é um arquivo regular")
        if path.stat().st_size != expected_size:
            raise BlobIntegrityError("O tamanho do blob diverge do registro")
        digest = hashlib.sha256()
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(_CHUNK_SIZE), b""):
                digest.update(chunk)
        if digest.hexdigest() != expected_sha256:
            raise BlobIntegrityError("O hash do blob diverge da chave endereçada")


def _fsync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


__all__ = [
    "BlobIntegrityError",
    "BlobReference",
    "BlobStoreError",
    "BlobTooLarge",
    "DocumentBlobStore",
    "DocumentBlobStorePort",
    "StoredBlob",
    "UnsupportedBlob",
    "detect_supported_mime",
]
