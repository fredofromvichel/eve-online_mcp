"""Verschlüsselung der Refresh-Tokens (Fernet, Schlüssel aus der Umgebung)."""

from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken


class TokenDecryptError(Exception):
    """Gespeicherter Token lässt sich nicht entschlüsseln (z. B. Schlüssel gewechselt)."""


class TokenCipher:
    def __init__(self, key: str) -> None:
        self._fernet = Fernet(key.encode())

    def encrypt(self, text: str) -> bytes:
        return self._fernet.encrypt(text.encode())

    def decrypt(self, blob: bytes) -> str:
        try:
            return self._fernet.decrypt(blob).decode()
        except InvalidToken as exc:
            raise TokenDecryptError("Token konnte nicht entschlüsselt werden") from exc
