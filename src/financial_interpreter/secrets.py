from __future__ import annotations

import subprocess
from typing import Protocol


class SecretStore(Protocol):
    def get(self, key: str) -> str | None: ...

    def set(self, key: str, value: str) -> None: ...

    def delete(self, key: str) -> None: ...


class MacOSKeychain:
    """Armazena segredos no Keychain usando o utilitário nativo do macOS."""

    service = "financial-interpreter"

    def get(self, key: str) -> str | None:
        try:
            result = subprocess.run(
                ["security", "find-generic-password", "-s", self.service, "-a", key, "-w"],
                capture_output=True,
                text=True,
                check=False,
            )
        except FileNotFoundError:
            return None
        return result.stdout.strip() if result.returncode == 0 else None

    def set(self, key: str, value: str) -> None:
        subprocess.run(
            ["security", "add-generic-password", "-U", "-s", self.service, "-a", key, "-w", value],
            check=True,
            capture_output=True,
            text=True,
        )

    def delete(self, key: str) -> None:
        subprocess.run(
            ["security", "delete-generic-password", "-s", self.service, "-a", key],
            check=False,
            capture_output=True,
            text=True,
        )


class MemorySecretStore:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def get(self, key: str) -> str | None:
        return self.values.get(key)

    def set(self, key: str, value: str) -> None:
        self.values[key] = value

    def delete(self, key: str) -> None:
        self.values.pop(key, None)
