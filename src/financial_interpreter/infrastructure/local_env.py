"""Atomic secret updates to ignored local dotenv files, without printing values."""

from __future__ import annotations

import fcntl
import os
import re
import subprocess
import tempfile
from pathlib import Path

from dotenv import dotenv_values, set_key


class LocalEnvError(ValueError):
    pass


def _validate_target(path: Path) -> Path:
    path = path.expanduser().absolute()
    if path.is_symlink() or path.parent.resolve() != path.parent:
        raise LocalEnvError("O destino não pode atravessar links simbólicos")
    if (
        not (path.name == ".env" or path.name.startswith(".env."))
        or path.name == ".env.example"
    ):
        raise LocalEnvError("Use um arquivo .env local, nunca .env.example")
    tracked = subprocess.run(
        ["git", "ls-files", "--error-unmatch", "--", path.name],
        cwd=path.parent,
        capture_output=True,
        check=False,
    )
    ignored = subprocess.run(
        ["git", "check-ignore", "--quiet", "--", path.name],
        cwd=path.parent,
        capture_output=True,
        check=False,
    )
    if tracked.returncode != 1 or ignored.returncode != 0:
        raise LocalEnvError(
            "O arquivo precisa estar ignorado pelo Git e não versionado"
        )
    if path.exists() and not path.is_file():
        raise LocalEnvError("O destino precisa ser um arquivo regular")
    return path


def _validate_key(key: str) -> None:
    if not re.fullmatch(r"[A-Z][A-Z0-9_]*", key) or key.startswith(
        ("VITE_", "NEXT_PUBLIC_", "PUBLIC_")
    ):
        raise LocalEnvError("Use uma variável privada do backend")


def upsert_local_secret(path: Path, key: str, value: str) -> None:
    """Preserve other settings; lock, write at 0600, fsync, and replace atomically."""
    _validate_key(key)
    if (
        not isinstance(value, str)
        or not value
        or any(c in value for c in "\x00\r\n")
        or "${" in value
    ):
        raise LocalEnvError("O segredo precisa ser texto não vazio em uma única linha")
    if "PRIVATE KEY-----" in value:
        raise LocalEnvError(
            "Chaves privadas devem ficar em arquivo protegido, não no dotenv"
        )
    path = _validate_target(path)
    lock_fd = os.open(
        str(path) + ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
    )
    with os.fdopen(lock_fd, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        _validate_target(path)
        fd, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as target:
                if path.exists():
                    target.write(path.read_text(encoding="utf-8"))
            set_key(temporary, key, value, quote_mode="always")
            os.chmod(temporary, 0o600)
            with open(temporary, "rb") as target:
                os.fsync(target.fileno())
            os.replace(temporary, path)
            directory_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            Path(temporary).unlink(missing_ok=True)


def local_secret_status(path: Path, keys: list[str]) -> dict[str, bool]:
    path = _validate_target(path)
    for key in keys:
        _validate_key(key)
    values = dotenv_values(path, interpolate=False) if path.exists() else {}
    return {key: bool(values.get(key)) for key in keys}
