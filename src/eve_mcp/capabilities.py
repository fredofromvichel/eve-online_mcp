"""Welche ESI-Routen und Tools welche Rechte (Scopes) brauchen."""

from __future__ import annotations

import functools
import json
import re
from dataclasses import dataclass
from importlib import resources

WAYPOINT_SCOPE = "esi-ui.write_waypoint.v1"
FITTING_WRITE_SCOPE = "esi-fittings.write_fittings.v1"
OPEN_WINDOW_SCOPE = "esi-ui.open_window.v1"
_PLACEHOLDER = re.compile(r"^\{([a-z_]+)\}$")
_ID_VALUE = re.compile(r"^\d{1,20}$")
_TEXT_VALUE = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")


@dataclass(frozen=True)
class Route:
    path: str
    scope: str | None
    summary: str
    paged: bool

    @property
    def segments(self) -> tuple[str, ...]:
        return tuple(self.path.strip("/").split("/"))


@functools.cache
def routes() -> tuple[Route, ...]:
    """Lesende ESI-GET-Routen aus `data/esi_routes.json` (erzeugt von scripts/make_esi_routes.py)."""
    raw = resources.files("eve_mcp").joinpath("data/esi_routes.json").read_text(encoding="utf-8")
    items = json.loads(raw)["routes"]
    found = [Route(i["path"], i["scope"], i["summary"], bool(i["paged"])) for i in items]
    # spezifischere Routen (mehr feste Segmente) zuerst prüfen
    return tuple(sorted(found, key=lambda r: -sum(not _PLACEHOLDER.match(s) for s in r.segments)))


def _segment_matches(template: str, value: str) -> bool:
    placeholder = _PLACEHOLDER.match(template)
    if placeholder is None:
        return template == value
    if value == template:  # Platzhalter bleibt stehen, wird später ersetzt
        return True
    name = placeholder.group(1)
    return bool((_ID_VALUE if name.endswith("_id") or name == "division" else _TEXT_VALUE).match(value))


def find_route(path: str) -> Route | None:
    """Passende Route zu einem konkreten Pfad wie `/characters/123/wallet/` (oder None)."""
    parts = tuple(p for p in path.strip().strip("/").split("/") if p)
    if not parts:
        return None
    for route in routes():
        if len(route.segments) == len(parts) and all(
            _segment_matches(t, v) for t, v in zip(route.segments, parts, strict=True)
        ):
            return route
    return None


def placeholder_values(route: Route, path: str) -> dict[str, str]:
    parts = [p for p in path.strip().strip("/").split("/") if p]
    values: dict[str, str] = {}
    for template, value in zip(route.segments, parts, strict=True):
        placeholder = _PLACEHOLDER.match(template)
        if placeholder:
            values[placeholder.group(1)] = value
    return values


# Tool → (benötigte Rechte, optionale Rechte für Teile der Antwort)
TOOL_SCOPES: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "character_overview": (
        (),
        (
            "esi-location.read_location.v1",
            "esi-location.read_ship_type.v1",
            "esi-location.read_online.v1",
            "esi-wallet.read_character_wallet.v1",
            "esi-skills.read_skills.v1",
            "esi-universe.read_structures.v1",
        ),
    ),
    "get_skills": (("esi-skills.read_skills.v1",), ()),
    "get_skill_queue": (("esi-skills.read_skillqueue.v1",), ()),
    "get_assets": (("esi-assets.read_assets.v1",), ("esi-universe.read_structures.v1",)),
    "get_wallet": (("esi-wallet.read_character_wallet.v1",), ()),
    "get_market_orders": (("esi-markets.read_character_orders.v1",), ("esi-universe.read_structures.v1",)),
    "get_standings": (("esi-characters.read_standings.v1",), ()),
    "get_loyalty_points": (("esi-characters.read_loyalty.v1",), ()),
    "get_fittings": (("esi-fittings.read_fittings.v1",), ()),
    "check_fit": (("esi-skills.read_skills.v1",), ()),
    "get_type_info": ((), ()),
    "resolve_names": ((), ()),
    "get_market_prices": ((), ()),
    "get_route": ((), ()),
    "get_system_info": ((), ()),
    "get_capabilities": ((), ("esi-characters.read_corporation_roles.v1",)),
    "esi_get": ((), ()),
    "set_waypoint": ((WAYPOINT_SCOPE,), ()),
    "save_fitting": ((FITTING_WRITE_SCOPE,), ()),
    "delete_fitting": ((FITTING_WRITE_SCOPE,), ()),
    "open_market_window": ((OPEN_WINDOW_SCOPE,), ()),
    "open_info_window": ((OPEN_WINDOW_SCOPE,), ()),
    "open_contract_window": ((OPEN_WINDOW_SCOPE,), ()),
}

# Tools, die im Spiel etwas verändern oder auslösen (Rate-Limit und Audit-Log)
WRITE_TOOLS: dict[str, str] = {
    "set_waypoint": "Autopilot-Wegpunkt setzen",
    "save_fitting": "Fitting im Spiel speichern",
    "delete_fitting": "selbst angelegtes Fitting löschen",
    "open_market_window": "Marktfenster im Client öffnen",
    "open_info_window": "Infofenster im Client öffnen",
    "open_contract_window": "Vertragsfenster im Client öffnen",
}


def missing(granted: tuple[str, ...] | list[str], needed: tuple[str, ...]) -> list[str]:
    have = set(granted)
    return [s for s in needed if s not in have]


def reachable_routes(granted: tuple[str, ...] | list[str]) -> int:
    have = set(granted)
    return sum(1 for r in routes() if r.scope is None or r.scope in have)
