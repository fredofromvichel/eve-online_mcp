from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
import respx

from eve_mcp.config import Settings
from eve_mcp.db import Database
from eve_mcp.sde import SDE_TABLES, Sde, SdeNotReady, SdeSync, ensure_schema
from tests.sde_helpers import SDE_TEST_BASE, load_fixture_sde, manifest, mock_sde_routes


@pytest.fixture
def sde_settings(base_env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("SDE_BASE_URL", SDE_TEST_BASE)
    return Settings(_env_file=None)  # type: ignore[call-arg]


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = Database(tmp_path / "sde.sqlite3")
    ensure_schema(database)
    return database


@pytest.fixture
async def http() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient() as client:
        yield client


@pytest.fixture
def loaded(db: Database) -> Sde:
    load_fixture_sde(db)
    return Sde(db)


@respx.mock(assert_all_called=False)
async def test_sync_imports_tables_and_records_versions(
    respx_mock: respx.MockRouter, sde_settings: Settings, db: Database, http: httpx.AsyncClient
) -> None:
    mock_sde_routes(respx_mock)
    changed = await SdeSync(sde_settings, db, http).sync()
    assert sorted(changed) == sorted(SDE_TABLES)
    sde = Sde(db)
    assert sde.is_ready()
    thorax = sde.get_type(627)
    assert thorax is not None
    assert thorax.name == "Thorax"
    assert thorax.group_name == "Cruiser"
    assert thorax.category_name == "Ship"
    assert sde.release() == "fixture"


class StopLoop(Exception):
    pass


async def test_failed_first_sync_is_retried_soon(
    sde_settings: Settings, db: Database, http: httpx.AsyncClient
) -> None:
    """Scheitert der erste Import (z. B. Netz beim Start noch nicht da), nicht 6 h warten."""
    delays: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        delays.append(seconds)
        if len(delays) == 3:
            raise StopLoop

    with respx.mock(assert_all_called=False) as router:
        routes = mock_sde_routes(router)
        routes["latest"].side_effect = [
            httpx.Response(503),
            httpx.Response(503),
            *[httpx.Response(200, json=manifest())] * 5,
        ]
        with pytest.raises(StopLoop):
            await SdeSync(sde_settings, db, http, sleep=fake_sleep).run_forever()
    assert delays[0] <= 120
    assert delays[1] <= 300
    assert delays[1] > delays[0]
    assert delays[2] == sde_settings.sde_refresh_hours * 3600
    assert Sde(db).is_ready()


async def test_second_sync_skips_unchanged_tables(
    sde_settings: Settings, db: Database, http: httpx.AsyncClient
) -> None:
    with respx.mock(assert_all_called=False) as router:
        routes = mock_sde_routes(router)
        await SdeSync(sde_settings, db, http).sync()
        calls_after_first = routes["types"].call_count
        assert await SdeSync(sde_settings, db, http).sync() == []
        assert routes["types"].call_count == calls_after_first
        assert routes["latest"].call_count == 2


async def test_failed_download_keeps_old_data(
    sde_settings: Settings, db: Database, http: httpx.AsyncClient
) -> None:
    load_fixture_sde(db)
    changed_manifest = manifest()
    changed_manifest["tables"]["types"]["version"] = "fixture-types-2"
    with respx.mock(assert_all_called=False) as router:
        router.get(f"{SDE_TEST_BASE}/").mock(return_value=httpx.Response(200, json=changed_manifest))
        router.get(changed_manifest["tables"]["types"]["jsonl"]["url"]).mock(return_value=httpx.Response(500))
        assert await SdeSync(sde_settings, db, http).sync() == []
    sde = Sde(db)
    assert sde.get_type(627) is not None
    assert list(sde_settings.data_dir.glob("sde-*")) == []  # keine Temp-Dateien zurückgelassen
    row = db.query_one("SELECT version FROM sde_meta WHERE table_name = 'types'")
    assert row is not None
    assert row["version"] == "fixture-types-1"


async def test_broken_line_keeps_old_data(
    sde_settings: Settings, db: Database, http: httpx.AsyncClient
) -> None:
    load_fixture_sde(db)
    changed_manifest = manifest()
    changed_manifest["tables"]["types"]["version"] = "fixture-types-2"
    with respx.mock(assert_all_called=False) as router:
        router.get(f"{SDE_TEST_BASE}/").mock(return_value=httpx.Response(200, json=changed_manifest))
        router.get(changed_manifest["tables"]["types"]["jsonl"]["url"]).mock(
            return_value=httpx.Response(200, content=b'{"typeID": 1, "name": {"en": "X"}}\n{kaputt\n')
        )
        assert await SdeSync(sde_settings, db, http).sync() == []
    assert Sde(db).get_type(627) is not None


def test_find_types_case_insensitive(loaded: Sde) -> None:
    found = loaded.find_types(["heavy ion blaster i", "Gibt Es Nicht"])
    assert set(found) == {"heavy ion blaster i"}
    assert found["heavy ion blaster i"].type_id == 569


def test_search_types(loaded: Sde) -> None:
    names = [t.name for t in loaded.search_types("hybrid")]
    assert "Medium Hybrid Turret" in names


def test_type_attributes_and_attribute_names(loaded: Sde) -> None:
    attrs = loaded.type_attributes(569)
    assert attrs[182] == 3304  # requiredSkill1 = Medium Hybrid Turret
    info = loaded.get_attributes([182, 30])
    assert info[182].name == "requiredSkill1"
    assert info[30].display_name == "Powergrid Usage"
    assert info[30].unit_name == "MW"


def test_system_with_region(loaded: Sde) -> None:
    jita = loaded.get_system(30000142)
    assert jita is not None
    assert jita.name == "Jita"
    assert jita.region_name == "The Forge"
    assert jita.constellation_name == "Kimotoro"
    assert jita.security == pytest.approx(0.945913, abs=1e-6)
    assert loaded.find_system("jita") == jita


def test_region_lookup(loaded: Sde) -> None:
    region = loaded.find_region("the forge")
    assert region is not None
    assert region.region_id == 10000002
    assert loaded.get_region(10000002) == region


def test_stations_in_system(loaded: Sde) -> None:
    assert 60003760 in loaded.stations_in_system(30000142)


def test_not_ready_raises(db: Database) -> None:
    sde = Sde(db)
    assert not sde.is_ready()
    with pytest.raises(SdeNotReady):
        sde.get_type(34)


def test_type_effects(loaded: Sde) -> None:
    assert {12, 16} <= loaded.type_effects(569)  # Heavy Ion Blaster I: hiPower, online
    assert 2663 in loaded.type_effects(31047)  # Rig
    assert loaded.type_effects(34) == frozenset()  # Tritanium ohne Dogma-Eintrag


def test_old_schema_without_effects_forces_dogma_reimport(tmp_path: Path) -> None:
    """Bestehende Datenbank aus Version 0.1 ohne Effekt-Spalte: typeDogma muss neu geladen werden."""
    database = Database(tmp_path / "old.sqlite3")
    ensure_schema(database)
    load_fixture_sde(database)
    database.execute("ALTER TABLE sde_type_dogma DROP COLUMN effects")
    ensure_schema(database)
    columns = {r["name"] for r in database.query("PRAGMA table_info(sde_type_dogma)")}
    assert "effects" in columns
    stored = {r["table_name"] for r in database.query("SELECT table_name FROM sde_meta")}
    assert "typeDogma" not in stored
    assert "types" in stored
    assert Sde(database).is_ready() is False
