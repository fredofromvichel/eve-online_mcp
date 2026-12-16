"""Auflösung von IDs zu Namen (Charaktere, Corps, Stationen, Strukturen, Systeme, Items)."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Literal

from eve_mcp.esi import EsiClient, EsiError, EsiForbidden, EsiNotFound
from eve_mcp.sde import Sde

log = logging.getLogger(__name__)

STATION_RANGE = range(60_000_000, 64_000_000)
SYSTEM_RANGE = range(30_000_000, 33_000_000)
STRUCTURE_MIN = 1_000_000_000_000
NAMES_BATCH = 1000
SPECIAL_LOCATIONS = {2004: "Asset Safety"}
# Strukturen ohne Zugriff (ESI 403/404) so lange nicht erneut abfragen (schont das ESI-Fehlerlimit)
STRUCTURE_MISS_SECONDS = 3600.0


@dataclass(frozen=True)
class LocationInfo:
    location_id: int
    name: str
    kind: Literal["station", "structure", "system", "other"]
    system_id: int | None


class NameResolver:
    def __init__(self, esi: EsiClient, sde: Sde, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._esi = esi
        self._sde = sde
        self._clock = clock
        self._structure_misses: dict[tuple[int, int], float] = {}

    async def entity_names(self, ids: Iterable[int]) -> dict[int, str]:
        """Namen über ESI `/universe/names` (24 h gecacht); unbekannte IDs als `#<id>`."""
        return {i: name for i, (name, _) in (await self.entity_details(ids)).items()}

    async def entity_details(self, ids: Iterable[int]) -> dict[int, tuple[str, str | None]]:
        """Wie entity_names, zusätzlich mit ESI-Kategorie (None = unbekannte ID)."""
        unique = sorted({int(i) for i in ids if i})
        result: dict[int, tuple[str, str | None]] = {}
        for start in range(0, len(unique), NAMES_BATCH):
            await self._resolve(unique[start : start + NAMES_BATCH], result)
        return result

    async def _resolve(self, ids: Sequence[int], result: dict[int, tuple[str, str | None]]) -> None:
        try:
            response = await self._esi.post("/universe/names", list(ids))
        except EsiNotFound:
            # Mindestens eine ID ist unbekannt: Menge teilen, bis die ungültigen IDs isoliert sind
            if len(ids) == 1:
                result[ids[0]] = (f"#{ids[0]}", None)
                return
            middle = len(ids) // 2
            await self._resolve(ids[:middle], result)
            await self._resolve(ids[middle:], result)
            return
        for entry in response.data or []:
            result[int(entry["id"])] = (str(entry["name"]), entry.get("category"))
        for missing in set(ids) - result.keys():
            result[missing] = (f"#{missing}", None)

    async def locations(self, ids: Iterable[int], *, character_id: int | None) -> dict[int, LocationInfo]:
        unique = sorted({int(i) for i in ids if i})
        result: dict[int, LocationInfo] = {}
        stations = [i for i in unique if i in STATION_RANGE]
        systems = [i for i in unique if i in SYSTEM_RANGE]
        structures = [i for i in unique if i >= STRUCTURE_MIN]
        if stations:
            names = await self.entity_names(stations)
            station_systems = self._sde.station_systems(stations)
            for station_id in stations:
                result[station_id] = LocationInfo(
                    station_id,
                    names.get(station_id, f"#{station_id}"),
                    "station",
                    station_systems.get(station_id),
                )
        if systems:
            sde_systems = self._sde.get_systems(systems)
            for system_id in systems:
                system = sde_systems.get(system_id)
                name = system.name if system else f"#{system_id}"
                result[system_id] = LocationInfo(system_id, name, "system", system_id)
        for structure_id in structures:
            result[structure_id] = await self._structure(structure_id, character_id)
        for other in unique:
            if other not in result:
                result[other] = LocationInfo(other, SPECIAL_LOCATIONS.get(other, f"#{other}"), "other", None)
        return result

    async def _structure(self, structure_id: int, character_id: int | None) -> LocationInfo:
        unknown = LocationInfo(structure_id, f"Unbekannte Struktur ({structure_id})", "structure", None)
        if character_id is None:
            return unknown
        miss_key = (structure_id, character_id)
        if self._clock() < self._structure_misses.get(miss_key, 0.0):
            return unknown
        try:
            response = await self._esi.get(f"/universe/structures/{structure_id}", character_id=character_id)
        except (EsiForbidden, EsiNotFound):
            self._structure_misses[miss_key] = self._clock() + STRUCTURE_MISS_SECONDS
            return unknown
        except EsiError as exc:
            log.warning("Struktur %d nicht abrufbar: %s", structure_id, exc.message)
            return unknown
        data = response.data or {}
        system_id = data.get("solar_system_id")
        return LocationInfo(
            structure_id,
            str(data.get("name") or unknown.name),
            "structure",
            int(system_id) if system_id else None,
        )

    def type_name(self, type_id: int) -> str:
        sde_type = self._sde.get_type(type_id)
        return sde_type.name if sde_type else f"#{type_id}"
