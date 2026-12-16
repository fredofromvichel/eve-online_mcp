"""Erzeugt einen kleinen SDE-Auszug für die Tests (tests/fixtures/sde/).

Dev-Werkzeug, nicht Teil des Servers. Lädt die benötigten Tabellen von der
offiziellen SDE-API (https://sde.evetech.net) und behält nur die Datensätze,
die die Tests brauchen. Ausführen mit:

    uv run python scripts/make_sde_fixture.py
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx

BASE = "https://sde.evetech.net/tranquility/latest/"
OUT = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "sde"
USER_AGENT = "eve-mcp-fixture-builder/0.1"

# Items des Test-Fits (tests/fixtures/thorax_blaster.eft) und weitere Testtypen
ROOT_TYPES = {
    627,  # Thorax
    9944,  # Magnetic Field Stabilizer I
    2046,  # Damage Control I
    3528,  # Medium Armor Repairer I
    12052,  # 50MN Microwarpdrive I
    526,  # Stasis Webifier I
    3242,  # Warp Disruptor I
    569,  # Heavy Ion Blaster I
    230,  # Antimatter Charge M
    31047,  # Medium Auxiliary Nano Pump I
    2454,  # Hobgoblin I
    34,  # Tritanium
    3300,  # Gunnery
    3304,  # Medium Hybrid Turret
    3332,  # Gallente Cruiser
    3449,  # Navigation
    3327,  # Spaceship Command
}
SYSTEMS = {
    30000142,  # Jita
    30000144,  # Perimeter
    30000145,  # New Caldari
    30002053,  # Hek
    30002187,  # Amarr
    30002510,  # Rens
    30002659,  # Dodixie
    30002718,  # Rancer
    30002765,  # Sivala
    30002768,  # Uedama
    30002813,  # Tama
    30003504,  # Niarja
}
HUB_STATIONS = {60003760, 60008494, 60011866, 60004588, 60005686}
REQUIRED_SKILL_ATTRS = (182, 183, 184, 1285, 1289, 1290)
EXTRA_ATTRIBUTES = {180, 181, 275, 277, 278, 279, 1286, 1287, 1288}


def stream(client: httpx.Client, url: str) -> Iterator[dict[str, Any]]:
    with client.stream("GET", url) as response:
        response.raise_for_status()
        for line in response.iter_lines():
            if line.strip():
                yield json.loads(line)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    with httpx.Client(follow_redirects=True, headers={"User-Agent": USER_AGENT}, timeout=120) as client:
        latest = client.get(BASE).json()
        tables = latest["tables"]

        def table(name: str) -> Iterator[dict[str, Any]]:
            return stream(client, tables[name]["jsonl"]["url"])

        dogma = {r["typeID"]: r for r in table("typeDogma")}
        wanted = set(ROOT_TYPES)
        todo = list(ROOT_TYPES)
        while todo:
            type_id = todo.pop()
            attrs = {a["attributeID"]: a["value"] for a in dogma.get(type_id, {}).get("dogmaAttributes", [])}
            for attr in REQUIRED_SKILL_ATTRS:
                skill = int(attrs.get(attr, 0))
                if skill and skill not in wanted:
                    wanted.add(skill)
                    todo.append(skill)

        types = [r for r in table("types") if r["typeID"] in wanted]
        for record in types:
            record.pop("description", None)
        group_ids = {r["groupID"] for r in types}
        groups = [r for r in table("groups") if r["groupID"] in group_ids]
        category_ids = {r["categoryID"] for r in groups}
        categories = [r for r in table("categories") if r["categoryID"] in category_ids]
        type_dogma = [dogma[t] for t in sorted(wanted) if t in dogma]
        attribute_ids = set(EXTRA_ATTRIBUTES)
        for record in type_dogma:
            attribute_ids.update(a["attributeID"] for a in record["dogmaAttributes"])
        attributes = [r for r in table("dogmaAttributes") if r["attributeID"] in attribute_ids]
        for record in attributes:
            record.pop("description", None)
        units = list(table("dogmaUnits"))
        systems = [r for r in table("mapSolarSystems") if r["solarSystemID"] in SYSTEMS]
        constellation_ids = {r["constellationID"] for r in systems}
        region_ids = {r["regionID"] for r in systems}
        constellations = [r for r in table("mapConstellations") if r["constellationID"] in constellation_ids]
        regions = [r for r in table("mapRegions") if r["regionID"] in region_ids]
        for record in regions:
            record.pop("description", None)
        stations = [
            r
            for r in table("npcStations")
            if r["stationID"] in HUB_STATIONS or r["solarSystemID"] == 30000142
        ]

    data = {
        "types": types,
        "typeDogma": type_dogma,
        "groups": groups,
        "categories": categories,
        "dogmaAttributes": attributes,
        "dogmaUnits": units,
        "mapSolarSystems": systems,
        "mapConstellations": constellations,
        "mapRegions": regions,
        "npcStations": stations,
    }
    manifest_tables = {}
    for name, records in data.items():
        (OUT / f"{name}.jsonl").write_text(
            "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in records),
            encoding="utf-8",
        )
        manifest_tables[name] = {
            "version": f"fixture-{name}-1",
            "jsonl": {"url": f"https://sde.test/fixture/{name}.jsonl"},
        }
    manifest = {
        "release": "fixture",
        "buildNumber": latest["buildNumber"],
        "releaseDate": latest["releaseDate"],
        "sourceRelease": latest["release"],
        "tables": manifest_tables,
    }
    (OUT / "latest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"{len(types)} Typen, {len(attributes)} Attribute, {len(systems)} Systeme nach {OUT}")


if __name__ == "__main__":
    main()
