"""Statische Spieldaten (SDE) aus sde.evetech.net, lokal in SQLite (DESIGN.md §8)."""

from __future__ import annotations

import asyncio
import json
import logging
import tempfile
import time
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from eve_mcp.config import Settings
from eve_mcp.db import Database

log = logging.getLogger(__name__)

# Wartezeiten (s) nach fehlgeschlagenen Importen, solange die SDE noch nicht vollständig ist
RETRY_DELAYS: tuple[float, ...] = (60, 120, 300, 600)

SDE_TABLES: tuple[str, ...] = (
    "types",
    "typeDogma",
    "groups",
    "categories",
    "dogmaAttributes",
    "dogmaUnits",
    "mapSolarSystems",
    "mapConstellations",
    "mapRegions",
    "npcStations",
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS sde_meta (
    table_name TEXT PRIMARY KEY, version TEXT NOT NULL, release TEXT, imported_at REAL
);
CREATE TABLE IF NOT EXISTS sde_types (
    type_id INTEGER PRIMARY KEY, name TEXT NOT NULL, name_lower TEXT NOT NULL, group_id INTEGER,
    published INTEGER NOT NULL, volume REAL, market_group_id INTEGER
);
CREATE INDEX IF NOT EXISTS sde_types_name ON sde_types(name_lower);
CREATE TABLE IF NOT EXISTS sde_type_dogma (
    type_id INTEGER PRIMARY KEY, attributes TEXT NOT NULL, effects TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS sde_groups (
    group_id INTEGER PRIMARY KEY, name TEXT NOT NULL, category_id INTEGER, published INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS sde_categories (
    category_id INTEGER PRIMARY KEY, name TEXT NOT NULL, published INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS sde_attributes (
    attribute_id INTEGER PRIMARY KEY, name TEXT NOT NULL, display_name TEXT, unit_id INTEGER,
    high_is_good INTEGER, published INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS sde_units (unit_id INTEGER PRIMARY KEY, name TEXT, display_name TEXT);
CREATE TABLE IF NOT EXISTS sde_systems (
    system_id INTEGER PRIMARY KEY, name TEXT NOT NULL, name_lower TEXT NOT NULL, security REAL NOT NULL,
    constellation_id INTEGER, region_id INTEGER
);
CREATE INDEX IF NOT EXISTS sde_systems_name ON sde_systems(name_lower);
CREATE TABLE IF NOT EXISTS sde_constellations (
    constellation_id INTEGER PRIMARY KEY, name TEXT NOT NULL, region_id INTEGER
);
CREATE TABLE IF NOT EXISTS sde_regions (
    region_id INTEGER PRIMARY KEY, name TEXT NOT NULL, name_lower TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS sde_regions_name ON sde_regions(name_lower);
CREATE TABLE IF NOT EXISTS sde_stations (
    station_id INTEGER PRIMARY KEY, system_id INTEGER NOT NULL, type_id INTEGER, owner_id INTEGER
);
CREATE INDEX IF NOT EXISTS sde_stations_system ON sde_stations(system_id);
"""

Row = tuple[Any, ...]


def ensure_schema(db: Database) -> None:
    db.executescript(SCHEMA)
    columns = {row["name"] for row in db.query("PRAGMA table_info(sde_type_dogma)")}
    if "effects" not in columns:
        # Datenbank aus Version 0.1: Effekte fehlen, typeDogma beim nächsten Sync neu laden
        with db.transaction() as conn:
            conn.execute("ALTER TABLE sde_type_dogma ADD COLUMN effects TEXT NOT NULL DEFAULT '[]'")
            conn.execute("DELETE FROM sde_meta WHERE table_name = 'typeDogma'")


def _en(value: Any) -> str | None:
    if isinstance(value, dict):
        text = value.get("en")
        return str(text) if text is not None else None
    return str(value) if value is not None else None


def _type_row(r: dict[str, Any]) -> Row | None:
    name = _en(r.get("name"))
    if not name:
        return None
    return (
        r["typeID"],
        name,
        name.lower(),
        r.get("groupID"),
        int(bool(r.get("published"))),
        r.get("volume"),
        r.get("marketGroupID"),
    )


def _dogma_row(r: dict[str, Any]) -> Row:
    attrs = {str(a["attributeID"]): a["value"] for a in r.get("dogmaAttributes", [])}
    effects = sorted(int(e["effectID"]) for e in r.get("dogmaEffects", []))
    return (r["typeID"], json.dumps(attrs), json.dumps(effects))


def _group_row(r: dict[str, Any]) -> Row:
    return (r["groupID"], _en(r.get("name")) or "", r.get("categoryID"), int(bool(r.get("published"))))


def _category_row(r: dict[str, Any]) -> Row:
    return (r["categoryID"], _en(r.get("name")) or "", int(bool(r.get("published"))))


def _attribute_row(r: dict[str, Any]) -> Row:
    return (
        r["attributeID"],
        r.get("name") or "",
        _en(r.get("displayName")),
        r.get("unitID"),
        int(bool(r.get("highIsGood"))),
        int(bool(r.get("published"))),
    )


def _unit_row(r: dict[str, Any]) -> Row:
    return (r["unitID"], r.get("name"), _en(r.get("displayName")))


def _system_row(r: dict[str, Any]) -> Row:
    name = _en(r.get("name")) or str(r["solarSystemID"])
    return (
        r["solarSystemID"],
        name,
        name.lower(),
        float(r.get("securityStatus", 0.0)),
        r.get("constellationID"),
        r.get("regionID"),
    )


def _constellation_row(r: dict[str, Any]) -> Row:
    return (r["constellationID"], _en(r.get("name")) or "", r.get("regionID"))


def _region_row(r: dict[str, Any]) -> Row:
    name = _en(r.get("name")) or str(r["regionID"])
    return (r["regionID"], name, name.lower())


def _station_row(r: dict[str, Any]) -> Row:
    return (r["stationID"], r["solarSystemID"], r.get("typeID"), r.get("ownerID"))


@dataclass(frozen=True)
class _TableSpec:
    sql_table: str
    columns: tuple[str, ...]
    convert: Callable[[dict[str, Any]], Row | None]


TABLE_SPECS: dict[str, _TableSpec] = {
    "types": _TableSpec(
        "sde_types",
        ("type_id", "name", "name_lower", "group_id", "published", "volume", "market_group_id"),
        _type_row,
    ),
    "typeDogma": _TableSpec("sde_type_dogma", ("type_id", "attributes", "effects"), _dogma_row),
    "groups": _TableSpec("sde_groups", ("group_id", "name", "category_id", "published"), _group_row),
    "categories": _TableSpec("sde_categories", ("category_id", "name", "published"), _category_row),
    "dogmaAttributes": _TableSpec(
        "sde_attributes",
        ("attribute_id", "name", "display_name", "unit_id", "high_is_good", "published"),
        _attribute_row,
    ),
    "dogmaUnits": _TableSpec("sde_units", ("unit_id", "name", "display_name"), _unit_row),
    "mapSolarSystems": _TableSpec(
        "sde_systems",
        ("system_id", "name", "name_lower", "security", "constellation_id", "region_id"),
        _system_row,
    ),
    "mapConstellations": _TableSpec(
        "sde_constellations", ("constellation_id", "name", "region_id"), _constellation_row
    ),
    "mapRegions": _TableSpec("sde_regions", ("region_id", "name", "name_lower"), _region_row),
    "npcStations": _TableSpec(
        "sde_stations", ("station_id", "system_id", "type_id", "owner_id"), _station_row
    ),
}


def import_table(
    db: Database,
    table: str,
    lines: Iterable[str],
    *,
    version: str | None = None,
    release: str | None = None,
    now: float | None = None,
) -> int:
    """Ersetzt den Inhalt einer SDE-Tabelle atomar. Liefert die Anzahl importierter Zeilen.

    Erst werden alle Zeilen geparst (ohne DB-Sperre), dann in einer Transaktion geschrieben.
    Eine fehlerhafte Zeile bricht den Import ab, die alten Daten bleiben erhalten.
    """
    spec = TABLE_SPECS[table]
    rows: list[Row] = []
    for line in lines:
        if not line.strip():
            continue
        row = spec.convert(json.loads(line))
        if row is not None:
            rows.append(row)
    placeholders = ", ".join("?" for _ in spec.columns)
    insert = f"INSERT INTO {spec.sql_table} ({', '.join(spec.columns)}) VALUES ({placeholders})"  # noqa: S608
    with db.transaction() as conn:
        conn.execute(f"DELETE FROM {spec.sql_table}")  # noqa: S608 - Tabellenname aus fester Liste
        conn.executemany(insert, rows)
        if version is not None:
            conn.execute(
                "INSERT OR REPLACE INTO sde_meta (table_name, version, release, imported_at) "
                "VALUES (?, ?, ?, ?)",
                (table, version, release, now if now is not None else time.time()),
            )
    return len(rows)


class SdeNotReady(Exception):
    """Die statischen Daten sind (noch) nicht geladen."""

    def __init__(self) -> None:
        super().__init__("Statische Daten werden noch geladen, bitte in ca. 1 Minute erneut versuchen.")


class SdeSync:
    """Lädt geänderte SDE-Tabellen herunter und importiert sie."""

    def __init__(
        self,
        settings: Settings,
        db: Database,
        http: httpx.AsyncClient,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._settings = settings
        self._db = db
        self._http = http
        self._sleep = sleep

    def _stored_version(self, table: str) -> str | None:
        row = self._db.query_one("SELECT version FROM sde_meta WHERE table_name = ?", (table,))
        return str(row["version"]) if row else None

    async def sync(self) -> list[str]:
        headers = {"User-Agent": self._settings.user_agent}
        response = await self._http.get(
            f"{self._settings.sde_base_url}/", headers=headers, follow_redirects=True, timeout=30.0
        )
        response.raise_for_status()
        manifest = response.json()
        release = manifest.get("release")
        tables = manifest.get("tables", {})
        changed: list[str] = []
        for table in SDE_TABLES:
            info = tables.get(table)
            if not info:
                log.warning("SDE-Tabelle %s fehlt im Release %s", table, release)
                continue
            version = info.get("version")
            if version and version == self._stored_version(table):
                continue
            try:
                count = await self._download_and_import(table, info["jsonl"]["url"], version, release)
            except (httpx.HTTPError, ValueError, KeyError) as exc:
                log.warning("SDE-Tabelle %s konnte nicht geladen werden: %s", table, exc)
                continue
            log.info("SDE-Tabelle %s importiert (%d Einträge, Release %s)", table, count, release)
            changed.append(table)
        return changed

    async def _download_and_import(self, table: str, url: str, version: str, release: str | None) -> int:
        headers = {"User-Agent": self._settings.user_agent}
        with tempfile.NamedTemporaryFile(
            "wb", dir=self._settings.data_dir, prefix=f"sde-{table}-", suffix=".jsonl", delete=False
        ) as tmp:
            path = Path(tmp.name)
        try:
            with path.open("wb") as out:  # noqa: ASYNC230 - kurze Schreibvorgänge je Block
                async with self._http.stream(
                    "GET", url, headers=headers, follow_redirects=True, timeout=120.0
                ) as response:
                    response.raise_for_status()
                    async for chunk in response.aiter_bytes():
                        out.write(chunk)
            return await asyncio.to_thread(self._import_file, table, path, version, release)
        finally:
            await asyncio.to_thread(path.unlink, missing_ok=True)

    def _import_file(self, table: str, path: Path, version: str, release: str | None) -> int:
        with path.open(encoding="utf-8") as lines:
            return import_table(self._db, table, lines, version=version, release=release)

    async def run_forever(self) -> None:
        """Synchronisiert regelmäßig; solange die SDE unvollständig ist, mit kurzen Wiederholungen."""
        failures = 0
        while True:
            try:
                await self.sync()
            except Exception:
                log.exception("SDE-Synchronisation fehlgeschlagen")
            if Sde(self._db).is_ready():
                failures = 0
                delay = self._settings.sde_refresh_hours * 3600.0
            else:
                delay = RETRY_DELAYS[min(failures, len(RETRY_DELAYS) - 1)]
                failures += 1
                log.warning("Statische Daten unvollständig, neuer Versuch in %d s", delay)
            await self._sleep(delay)


@dataclass(frozen=True)
class SdeType:
    type_id: int
    name: str
    group_id: int | None
    group_name: str | None
    category_id: int | None
    category_name: str | None
    published: bool
    volume: float | None
    market_group_id: int | None


@dataclass(frozen=True)
class SdeAttribute:
    attribute_id: int
    name: str
    display_name: str | None
    unit_name: str | None
    high_is_good: bool


@dataclass(frozen=True)
class SdeSystem:
    system_id: int
    name: str
    security: float
    constellation_id: int | None
    constellation_name: str | None
    region_id: int | None
    region_name: str | None


@dataclass(frozen=True)
class SdeRegion:
    region_id: int
    name: str


_TYPE_SELECT = """
SELECT t.type_id, t.name, t.group_id, g.name AS group_name, g.category_id, c.name AS category_name,
       t.published, t.volume, t.market_group_id
FROM sde_types t
LEFT JOIN sde_groups g ON g.group_id = t.group_id
LEFT JOIN sde_categories c ON c.category_id = g.category_id
"""

_SYSTEM_SELECT = """
SELECT s.system_id, s.name, s.security, s.constellation_id, k.name AS constellation_name,
       s.region_id, r.name AS region_name
FROM sde_systems s
LEFT JOIN sde_constellations k ON k.constellation_id = s.constellation_id
LEFT JOIN sde_regions r ON r.region_id = s.region_id
"""

_CHUNK = 500
_READY_SQL = (
    "SELECT COUNT(*) AS n FROM sde_meta "  # noqa: S608 - nur Platzhalter, Werte als Parameter
    f"WHERE table_name IN ({', '.join('?' for _ in SDE_TABLES)})"
)


def _chunks(values: Sequence[Any]) -> Iterable[Sequence[Any]]:
    for start in range(0, len(values), _CHUNK):
        yield values[start : start + _CHUNK]


def _to_type(row: Any) -> SdeType:
    return SdeType(
        type_id=int(row["type_id"]),
        name=row["name"],
        group_id=row["group_id"],
        group_name=row["group_name"],
        category_id=row["category_id"],
        category_name=row["category_name"],
        published=bool(row["published"]),
        volume=row["volume"],
        market_group_id=row["market_group_id"],
    )


def _to_system(row: Any) -> SdeSystem:
    return SdeSystem(
        system_id=int(row["system_id"]),
        name=row["name"],
        security=float(row["security"]),
        constellation_id=row["constellation_id"],
        constellation_name=row["constellation_name"],
        region_id=row["region_id"],
        region_name=row["region_name"],
    )


class Sde:
    """Lesezugriff auf die lokal gespeicherten SDE-Daten."""

    def __init__(self, db: Database) -> None:
        self._db = db
        self._ready = False

    def is_ready(self) -> bool:
        if not self._ready:
            row = self._db.query_one(_READY_SQL, SDE_TABLES)
            self._ready = bool(row) and int(row["n"]) == len(SDE_TABLES)  # type: ignore[index]
        return self._ready

    def _check(self) -> None:
        if not self.is_ready():
            raise SdeNotReady

    def release(self) -> str | None:
        row = self._db.query_one("SELECT release FROM sde_meta ORDER BY imported_at DESC LIMIT 1")
        return str(row["release"]) if row and row["release"] else None

    def get_type(self, type_id: int) -> SdeType | None:
        return self.get_types([type_id]).get(type_id)

    def get_types(self, ids: Iterable[int]) -> dict[int, SdeType]:
        self._check()
        unique = sorted({int(i) for i in ids})
        result: dict[int, SdeType] = {}
        for chunk in _chunks(unique):
            marks = ", ".join("?" for _ in chunk)
            for row in self._db.query(f"{_TYPE_SELECT} WHERE t.type_id IN ({marks})", chunk):
                result[int(row["type_id"])] = _to_type(row)
        return result

    def find_types(self, names: Iterable[str]) -> dict[str, SdeType]:
        """Exakter Namensvergleich ohne Groß-/Kleinschreibung; Schlüssel = Name in Kleinbuchstaben."""
        self._check()
        wanted = sorted({n.strip().lower() for n in names if n and n.strip()})
        result: dict[str, SdeType] = {}
        for chunk in _chunks(wanted):
            marks = ", ".join("?" for _ in chunk)
            rows = self._db.query(
                f"{_TYPE_SELECT} WHERE t.name_lower IN ({marks}) ORDER BY t.published DESC, t.type_id",
                chunk,
            )
            for row in rows:
                result.setdefault(row["name"].lower(), _to_type(row))
        return result

    def search_types(self, text: str, limit: int = 20) -> list[SdeType]:
        self._check()
        pattern = f"%{text.strip().lower()}%"
        rows = self._db.query(
            f"{_TYPE_SELECT} WHERE t.name_lower LIKE ? "
            "ORDER BY t.published DESC, length(t.name), t.name LIMIT ?",
            (pattern, limit),
        )
        return [_to_type(r) for r in rows]

    def type_attributes(self, type_id: int) -> dict[int, float]:
        self._check()
        row = self._db.query_one("SELECT attributes FROM sde_type_dogma WHERE type_id = ?", (type_id,))
        if row is None:
            return {}
        return {int(k): float(v) for k, v in json.loads(row["attributes"]).items()}

    def type_effects(self, type_id: int) -> frozenset[int]:
        """Dogma-Effekt-IDs eines Typs (z. B. 11 loPower, 12 hiPower, 13 medPower, 2663 Rig)."""
        self._check()
        row = self._db.query_one("SELECT effects FROM sde_type_dogma WHERE type_id = ?", (type_id,))
        if row is None:
            return frozenset()
        return frozenset(int(e) for e in json.loads(row["effects"]))

    def get_attributes(self, ids: Iterable[int]) -> dict[int, SdeAttribute]:
        self._check()
        unique = sorted({int(i) for i in ids})
        result: dict[int, SdeAttribute] = {}
        for chunk in _chunks(unique):
            marks = ", ".join("?" for _ in chunk)
            rows = self._db.query(
                "SELECT a.attribute_id, a.name, a.display_name, a.high_is_good, "  # noqa: S608
                "COALESCE(u.display_name, u.name) AS unit_name "
                f"FROM sde_attributes a LEFT JOIN sde_units u ON u.unit_id = a.unit_id "
                f"WHERE a.attribute_id IN ({marks})",
                chunk,
            )
            for row in rows:
                result[int(row["attribute_id"])] = SdeAttribute(
                    attribute_id=int(row["attribute_id"]),
                    name=row["name"],
                    display_name=row["display_name"] or None,
                    unit_name=row["unit_name"] or None,
                    high_is_good=bool(row["high_is_good"]),
                )
        return result

    def get_system(self, system_id: int) -> SdeSystem | None:
        return self.get_systems([system_id]).get(system_id)

    def get_systems(self, ids: Iterable[int]) -> dict[int, SdeSystem]:
        self._check()
        unique = sorted({int(i) for i in ids})
        result: dict[int, SdeSystem] = {}
        for chunk in _chunks(unique):
            marks = ", ".join("?" for _ in chunk)
            for row in self._db.query(f"{_SYSTEM_SELECT} WHERE s.system_id IN ({marks})", chunk):
                result[int(row["system_id"])] = _to_system(row)
        return result

    def find_system(self, name: str) -> SdeSystem | None:
        self._check()
        row = self._db.query_one(f"{_SYSTEM_SELECT} WHERE s.name_lower = ?", (name.strip().lower(),))
        return _to_system(row) if row else None

    def find_region(self, name: str) -> SdeRegion | None:
        self._check()
        row = self._db.query_one(
            "SELECT region_id, name FROM sde_regions WHERE name_lower = ?", (name.strip().lower(),)
        )
        return SdeRegion(int(row["region_id"]), row["name"]) if row else None

    def get_region(self, region_id: int) -> SdeRegion | None:
        self._check()
        row = self._db.query_one("SELECT region_id, name FROM sde_regions WHERE region_id = ?", (region_id,))
        return SdeRegion(int(row["region_id"]), row["name"]) if row else None

    def stations_in_system(self, system_id: int) -> list[int]:
        self._check()
        rows = self._db.query(
            "SELECT station_id FROM sde_stations WHERE system_id = ? ORDER BY station_id", (system_id,)
        )
        return [int(r["station_id"]) for r in rows]

    def station_systems(self, ids: Iterable[int]) -> dict[int, int]:
        """NPC-Station → Sonnensystem."""
        self._check()
        unique = sorted({int(i) for i in ids})
        result: dict[int, int] = {}
        for chunk in _chunks(unique):
            marks = ", ".join("?" for _ in chunk)
            rows = self._db.query(
                f"SELECT station_id, system_id FROM sde_stations WHERE station_id IN ({marks})",  # noqa: S608
                chunk,
            )
            result.update({int(r["station_id"]): int(r["system_id"]) for r in rows})
        return result
