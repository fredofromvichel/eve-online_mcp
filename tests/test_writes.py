from __future__ import annotations

from pathlib import Path

import pytest

from eve_mcp.db import Database
from eve_mcp.writes import WRITE_LIMIT_PER_MINUTE, WriteGuard, WriteRateLimited, ensure_schema


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def guard(tmp_path: Path) -> tuple[WriteGuard, Clock]:
    db = Database(tmp_path / "w.sqlite3")
    ensure_schema(db)
    clock = Clock()
    return WriteGuard(db, clock=clock), clock


def test_rate_limit_per_character(guard: tuple[WriteGuard, Clock]) -> None:
    writes, clock = guard
    assert WRITE_LIMIT_PER_MINUTE == 10
    for _ in range(10):
        writes.acquire(2100000001)
    with pytest.raises(WriteRateLimited) as err:
        writes.acquire(2100000001)
    assert 0 < err.value.retry_after <= 60
    writes.acquire(2100000002)  # anderer Charakter hat ein eigenes Kontingent
    clock.now += 60.1
    writes.acquire(2100000001)


def test_remembers_only_own_fittings(guard: tuple[WriteGuard, Clock]) -> None:
    writes, _ = guard
    writes.remember_fitting(2100000001, 501, "Testfit")
    assert writes.own_fitting(2100000001, 501) == "Testfit"
    assert writes.own_fitting(2100000001, 502) is None
    assert writes.own_fitting(2100000002, 501) is None
    writes.forget_fitting(2100000001, 501)
    assert writes.own_fitting(2100000001, 501) is None
