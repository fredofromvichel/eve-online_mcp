"""Schutz für schreibende Aktionen: Rate-Limit je Charakter und Liste der vom Server angelegten Fittings."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable

from eve_mcp.db import Database

WRITE_LIMIT_PER_MINUTE = 10
WRITE_WINDOW_SECONDS = 60.0

SCHEMA = """
CREATE TABLE IF NOT EXISTS mcp_fittings (
    character_id INTEGER NOT NULL, fitting_id INTEGER NOT NULL, name TEXT NOT NULL,
    created_at REAL NOT NULL, PRIMARY KEY (character_id, fitting_id)
);
"""


def ensure_schema(db: Database) -> None:
    db.executescript(SCHEMA)


class WriteRateLimited(Exception):
    def __init__(self, retry_after: float) -> None:
        super().__init__(f"Schreib-Limit erreicht, erneut in {retry_after:.0f} s")
        self.retry_after = retry_after


class WriteGuard:
    def __init__(self, db: Database, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._db = db
        self._clock = clock
        self._recent: dict[int, deque[float]] = {}

    def acquire(self, character_id: int) -> None:
        """Zählt eine Schreibaktion; wirft `WriteRateLimited`, wenn das Minuten-Kontingent erschöpft ist."""
        now = self._clock()
        recent = self._recent.setdefault(character_id, deque())
        while recent and now - recent[0] >= WRITE_WINDOW_SECONDS:
            recent.popleft()
        if len(recent) >= WRITE_LIMIT_PER_MINUTE:
            raise WriteRateLimited(WRITE_WINDOW_SECONDS - (now - recent[0]))
        recent.append(now)

    def remember_fitting(self, character_id: int, fitting_id: int, name: str) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO mcp_fittings (character_id, fitting_id, name, created_at) "
            "VALUES (?, ?, ?, ?)",
            (character_id, fitting_id, name, time.time()),
        )

    def own_fitting(self, character_id: int, fitting_id: int) -> str | None:
        """Name des Fittings, wenn dieser Server es angelegt hat, sonst None."""
        row = self._db.query_one(
            "SELECT name FROM mcp_fittings WHERE character_id = ? AND fitting_id = ?",
            (character_id, fitting_id),
        )
        return str(row["name"]) if row else None

    def forget_fitting(self, character_id: int, fitting_id: int) -> None:
        self._db.execute(
            "DELETE FROM mcp_fittings WHERE character_id = ? AND fitting_id = ?", (character_id, fitting_id)
        )
