"""SQLite-gestützter HTTP-Cache mit `Expires`/`ETag` (SPEC §4.3)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from email.utils import parsedate_to_datetime

from eve_mcp.db import Database

SCHEMA = """
CREATE TABLE IF NOT EXISTS http_cache (
    key TEXT PRIMARY KEY,
    body BLOB NOT NULL,
    etag TEXT,
    expires_at REAL NOT NULL,
    fetched_at REAL NOT NULL,
    pages INTEGER NOT NULL DEFAULT 1
);
"""

_MAX_AGE_RE = re.compile(r"max-age\s*=\s*(\d+)", re.IGNORECASE)


@dataclass(frozen=True)
class CacheEntry:
    body: bytes
    etag: str | None
    expires_at: float
    fetched_at: float
    pages: int = 1


def ensure_schema(db: Database) -> None:
    db.executescript(SCHEMA)


def _header(headers: Mapping[str, str], name: str) -> str | None:
    lower = name.lower()
    for key, value in headers.items():
        if key.lower() == lower:
            return value
    return None


def expiry_from_headers(headers: Mapping[str, str], now: float) -> float:
    """Ablaufzeitpunkt: `Expires`, sonst `Cache-Control: max-age`, sonst sofort."""
    expires = _header(headers, "Expires")
    if expires:
        try:
            return parsedate_to_datetime(expires).timestamp()
        except (TypeError, ValueError, IndexError):
            pass
    cache_control = _header(headers, "Cache-Control")
    if cache_control:
        match = _MAX_AGE_RE.search(cache_control)
        if match:
            return now + int(match.group(1))
    return now


class HttpCache:
    def __init__(self, db: Database) -> None:
        self._db = db

    def get(self, key: str) -> CacheEntry | None:
        row = self._db.query_one(
            "SELECT body, etag, expires_at, fetched_at, pages FROM http_cache WHERE key = ?", (key,)
        )
        if row is None:
            return None
        return CacheEntry(
            body=bytes(row["body"]),
            etag=row["etag"],
            expires_at=float(row["expires_at"]),
            fetched_at=float(row["fetched_at"]),
            pages=int(row["pages"]),
        )

    def put(self, key: str, entry: CacheEntry) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO http_cache (key, body, etag, expires_at, fetched_at, pages) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (key, entry.body, entry.etag, entry.expires_at, entry.fetched_at, entry.pages),
        )

    def prune(self, older_than: float) -> int:
        """Löscht Einträge, die vor `older_than` abgelaufen sind. Liefert die Anzahl."""
        count_row = self._db.query_one(
            "SELECT COUNT(*) AS n FROM http_cache WHERE expires_at < ?", (older_than,)
        )
        self._db.execute("DELETE FROM http_cache WHERE expires_at < ?", (older_than,))
        return int(count_row["n"]) if count_row else 0
