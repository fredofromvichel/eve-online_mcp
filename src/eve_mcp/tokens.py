"""Token-Speicher: Refresh-Tokens verschlüsselt in SQLite, Access-Tokens nur im Speicher."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, Protocol

from eve_mcp.crypto import TokenCipher, TokenDecryptError
from eve_mcp.db import Database
from eve_mcp.esi import TokenUnavailable
from eve_mcp.sso import SCOPES, InvalidGrant, SsoError, TokenSet

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS characters (
    character_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    refresh_token BLOB NOT NULL,
    scopes TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ok',
    last_error TEXT,
    updated_at REAL NOT NULL
);
"""

EXPIRY_MARGIN_SECONDS = 60
LOGIN_HINT = "bitte im Browser /auth/login aufrufen und den Charakter neu anmelden"


def ensure_schema(db: Database) -> None:
    db.executescript(SCHEMA)


class Refresher(Protocol):
    async def refresh(self, refresh_token: str) -> TokenSet: ...


class CharacterAuthError(Exception):
    """Für den Charakter liegt kein gültiger Login vor."""


@dataclass(frozen=True)
class StoredCharacter:
    character_id: int
    name: str
    scopes: tuple[str, ...]
    status: Literal["ok", "invalid"]
    updated_at: datetime
    last_error: str | None


class TokenStore:
    def __init__(
        self, db: Database, cipher: TokenCipher, sso: Refresher, *, clock: Callable[[], float] = time.time
    ) -> None:
        self._db = db
        self._cipher = cipher
        self._sso = sso
        self._clock = clock
        self._access: dict[int, tuple[str, float]] = {}
        self._locks: dict[int, asyncio.Lock] = {}

    def save(self, tokens: TokenSet) -> None:
        self._db.execute(
            "INSERT INTO characters "
            "(character_id, name, refresh_token, scopes, status, last_error, updated_at) "
            "VALUES (?, ?, ?, ?, 'ok', NULL, ?) "
            "ON CONFLICT(character_id) DO UPDATE SET name = excluded.name, "
            "refresh_token = excluded.refresh_token, scopes = excluded.scopes, status = 'ok', "
            "last_error = NULL, updated_at = excluded.updated_at",
            (
                tokens.character_id,
                tokens.character_name,
                self._cipher.encrypt(tokens.refresh_token),
                " ".join(tokens.scopes),
                self._clock(),
            ),
        )
        self._access[tokens.character_id] = (tokens.access_token, tokens.expires_at)

    def mark_invalid(self, character_id: int, reason: str) -> None:
        self._access.pop(character_id, None)
        self._db.execute(
            "UPDATE characters SET status = 'invalid', last_error = ?, updated_at = ? WHERE character_id = ?",
            (reason, self._clock(), character_id),
        )

    def get(self, character_id: int) -> StoredCharacter | None:
        row = self._db.query_one(
            "SELECT character_id, name, scopes, status, last_error, updated_at FROM characters "
            "WHERE character_id = ?",
            (character_id,),
        )
        return _to_character(row) if row else None

    def list_characters(self) -> list[StoredCharacter]:
        rows = self._db.query(
            "SELECT character_id, name, scopes, status, last_error, updated_at FROM characters ORDER BY name"
        )
        return [_to_character(r) for r in rows]

    def missing_scopes(self, character_id: int) -> list[str]:
        stored = self.get(character_id)
        have = set(stored.scopes) if stored else set()
        return [s for s in SCOPES if s not in have]

    async def access_token(self, character_id: int) -> str:
        cached = self._fresh_access(character_id)
        if cached is not None:
            return cached
        lock = self._locks.setdefault(character_id, asyncio.Lock())
        async with lock:
            cached = self._fresh_access(character_id)
            if cached is not None:
                return cached
            return await self._refresh(character_id)

    # ------------------------------------------------------------------ internals

    def _fresh_access(self, character_id: int) -> str | None:
        entry = self._access.get(character_id)
        if entry and self._clock() < entry[1] - EXPIRY_MARGIN_SECONDS:
            return entry[0]
        return None

    async def _refresh(self, character_id: int) -> str:
        row = self._db.query_one(
            "SELECT name, refresh_token, status FROM characters WHERE character_id = ?", (character_id,)
        )
        if row is None:
            raise CharacterAuthError(f"Charakter {character_id} ist nicht angemeldet – {LOGIN_HINT}.")
        if row["status"] == "invalid":
            raise CharacterAuthError(f"Der Login von {row['name']} ist ungültig – {LOGIN_HINT}.")
        try:
            refresh_token = self._cipher.decrypt(bytes(row["refresh_token"]))
        except TokenDecryptError as exc:
            self.mark_invalid(character_id, "Token nicht entschlüsselbar (Schlüssel geändert?)")
            raise CharacterAuthError(
                f"Der gespeicherte Login von {row['name']} ist nicht lesbar – {LOGIN_HINT}."
            ) from exc
        try:
            tokens = await self._sso.refresh(refresh_token)
        except InvalidGrant as exc:
            self.mark_invalid(character_id, "Refresh-Token ungültig (z. B. Passwortwechsel)")
            log.warning("Refresh-Token für Charakter %s ungültig", character_id)
            raise CharacterAuthError(f"Der Login von {row['name']} ist abgelaufen – {LOGIN_HINT}.") from exc
        except SsoError as exc:
            log.warning("Token-Erneuerung für Charakter %s fehlgeschlagen: %s", character_id, exc)
            raise TokenUnavailable(
                f"EVE-SSO ist gerade gestört, der Login konnte nicht erneuert werden ({exc}). "
                "Bitte in einigen Minuten erneut versuchen."
            ) from exc
        if tokens.character_id != character_id:
            raise CharacterAuthError("SSO lieferte einen Token für einen anderen Charakter")
        self.save(tokens)  # speichert auch einen rotierten Refresh-Token
        return tokens.access_token


def _to_character(row: sqlite3.Row) -> StoredCharacter:
    return StoredCharacter(
        character_id=int(row["character_id"]),
        name=str(row["name"]),
        scopes=tuple(str(row["scopes"]).split()),
        status="invalid" if row["status"] == "invalid" else "ok",
        updated_at=datetime.fromtimestamp(float(row["updated_at"]), UTC),
        last_error=row["last_error"],
    )
