from __future__ import annotations

from pathlib import Path

from eve_mcp.db import Database
from eve_mcp.httpcache import CacheEntry, HttpCache, ensure_schema, expiry_from_headers

NOW = 1_800_000_000.0  # fester Zeitpunkt für Tests


def test_expiry_prefers_expires_header() -> None:
    headers = {
        "Expires": "Fri, 15 Jan 2027 08:00:30 GMT",
        "Cache-Control": "public, max-age=999",
    }
    # 15.01.2027 08:00:30 UTC == NOW + 30
    assert expiry_from_headers(headers, NOW) == NOW + 30


def test_expiry_uses_max_age() -> None:
    assert expiry_from_headers({"cache-control": "public, max-age=300"}, NOW) == NOW + 300


def test_expiry_defaults_to_now() -> None:
    assert expiry_from_headers({}, NOW) == NOW
    assert expiry_from_headers({"Expires": "kaputt"}, NOW) == NOW


def test_roundtrip_put_get(tmp_path: Path) -> None:
    db = Database(tmp_path / "t.sqlite3")
    ensure_schema(db)
    cache = HttpCache(db)
    assert cache.get("k") is None
    entry = CacheEntry(body=b'{"a":1}', etag='"abc"', expires_at=NOW + 60, fetched_at=NOW, pages=3)
    cache.put("k", entry)
    assert cache.get("k") == entry


def test_prune_removes_old_entries(tmp_path: Path) -> None:
    db = Database(tmp_path / "t.sqlite3")
    ensure_schema(db)
    cache = HttpCache(db)
    cache.put("alt", CacheEntry(b"1", None, NOW - 10 * 86400, NOW - 10 * 86400, 1))
    cache.put("neu", CacheEntry(b"2", None, NOW + 60, NOW, 1))
    assert cache.prune(older_than=NOW - 7 * 86400) == 1
    assert cache.get("alt") is None
    assert cache.get("neu") is not None
