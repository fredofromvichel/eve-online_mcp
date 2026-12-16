"""Hilfen, um den SDE-Testauszug zu laden oder per respx auszuliefern."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import respx

from eve_mcp.db import Database
from eve_mcp.sde import SDE_TABLES, ensure_schema, import_table

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "sde"
SDE_TEST_BASE = "https://sde.test/tranquility/latest"


def manifest() -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURE_DIR / "latest.json").read_text(encoding="utf-8"))
    return data


def load_fixture_sde(db: Database) -> None:
    """Importiert alle Fixture-Tabellen direkt (ohne HTTP)."""
    ensure_schema(db)
    tables = manifest()["tables"]
    for table in SDE_TABLES:
        with (FIXTURE_DIR / f"{table}.jsonl").open(encoding="utf-8") as lines:
            import_table(db, table, lines, version=tables[table]["version"], release="fixture")


def mock_sde_routes(router: respx.MockRouter) -> dict[str, respx.Route]:
    """Liefert latest/ und alle JSONL-Dateien aus den Fixtures aus."""
    routes = {
        "latest": router.get(f"{SDE_TEST_BASE}/").mock(return_value=httpx.Response(200, json=manifest()))
    }
    for table, info in manifest()["tables"].items():
        body = (FIXTURE_DIR / f"{table}.jsonl").read_bytes()
        routes[table] = router.get(info["jsonl"]["url"]).mock(
            return_value=httpx.Response(200, content=body, headers={"Content-Type": "application/jsonl"})
        )
    return routes
