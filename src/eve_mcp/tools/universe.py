"""Öffentliche Universum- und Markt-Tools: Namen, Preise, Routen, Systeminfos."""

from __future__ import annotations

import asyncio
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from eve_mcp.esi import EsiNotFound, EsiResult
from eve_mcp.hubs import HUBS
from eve_mcp.sde import SdeSystem, SdeType
from eve_mcp.security import display_security, security_class
from eve_mcp.services import Services
from eve_mcp.tools.common import TOOL_ANNOTATIONS, envelope, tool_guard

MAX_RESOLVE = 100
MAX_PRICE_ITEMS = 20
PAGED_BUDGET_SECONDS = 8.0
ROUTE_PREFERENCES = {"shortest": "Shorter", "secure": "Safer", "insecure": "LessSecure"}


# ---------------------------------------------------------------------- resolve_names


async def resolve_names(services: Services, names: list[str] | None, ids: list[int] | None) -> dict[str, Any]:
    names = list(dict.fromkeys(n.strip() for n in names or [] if n and n.strip()))
    ids = list(dict.fromkeys(int(i) for i in ids or []))
    if not names and not ids:
        raise ToolError("Bitte `names` (Namen → IDs) und/oder `ids` (IDs → Namen) angeben.")
    if len(names) + len(ids) > MAX_RESOLVE:
        raise ToolError(f"Höchstens {MAX_RESOLVE} Einträge pro Aufruf.")
    results: list[EsiResult] = []
    by_name: dict[str, list[dict[str, Any]]] = {}
    unresolved_names: list[str] = []
    if names:
        try:
            result = await services.esi.post("/universe/ids", names)
            results.append(result)
            data = result.data or {}
        except EsiNotFound:
            data = {}
        found: set[str] = set()
        for category, entries in data.items():
            if not isinstance(entries, list) or not entries:
                continue
            by_name[category] = [{"id": int(e["id"]), "name": str(e["name"])} for e in entries]
            found.update(str(e["name"]).casefold() for e in entries)
        unresolved_names = [n for n in names if n.casefold() not in found]
    by_id: dict[str, list[dict[str, Any]]] = {}
    unresolved_ids: list[int] = []
    if ids:
        details = await services.names.entity_details(ids)
        for entity_id in ids:
            name, category = details.get(entity_id, (f"#{entity_id}", None))
            if category is None:
                unresolved_ids.append(entity_id)
                continue
            by_id.setdefault(category, []).append({"id": entity_id, "name": name})
    return envelope(
        {
            "by_name": by_name,
            "unresolved_names": unresolved_names,
            "by_id": by_id,
            "unresolved_ids": unresolved_ids,
        },
        *results,
    )


# ---------------------------------------------------------------------- get_market_prices


def _resolve_types(services: Services, items: list[str]) -> tuple[list[SdeType], list[str]]:
    sde = services.sde
    numeric = [int(i) for i in items if i.strip().isdigit()]
    by_id = sde.get_types(numeric)
    by_name = sde.find_types(i for i in items if not i.strip().isdigit())
    resolved: dict[int, SdeType] = {}
    unresolved: list[str] = []
    for item in items:
        text = item.strip()
        found = by_id.get(int(text)) if text.isdigit() else by_name.get(text.lower())
        if found is None:
            unresolved.append(text)
        else:
            resolved.setdefault(found.type_id, found)
    return list(resolved.values()), unresolved


async def get_market_prices(
    services: Services, items: list[str], hub: str | None, region: str | None
) -> dict[str, Any]:
    if not items:
        raise ToolError("Bitte mindestens ein Item angeben.")
    if len(items) > MAX_PRICE_ITEMS:
        raise ToolError(f"Höchstens {MAX_PRICE_ITEMS} Items pro Abfrage.")
    sde = services.sde
    hints: list[str] = []
    station_id: int | None = None
    station_name: str | None = None
    if region:
        text = region.strip()
        found_region = sde.get_region(int(text)) if text.isdigit() else sde.find_region(text)
        if found_region is None:
            raise ToolError(f"Unbekannte Region „{text}“ (englischer Name, z. B. 'The Forge').")
        region_id, market = found_region.region_id, found_region.name
        if hub:
            hints.append("`region` angegeben: `hub` wird ignoriert, alle Orders der Region zählen.")
    else:
        key = (hub or services.settings.default_hub).strip().lower()
        if key not in HUBS:
            raise ToolError(f"Unbekannter Hub „{hub}“. Erlaubt: {', '.join(HUBS)}.")
        selected = HUBS[key]
        region_id, market = selected.region_id, key
        station_id, station_name = selected.station_id, selected.station_name

    types, unresolved = _resolve_types(services, items)
    order_results, prices_result = await asyncio.gather(
        asyncio.gather(
            *(
                services.esi.get_paged(
                    f"/markets/{region_id}/orders",
                    params={"type_id": t.type_id, "order_type": "all"},
                    budget_seconds=PAGED_BUDGET_SECONDS,
                )
                for t in types
            )
        ),
        services.esi.get("/markets/prices"),
    )
    reference = {int(p["type_id"]): p for p in prices_result.data or []}
    rows = []
    for sde_type, result in zip(types, order_results, strict=True):
        orders = [o for o in result.data or [] if station_id is None or int(o["location_id"]) == station_id]
        sells = [o for o in orders if not o.get("is_buy_order")]
        buys = [o for o in orders if o.get("is_buy_order")]
        best_sell = min((float(o["price"]) for o in sells), default=None)
        best_buy = max((float(o["price"]) for o in buys), default=None)
        spread = (
            round((best_sell - best_buy) / best_sell * 100, 2) if best_sell and best_buy is not None else None
        )
        ref = reference.get(sde_type.type_id, {})
        rows.append(
            {
                "type": sde_type.name,
                "type_id": sde_type.type_id,
                "best_sell": best_sell,
                "best_buy": best_buy,
                "spread_pct": spread,
                "sell_volume": sum(int(o["volume_remain"]) for o in sells),
                "buy_volume": sum(int(o["volume_remain"]) for o in buys),
                "order_count": len(orders),
                "average_price": ref.get("average_price"),
                "adjusted_price": ref.get("adjusted_price"),
            }
        )
    if unresolved:
        hints.append("Nicht gefundene Items (englische Namen verwenden): " + ", ".join(unresolved))
    return envelope(
        {
            "market": market,
            "station": station_name,
            "region_id": region_id,
            "prices": rows,
            "unresolved": unresolved,
        },
        *order_results,
        prices_result,
        hints=hints,
    )


# ---------------------------------------------------------------------- Route und Systeme


def _find_system(services: Services, name: str) -> SdeSystem:
    text = name.strip()
    found = services.sde.get_system(int(text)) if text.isdigit() else services.sde.find_system(text)
    if found is None:
        raise ToolError(f"Unbekanntes System „{text}“ (Name wie im Spiel, z. B. 'Jita').")
    return found


async def _activity(services: Services) -> tuple[EsiResult, EsiResult, dict[int, dict[str, int]]]:
    kills, jumps = await asyncio.gather(
        services.esi.get("/universe/system_kills"), services.esi.get("/universe/system_jumps")
    )
    activity: dict[int, dict[str, int]] = {}
    for entry in kills.data or []:
        activity.setdefault(int(entry["system_id"]), {}).update(
            ship_kills=int(entry.get("ship_kills", 0)),
            pod_kills=int(entry.get("pod_kills", 0)),
            npc_kills=int(entry.get("npc_kills", 0)),
        )
    for entry in jumps.data or []:
        activity.setdefault(int(entry["system_id"]), {})["jumps"] = int(entry.get("ship_jumps", 0))
    return kills, jumps, activity


def _activity_fields(activity: dict[int, dict[str, int]], system_id: int) -> dict[str, int]:
    entry = activity.get(system_id, {})
    return {key: entry.get(key, 0) for key in ("ship_kills", "pod_kills", "npc_kills", "jumps")}


async def get_route(services: Services, origin: str, destination: str, mode: str) -> dict[str, Any]:
    start, end = _find_system(services, origin), _find_system(services, destination)
    try:
        route_result = await services.esi.post(
            f"/route/{start.system_id}/{end.system_id}", {"preference": ROUTE_PREFERENCES[mode]}
        )
    except EsiNotFound as exc:
        raise ToolError(f"Keine Route von {start.name} nach {end.name} gefunden.") from exc
    route = [int(i) for i in (route_result.data or {}).get("route", [])]
    kills, jumps, activity = await _activity(services)
    systems = services.sde.get_systems(route)
    rows = []
    for system_id in route:
        system = systems.get(system_id)
        rows.append(
            {
                "name": system.name if system else f"#{system_id}",
                "security": display_security(system.security) if system else None,
                "security_class": security_class(system.security) if system else None,
                "region": system.region_name if system else None,
                **_activity_fields(activity, system_id),
            }
        )
    securities = [r["security"] for r in rows if r["security"] is not None]
    return envelope(
        {
            "origin": start.name,
            "destination": end.name,
            "mode": mode,
            "jumps": max(len(route) - 1, 0),
            "lowsec_systems": sum(1 for r in rows if r["security_class"] == "lowsec"),
            "nullsec_systems": sum(1 for r in rows if r["security_class"] == "nullsec"),
            "ship_kills_total": sum(r["ship_kills"] for r in rows),
            "pod_kills_total": sum(r["pod_kills"] for r in rows),
            "min_security": min(securities) if securities else None,
            "systems": rows,
        },
        route_result,
        kills,
        jumps,
        hints=["Kills und Sprünge beziehen sich auf die letzte Stunde."],
    )


async def get_system_info(services: Services, name: str) -> dict[str, Any]:
    system = _find_system(services, name)
    station_ids = services.sde.stations_in_system(system.system_id)
    station_names, (kills, jumps, activity) = await asyncio.gather(
        services.names.entity_names(station_ids), _activity(services)
    )
    return envelope(
        {
            "system": system.name,
            "system_id": system.system_id,
            "constellation": system.constellation_name,
            "region": system.region_name,
            "security": display_security(system.security),
            "security_raw": round(system.security, 4),
            "security_class": security_class(system.security),
            "stations": sorted(station_names.get(i, f"#{i}") for i in station_ids),
            "station_count": len(station_ids),
            **_activity_fields(activity, system.system_id),
        },
        kills,
        jumps,
        hints=["Kills und Sprünge beziehen sich auf die letzte Stunde."],
    )


# ---------------------------------------------------------------------- Registrierung

NamesArg = Annotated[
    list[str] | None, Field(description="Namen (englisch) für Name → ID, z. B. ['Jita', 'Tritanium']")
]
IdsArg = Annotated[list[int] | None, Field(description="IDs für ID → Name")]
ItemsArg = Annotated[list[str], Field(description="1–20 Items als englischer Name oder Type-ID")]
HubArg = Annotated[
    str | None,
    Field(description="Handelsknoten: jita, amarr, dodixie, rens oder hek (Standard aus Konfiguration)"),
]
RegionArg = Annotated[
    str | None, Field(description="Statt Hub: ganze Region (englischer Name oder ID), ohne Stationsfilter")
]
SystemArg = Annotated[str, Field(description="Sonnensystem (Name wie im Spiel oder ID)")]
ModeArg = Annotated[
    Literal["shortest", "secure", "insecure"],
    Field(description="shortest = kürzeste, secure = möglichst Highsec, insecure = möglichst Low-/Nullsec"),
]


def register_universe_tools(server: MCPServer, services: Services) -> None:
    @server.tool(name="resolve_names", annotations=TOOL_ANNOTATIONS)
    @tool_guard
    async def resolve_names_tool(names: NamesArg = None, ids: IdsArg = None) -> dict[str, Any]:
        """Löst Namen zu IDs auf (Items, Systeme, Stationen, Charaktere, Corps, Allianzen …) und IDs zu
        Namen, gruppiert nach Kategorie; höchstens 100 Einträge."""
        return await resolve_names(services, names, ids)

    @server.tool(name="get_market_prices", annotations=TOOL_ANNOTATIONS)
    @tool_guard
    async def get_market_prices_tool(
        items: ItemsArg, hub: HubArg = None, region: RegionArg = None
    ) -> dict[str, Any]:
        """Aktuelle Marktpreise für 1–20 Items an einem Handelsknoten (nur Orders der Hub-Station) oder in
        einer Region: bester Kauf-/Verkaufspreis, Volumen, Spread in Prozent, Anzahl Orders sowie
        von ESI berechneter Durchschnittspreis (`average_price`, `adjusted_price`)."""
        return await get_market_prices(services, items, hub, region)

    @server.tool(name="get_route", annotations=TOOL_ANNOTATIONS)
    @tool_guard
    async def get_route_tool(
        origin: SystemArg, destination: SystemArg, mode: ModeArg = "shortest"
    ) -> dict[str, Any]:
        """Route zwischen zwei Systemen mit Sicherheitsstatus, Region sowie Kills und Sprüngen der letzten
        Stunde je System; Summen für Low-/Nullsec-Systeme und Kills."""
        return await get_route(services, origin, destination, mode)

    @server.tool(name="get_system_info", annotations=TOOL_ANNOTATIONS)
    @tool_guard
    async def get_system_info_tool(name: SystemArg) -> dict[str, Any]:
        """Sonnensystem: Region, Konstellation, Sicherheitsstatus, NPC-Stationen sowie Kills und Sprünge
        der letzten Stunde."""
        return await get_system_info(services, name)
