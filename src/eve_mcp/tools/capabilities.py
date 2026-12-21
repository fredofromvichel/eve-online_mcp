"""Rechte-Übersicht (get_capabilities), generischer Lesezugriff (esi_get) und Wegpunkte (set_waypoint)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterator
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from eve_mcp.capabilities import (
    TOOL_SCOPES,
    WRITE_TOOLS,
    find_route,
    missing,
    placeholder_values,
    reachable_routes,
)
from eve_mcp.esi import EsiError, EsiResult
from eve_mcp.names import STATION_RANGE, STRUCTURE_MIN, SYSTEM_RANGE
from eve_mcp.services import Services
from eve_mcp.sso import SCOPES
from eve_mcp.tokens import LOGIN_HINT
from eve_mcp.tools.common import (
    DEFAULT_LIMIT,
    HINT_CLIENT_ONLINE,
    TOOL_ANNOTATIONS,
    CharacterArg,
    LimitArg,
    envelope,
    esi_hint,
    perform_write,
    resolve_character,
    tool_guard,
)

log = logging.getLogger(__name__)

ESI_GET_PAGED_BUDGET_SECONDS = 5.0
ESI_GET_NAMES_SECONDS = 3.0
MAX_NAMED_IDS = 300
WAYPOINT_ANNOTATIONS = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=True
)
HINT_RELOGIN = (
    f"Fehlende Rechte: in der EVE-Anwendung (developers.eveonline.com) freigeben und danach {LOGIN_HINT}."
)
HINT_CORP = (
    "Corporation-Endpunkte liefern nur Daten, wenn der Charakter passende Corporation-Rollen hat "
    "(z. B. Director, Accountant); sonst antwortet ESI mit 'kein Zugriff'."
)

TYPE_KEYS = {"type_id", "ship_type_id", "blueprint_type_id", "product_type_id", "skill_id"}
SYSTEM_KEYS = {"solar_system_id", "system_id"}
LOCATION_KEYS = {"location_id", "station_id", "structure_id", "start_location_id", "end_location_id"}
ENTITY_KEYS = {
    "character_id", "corporation_id", "alliance_id", "faction_id", "issuer_id", "issuer_corporation_id",
    "assignee_id", "acceptor_id", "creator_id", "installer_id", "owner_id", "sender_id", "from_id",
    "first_party_id", "second_party_id", "agent_id", "contact_id", "ceo_id", "fleet_boss_id",
}  # fmt: skip


# ---------------------------------------------------------------------- get_capabilities


async def get_capabilities(services: Services, character: str | None) -> dict[str, Any]:
    allowed = services.settings.allowed_character_ids
    stored = {c.character_id: c for c in services.tokens.list_characters()}
    if character:
        ids = [(await resolve_character(services, character)).character_id]
    else:
        ids = list(allowed)
    hints: list[str] = []
    results: list[EsiResult] = []
    characters: list[dict[str, Any]] = []
    for character_id in ids:
        found = stored.get(character_id)
        if found is None:
            characters.append({"character_id": character_id, "status": "nicht angemeldet"})
            hints.append(f"Charakter {character_id}: {LOGIN_HINT}.")
            continue
        granted = [s for s in SCOPES if s in found.scopes]
        lacking = missing(found.scopes, SCOPES)
        tools = []
        for tool, (required, optional) in TOOL_SCOPES.items():
            entry: dict[str, Any] = {
                "tool": tool,
                "available": found.status == "ok" and not missing(found.scopes, required),
            }
            if missing(found.scopes, required):
                entry["missing_scopes"] = missing(found.scopes, required)
            if missing(found.scopes, optional):
                entry["missing_optional_scopes"] = missing(found.scopes, optional)
            tools.append(entry)
        info: dict[str, Any] = {
            "character_id": character_id,
            "name": found.name,
            "status": "ok" if found.status == "ok" else "Login ungültig",
            "granted_scopes": granted,
            "missing_scopes": lacking,
            "tools": tools,
            "esi_get_routes": reachable_routes(found.scopes),
        }
        if found.status == "ok" and "esi-characters.read_corporation_roles.v1" in found.scopes:
            try:
                roles = await services.esi.get(f"/characters/{character_id}/roles", character_id=character_id)
                results.append(roles)
                info["corporation_roles"] = sorted((roles.data or {}).get("roles", []))
            except EsiError as exc:
                hints.append(esi_hint(f"{found.name}: Corporation-Rollen", exc))
        if found.status != "ok":
            hints.append(f"{found.name}: Login ungültig – {LOGIN_HINT}.")
        if lacking:
            hints.append(f"{found.name}: {HINT_RELOGIN}")
        characters.append(info)
    hints.append(HINT_CORP)
    data = {
        "characters": characters,
        "requested_scopes": list(SCOPES),
        "write_access": [f"{tool} ({text})" for tool, text in WRITE_TOOLS.items()],
    }
    return envelope(data, *results, hints=hints)


# ---------------------------------------------------------------------- esi_get


def _walk(value: Any) -> Iterator[tuple[str, int]]:
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(item, int) and not isinstance(item, bool):
                yield key, item
            else:
                yield from _walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk(item)


async def _names_for(services: Services, data: Any, character_id: int | None) -> dict[str, str]:
    types: set[int] = set()
    systems: set[int] = set()
    locations: set[int] = set()
    entities: set[int] = set()
    for key, value in _walk(data):
        if key in TYPE_KEYS:
            types.add(value)
        elif key in SYSTEM_KEYS:
            systems.add(value)
        elif key in LOCATION_KEYS:
            (systems if value in SYSTEM_RANGE else locations).add(value)
        elif key in ENTITY_KEYS and value > 0:
            entities.add(value)
    names: dict[str, str] = {}
    for type_id, sde_type in services.sde.get_types(sorted(types)[:MAX_NAMED_IDS]).items():
        names[str(type_id)] = sde_type.name
    for system_id, system in services.sde.get_systems(sorted(systems)[:MAX_NAMED_IDS]).items():
        names[str(system_id)] = system.name
    if entities:
        resolved = await services.names.entity_names(sorted(entities)[:MAX_NAMED_IDS])
        names.update({str(k): v for k, v in resolved.items() if not v.startswith("#")})
    if locations:
        found = await services.names.locations(sorted(locations)[:MAX_NAMED_IDS], character_id=character_id)
        names.update({str(k): loc.name for k, loc in found.items() if not loc.name.startswith("#")})
    return names


async def esi_get(
    services: Services,
    path: str,
    character: str | None,
    params: dict[str, str | int] | None,
    limit: int,
) -> dict[str, Any]:
    route = find_route(path)
    if route is None:
        raise ToolError(
            f"Unbekannter oder nicht lesender ESI-Pfad „{path}“. Erlaubt sind GET-Routen von "
            "https://esi.evetech.net (ohne Versionspräfix), z. B. '/characters/{character_id}/blueprints'."
        )
    query = dict(params or {})
    if any(key.lower() in ("token", "datasource") for key in query):
        raise ToolError("Der Parameter 'token' ist nicht erlaubt; die Anmeldung übernimmt der Server.")
    values = placeholder_values(route, path)
    needs_character = route.scope is not None or "character_id" in values
    char = (
        await resolve_character(services, character, (route.scope,) if route.scope else ())
        if (needs_character)
        else None
    )
    concrete = route.path
    for name, value in values.items():
        if value == f"{{{name}}}":
            value = await _fill_placeholder(services, name, char.character_id if char else None)
        if name == "character_id" and char is not None and int(value) != char.character_id:
            raise ToolError(
                f"Der Pfad gehört zu einem anderen Charakter ({value}) als {char.name}. "
                "Dafür den Parameter `character` verwenden."
            )
        concrete = concrete.replace(f"{{{name}}}", str(value))
    character_id = char.character_id if char and route.scope else None
    if route.paged and "page" not in query:
        result = await services.esi.get_paged(
            concrete, params=query, character_id=character_id, budget_seconds=ESI_GET_PAGED_BUDGET_SECONDS
        )
    else:
        result = await services.esi.get(concrete, params=query or None, character_id=character_id)
    data: Any = result.data
    out: dict[str, Any] = {
        "route": route.path,
        "path": concrete,
        "scope": route.scope,
        "summary": route.summary,
    }
    if isinstance(data, list):
        out["total_count"] = len(data)
        out["truncated"] = len(data) > limit
        data = data[:limit]
    out["data"] = data
    hints: list[str] = []
    try:
        async with asyncio.timeout(ESI_GET_NAMES_SECONDS):
            out["names"] = await _names_for(services, data, char.character_id if char else None)
    except TimeoutError:
        hints.append("Zeitlimit bei der Namensauflösung: Namen fehlen teilweise.")
    except EsiError as exc:
        hints.append(esi_hint("Namensauflösung", exc))
    if route.path.startswith(("/corporations/", "/corporation/", "/alliances/")) and route.scope:
        hints.append(HINT_CORP)
    return envelope(out, result, hints=hints)


async def _fill_placeholder(services: Services, name: str, character_id: int | None) -> str:
    if character_id is None:
        raise ToolError(f"Platzhalter {{{name}}} braucht einen Charakter.")
    if name == "character_id":
        return str(character_id)
    if name in ("corporation_id", "alliance_id"):
        public = await services.esi.get(f"/characters/{character_id}")
        value = (public.data or {}).get(name)
        if value:
            return str(value)
        raise ToolError(f"Der Charakter hat keine {'Allianz' if name == 'alliance_id' else 'Corporation'}.")
    raise ToolError(f"Platzhalter {{{name}}} bitte durch einen konkreten Wert ersetzen.")


# ---------------------------------------------------------------------- set_waypoint


async def _destination_id(services: Services, destination: str) -> tuple[int, str]:
    text = destination.strip()
    if text.isdigit():
        value = int(text)
        system = services.sde.get_system(value) if value in SYSTEM_RANGE else None
        if system:
            return system.system_id, system.name
        if value in STATION_RANGE or value >= STRUCTURE_MIN:
            return value, text
    else:
        system = services.sde.find_system(text)
        if system:
            return system.system_id, system.name
        ids = await services.esi.post("/universe/ids", [text])
        stations = (ids.data or {}).get("stations") or []
        if stations:
            return int(stations[0]["id"]), str(stations[0]["name"])
    raise ToolError(
        f"Unbekanntes Ziel „{destination}“ (Sonnensystem oder Station wie im Spiel, oder eine ID)."
    )


async def set_waypoint(
    services: Services,
    destination: str,
    character: str | None,
    clear_other_waypoints: bool,
    add_to_beginning: bool,
) -> dict[str, Any]:
    char = await resolve_character(services, character, TOOL_SCOPES["set_waypoint"][0])
    destination_id, name = await _destination_id(services, destination)
    params = {
        "destination_id": destination_id,
        "clear_other_waypoints": str(clear_other_waypoints).lower(),
        "add_to_beginning": str(add_to_beginning).lower(),
    }

    async def post() -> None:
        await services.esi.post_action(
            "/ui/autopilot/waypoint", params=params, character_id=char.character_id
        )

    await perform_write(services, char, "set_waypoint", f"{name} ({destination_id})", post)
    return envelope(
        {
            "character": char.name,
            "destination": name,
            "destination_id": destination_id,
            "set": True,
            "clear_other_waypoints": clear_other_waypoints,
            "add_to_beginning": add_to_beginning,
        },
        hints=[HINT_CLIENT_ONLINE],
    )


# ---------------------------------------------------------------------- Registrierung

PathArg = Annotated[
    str,
    Field(
        description="ESI-GET-Pfad ohne Versionspräfix, z. B. '/characters/{character_id}/blueprints' "
        "oder '/corporations/98000001/wallets'; {character_id}, {corporation_id} und {alliance_id} "
        "werden für den Charakter ausgefüllt"
    ),
]
ParamsArg = Annotated[
    dict[str, str | int] | None,
    Field(description="Optionale Query-Parameter, z. B. {'page': 2}; ohne 'page' werden alle Seiten geholt"),
]
DestinationArg = Annotated[
    str, Field(description="Ziel: Sonnensystem oder NPC-Station (englischer Name) oder eine ID")
]


def register_capability_tools(server: MCPServer, services: Services) -> None:
    @server.tool(name="get_capabilities", annotations=TOOL_ANNOTATIONS)
    @tool_guard
    async def get_capabilities_tool(character: CharacterArg = None) -> dict[str, Any]:
        """Welche EVE-Rechte (Scopes) je Charakter erteilt sind, welche fehlen und welche Tools damit
        nutzbar sind, dazu Corporation-Rollen. Bei Unklarheit, ob eine Abfrage möglich ist, zuerst
        aufrufen."""
        return await get_capabilities(services, character)

    @server.tool(name="esi_get", annotations=TOOL_ANNOTATIONS)
    @tool_guard
    async def esi_get_tool(
        path: PathArg,
        character: CharacterArg = None,
        params: ParamsArg = None,
        limit: LimitArg = DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        """Generischer Lesezugriff auf jede ESI-GET-Route (z. B. Kalender, Blueprints, Kontrakte,
        Industrie-Jobs, Klone, Killmails, Benachrichtigungen, Flotte, Corporation-Daten). Prüft vorab
        das nötige Recht und liefert Rohdaten plus `names` (ID → Name). Für Standardfragen die
        spezialisierten Tools bevorzugen."""
        return await esi_get(services, path, character, params, limit)

    @server.tool(name="set_waypoint", annotations=WAYPOINT_ANNOTATIONS)
    @tool_guard
    async def set_waypoint_tool(
        destination: DestinationArg,
        character: CharacterArg = None,
        clear_other_waypoints: bool = False,
        add_to_beginning: bool = False,
    ) -> dict[str, Any]:
        """SCHREIBT ins Spiel: setzt einen Autopilot-Wegpunkt für den Charakter. Nur auf ausdrücklichen
        Wunsch des Nutzers aufrufen. Wirkt nur, wenn der Charakter im Spiel eingeloggt ist."""
        return await set_waypoint(services, destination, character, clear_other_waypoints, add_to_beginning)
