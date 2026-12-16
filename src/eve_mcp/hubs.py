"""Die fünf großen Handelsknoten (Stationen mit dem meisten Marktvolumen)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Hub:
    key: str
    station_id: int
    system_id: int
    region_id: int
    station_name: str


HUBS: dict[str, Hub] = {
    hub.key: hub
    for hub in (
        Hub("jita", 60003760, 30000142, 10000002, "Jita IV - Moon 4 - Caldari Navy Assembly Plant"),
        Hub("amarr", 60008494, 30002187, 10000043, "Amarr VIII (Oris) - Emperor Family Academy"),
        Hub("dodixie", 60011866, 30002659, 10000032, "Dodixie IX - Moon 20 - Federation Navy Assembly Plant"),
        Hub("rens", 60004588, 30002510, 10000030, "Rens VI - Moon 8 - Brutor Tribe Treasury"),
        Hub("hek", 60005686, 30002053, 10000042, "Hek VIII - Moon 12 - Boundless Creation Factory"),
    )
}
