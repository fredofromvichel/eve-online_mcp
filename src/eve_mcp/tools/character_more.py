"""Weitere Charakter-Tools: Assets, Wallet, Marktorders, Standings, LP, gespeicherte Fittings."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from eve_mcp.capabilities import TOOL_SCOPES
from eve_mcp.esi import EsiError
from eve_mcp.names import LocationInfo
from eve_mcp.security import display_security
from eve_mcp.services import Services
from eve_mcp.tools.common import (
    DEFAULT_LIMIT,
    TOOL_ANNOTATIONS,
    CharacterArg,
    LimitArg,
    envelope,
    esi_hint,
    iso,
    resolve_character,
    tool_guard,
)

log = logging.getLogger(__name__)

PAGED_BUDGET_SECONDS = 8.0
# get_assets: Seitenabruf und Namensauflösung teilen sich das Tool-Budget von 9 s
ASSET_PAGED_BUDGET_SECONDS = 5.0
ASSET_ENRICH_SECONDS = 3.0
HINT_ASSET_NAMES = (
    "Zeitlimit: Standort- und Containernamen konnten nicht vollständig aufgelöst werden, "
    "fehlende Standorte sind als ID (#…) angegeben. Erneute Abfrage nutzt den Cache."
)
ASSET_NAMES_BATCH = 1000
SLOT_SECTIONS = ("LoSlot", "MedSlot", "HiSlot", "RigSlot", "SubSystemSlot")
BAY_SECTIONS = ("DroneBay", "FighterBay")
_SLOT_RE = re.compile(r"^([A-Za-z]+?)(\d+)$")


def _time(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _money(value: float) -> float:
    return round(float(value), 2)


def _contains(needle: str | None, *haystacks: str | None) -> bool:
    text = (needle or "").strip().casefold()
    return not text or any(text in (h or "").casefold() for h in haystacks)


# ---------------------------------------------------------------------- Assets


async def _asset_names(
    services: Services, character_id: int, item_ids: list[int], hints: list[str]
) -> dict[int, str]:
    names: dict[int, str] = {}
    for start in range(0, len(item_ids), ASSET_NAMES_BATCH):
        chunk = item_ids[start : start + ASSET_NAMES_BATCH]
        try:
            result = await services.esi.post(
                f"/characters/{character_id}/assets/names", chunk, character_id=character_id
            )
        except EsiError as exc:
            hints.append(esi_hint("Schiffs-/Containernamen", exc))
            return names
        for entry in result.data or []:
            name = str(entry.get("name") or "").strip()
            if name and name != "None":
                names[int(entry["item_id"])] = name
    return names


async def get_assets(
    services: Services, character: str | None, name_contains: str | None, location: str | None, limit: int
) -> dict[str, Any]:
    char = await resolve_character(services, character, TOOL_SCOPES["get_assets"][0])
    cid = char.character_id
    result = await services.esi.get_paged(
        f"/characters/{cid}/assets",
        character_id=cid,
        budget_seconds=min(PAGED_BUDGET_SECONDS, ASSET_PAGED_BUDGET_SECONDS),
    )
    assets: list[dict[str, Any]] = result.data or []
    by_id = {int(a["item_id"]): a for a in assets}

    def top_location(asset: dict[str, Any]) -> int:
        seen: set[int] = set()
        location_id = int(asset["location_id"])
        while location_id in by_id and location_id not in seen:
            seen.add(location_id)
            location_id = int(by_id[location_id]["location_id"])
        return location_id

    hints: list[str] = []
    partial = False
    parents = sorted({int(a["location_id"]) for a in assets if int(a["location_id"]) in by_id})
    types = services.sde.get_types(int(a["type_id"]) for a in assets)
    tops = {int(a["item_id"]): top_location(a) for a in assets}
    top_ids = set(tops.values())
    custom: dict[int, str] = {}
    locations: dict[int, LocationInfo] = {}
    try:
        async with asyncio.timeout(ASSET_ENRICH_SECONDS):
            singletons = [i for i in parents if by_id[i].get("is_singleton")]
            custom = await _asset_names(services, cid, singletons, hints)
            locations = await services.names.locations(top_ids, character_id=cid)
    except TimeoutError:
        partial = True
        hints.append(HINT_ASSET_NAMES)
    for missing in top_ids - locations.keys():
        locations[missing] = LocationInfo(missing, f"#{missing}", "other", None)
    systems = services.sde.get_systems(loc.system_id for loc in locations.values() if loc.system_id)

    def type_name(type_id: int) -> str:
        found = types.get(type_id)
        return found.name if found else f"#{type_id}"

    groups: dict[int, dict[tuple[str, str | None, str | None], dict[str, Any]]] = {}
    for asset in assets:
        item_id = int(asset["item_id"])
        name = type_name(int(asset["type_id"]))
        loc = locations[tops[item_id]]
        system = systems.get(loc.system_id) if loc.system_id else None
        system_name = system.name if system else None
        if not _contains(name_contains, name) or not _contains(location, loc.name, system_name):
            continue
        parent = int(asset["location_id"])
        container = (
            (custom.get(parent) or type_name(int(by_id[parent]["type_id"]))) if parent in by_id else None
        )
        own_name = custom.get(item_id)
        row = groups.setdefault(loc.location_id, {}).setdefault(
            (name, container, own_name), {"type": name, "quantity": 0}
        )
        row["quantity"] += int(asset.get("quantity", 1))
        if own_name:
            row["name"] = own_name
        if container:
            row["container"] = container

    output: list[dict[str, Any]] = []
    total_items = sum(len(rows) for rows in groups.values())
    remaining = limit
    for location_id, rows in sorted(groups.items(), key=lambda g: (-len(g[1]), locations[g[0]].name)):
        loc = locations[location_id]
        system = systems.get(loc.system_id) if loc.system_id else None
        items = sorted(rows.values(), key=lambda r: ("container" in r, r.get("container") or "", r["type"]))
        if remaining <= 0:
            break
        output.append(
            {
                "location": loc.name,
                "location_kind": loc.kind,
                "system": system.name if system else None,
                "security": display_security(system.security) if system else None,
                "items": items[:remaining],
                "item_count": len(items),
            }
        )
        remaining -= len(items)
    data: dict[str, Any] = {
        "character": char.name,
        "locations": output,
        "total_locations": len(groups),
        "total_items": total_items,
        "total_quantity": sum(r["quantity"] for rows in groups.values() for r in rows.values()),
        "truncated": total_items > limit,
    }
    if partial:
        data["partial"] = True
    return envelope(data, result, hints=hints)


# ---------------------------------------------------------------------- Wallet


async def _location_names(
    services: Services, ids: Iterable[int], character_id: int
) -> dict[int, LocationInfo]:
    return await services.names.locations(ids, character_id=character_id)


async def get_wallet(services: Services, character: str | None, days: int, limit: int) -> dict[str, Any]:
    char = await resolve_character(services, character, TOOL_SCOPES["get_wallet"][0])
    cid = char.character_id
    esi = services.esi
    balance, journal, transactions = await asyncio.gather(
        esi.get(f"/characters/{cid}/wallet", character_id=cid),
        esi.get_paged(
            f"/characters/{cid}/wallet/journal", character_id=cid, budget_seconds=PAGED_BUDGET_SECONDS
        ),
        esi.get(f"/characters/{cid}/wallet/transactions", character_id=cid),
    )
    cutoff = datetime.now(UTC) - timedelta(days=days)
    entries = sorted(
        (j for j in journal.data or [] if _time(j["date"]) >= cutoff), key=lambda j: j["date"], reverse=True
    )
    trades = sorted(
        (t for t in transactions.data or [] if _time(t["date"]) >= cutoff),
        key=lambda t: t["date"],
        reverse=True,
    )
    income = sum(float(j.get("amount", 0)) for j in entries if float(j.get("amount", 0)) > 0)
    expenses = -sum(float(j.get("amount", 0)) for j in entries if float(j.get("amount", 0)) < 0)
    shown_trades = trades[:limit]
    types = services.sde.get_types(int(t["type_id"]) for t in shown_trades)
    places = await _location_names(services, {int(t["location_id"]) for t in shown_trades}, cid)

    def total(trade: dict[str, Any]) -> float:
        return float(trade["unit_price"]) * int(trade["quantity"])

    return envelope(
        {
            "character": char.name,
            "days": days,
            "balance_isk": _money(balance.data or 0.0),
            "income": _money(income),
            "expenses": _money(expenses),
            "net": _money(income - expenses),
            "transactions_bought_isk": _money(sum(total(t) for t in trades if t.get("is_buy"))),
            "transactions_sold_isk": _money(sum(total(t) for t in trades if not t.get("is_buy"))),
            "journal": [
                {
                    "date": iso(_time(j["date"])),
                    "type": j.get("ref_type"),
                    "amount": _money(j.get("amount", 0.0)),
                    "balance": _money(j["balance"]) if j.get("balance") is not None else None,
                    "description": j.get("description"),
                }
                for j in entries[:limit]
            ],
            "journal_count": len(entries),
            "transactions": [
                {
                    "date": iso(_time(t["date"])),
                    "type": types[int(t["type_id"])].name
                    if int(t["type_id"]) in types
                    else f"#{t['type_id']}",
                    "quantity": int(t["quantity"]),
                    "unit_price": float(t["unit_price"]),
                    "total": _money(total(t)),
                    "is_buy": bool(t.get("is_buy")),
                    "location": places[int(t["location_id"])].name,
                }
                for t in shown_trades
            ],
            "transactions_count": len(trades),
            "truncated": len(entries) > limit or len(trades) > limit,
        },
        balance,
        journal,
        transactions,
    )


# ---------------------------------------------------------------------- Marktorders


async def get_market_orders(services: Services, character: str | None, limit: int) -> dict[str, Any]:
    char = await resolve_character(services, character, TOOL_SCOPES["get_market_orders"][0])
    cid = char.character_id
    result = await services.esi.get(f"/characters/{cid}/orders", character_id=cid)
    orders: list[dict[str, Any]] = result.data or []
    types = services.sde.get_types(int(o["type_id"]) for o in orders)
    places = await _location_names(services, {int(o["location_id"]) for o in orders}, cid)
    regions = {rid: services.sde.get_region(rid) for rid in {int(o["region_id"]) for o in orders}}
    rows = []
    for order in sorted(orders, key=lambda o: (bool(o.get("is_buy_order")), o["type_id"])):
        type_id, region = int(order["type_id"]), regions.get(int(order["region_id"]))
        issued = _time(order["issued"])
        rows.append(
            {
                "type": types[type_id].name if type_id in types else f"#{type_id}",
                "is_buy_order": bool(order.get("is_buy_order")),
                "price": float(order["price"]),
                "volume_remain": int(order["volume_remain"]),
                "volume_total": int(order["volume_total"]),
                "location": places[int(order["location_id"])].name,
                "region": region.name if region else f"#{order['region_id']}",
                "range": order.get("range"),
                "issued": iso(issued),
                "expires": iso(issued + timedelta(days=int(order.get("duration", 0)))),
            }
        )
    sells = [o for o in orders if not o.get("is_buy_order")]
    buys = [o for o in orders if o.get("is_buy_order")]
    return envelope(
        {
            "character": char.name,
            "orders": rows[:limit],
            "count_sell": len(sells),
            "count_buy": len(buys),
            "sell_value": _money(sum(float(o["price"]) * int(o["volume_remain"]) for o in sells)),
            "buy_escrow": _money(sum(float(o.get("escrow", 0.0)) for o in buys)),
            "truncated": len(rows) > limit,
        },
        result,
    )


# ---------------------------------------------------------------------- Standings und LP


async def get_standings(services: Services, character: str | None, limit: int) -> dict[str, Any]:
    char = await resolve_character(services, character, TOOL_SCOPES["get_standings"][0])
    cid = char.character_id
    result = await services.esi.get(f"/characters/{cid}/standings", character_id=cid)
    standings: list[dict[str, Any]] = result.data or []
    names = await services.names.entity_names(int(s["from_id"]) for s in standings)
    grouped: dict[str, list[dict[str, Any]]] = {"faction": [], "npc_corp": [], "agent": []}
    for entry in standings:
        row = {
            "name": names.get(int(entry["from_id"]), f"#{entry['from_id']}"),
            "standing": entry["standing"],
        }
        grouped.setdefault(str(entry.get("from_type")), []).append(row)
    for rows in grouped.values():
        rows.sort(key=lambda r: (-float(r["standing"]), r["name"]))
    return envelope(
        {
            "character": char.name,
            "factions": grouped["faction"][:limit],
            "npc_corps": grouped["npc_corp"][:limit],
            "agents": grouped["agent"][:limit],
            "truncated": any(len(rows) > limit for rows in grouped.values()),
        },
        result,
    )


async def get_loyalty_points(services: Services, character: str | None) -> dict[str, Any]:
    char = await resolve_character(services, character, TOOL_SCOPES["get_loyalty_points"][0])
    cid = char.character_id
    result = await services.esi.get(f"/characters/{cid}/loyalty/points", character_id=cid)
    entries: list[dict[str, Any]] = result.data or []
    names = await services.names.entity_names(int(e["corporation_id"]) for e in entries)
    points = sorted(
        (
            (names.get(int(e["corporation_id"]), f"#{e['corporation_id']}"), int(e["loyalty_points"]))
            for e in entries
        ),
        key=lambda entry: (-entry[1], entry[0]),
    )
    rows = [{"corporation": corp, "loyalty_points": lp} for corp, lp in points]
    return envelope(
        {
            "character": char.name,
            "corporations": rows,
            "total_loyalty_points": sum(lp for _, lp in points),
        },
        result,
    )


# ---------------------------------------------------------------------- Fittings


def _slot(flag: str) -> tuple[str, int]:
    match = _SLOT_RE.match(flag)
    return (match.group(1), int(match.group(2))) if match else (flag, 0)


def fitting_to_eft(ship: str, name: str, items: list[tuple[str, str, int]]) -> str:
    """EFT-Text aus (Itemname, Flag, Menge): Low, Mid, High, Rigs, Subsystems, Drohnen/Fighter, Cargo."""
    lines = [f"[{ship}, {name}]"]
    for prefix in SLOT_SECTIONS:
        section = sorted(
            ((_slot(flag)[1], item, qty) for item, flag, qty in items if _slot(flag)[0] == prefix),
            key=lambda entry: entry[0],
        )
        if section:
            lines.append("")
            lines.extend(item for _, item, qty in section for _ in range(max(qty, 1)))
    for bay in (*BAY_SECTIONS, None):
        if bay is None:
            known = (*BAY_SECTIONS, *SLOT_SECTIONS)
            entries = [(item, qty) for item, flag, qty in items if _slot(flag)[0] not in known]
        else:
            entries = [(item, qty) for item, flag, qty in items if flag == bay]
        if entries:
            lines.append("")
            lines.extend(f"{item} x{qty}" for item, qty in entries)
    return "\n".join(lines) + "\n"


async def get_fittings(
    services: Services, character: str | None, name_contains: str | None, limit: int
) -> dict[str, Any]:
    char = await resolve_character(services, character, TOOL_SCOPES["get_fittings"][0])
    cid = char.character_id
    result = await services.esi.get(f"/characters/{cid}/fittings", character_id=cid)
    fittings: list[dict[str, Any]] = result.data or []
    ids = {int(f["ship_type_id"]) for f in fittings} | {
        int(i["type_id"]) for f in fittings for i in f["items"]
    }
    types = services.sde.get_types(ids)

    def type_name(type_id: int) -> str:
        found = types.get(type_id)
        return found.name if found else f"#{type_id}"

    rows = []
    for fit in sorted(fittings, key=lambda f: str(f.get("name", ""))):
        ship = type_name(int(fit["ship_type_id"]))
        if not _contains(name_contains, fit.get("name"), ship):
            continue
        items = [
            (type_name(int(i["type_id"])), str(i["flag"]), int(i.get("quantity", 1))) for i in fit["items"]
        ]
        rows.append(
            {
                "name": fit.get("name"),
                "ship": ship,
                "description": fit.get("description") or None,
                "items": [{"type": n, "flag": f, "quantity": q} for n, f, q in items],
                "eft": fitting_to_eft(ship, str(fit.get("name", "")), items),
            }
        )
    return envelope(
        {
            "character": char.name,
            "fittings": rows[:limit],
            "total_count": len(rows),
            "truncated": len(rows) > limit,
        },
        result,
    )


# ---------------------------------------------------------------------- Registrierung

NameContainsArg = Annotated[str | None, Field(description="Nur Einträge, deren Name diesen Text enthält")]
LocationArg = Annotated[
    str | None, Field(description="Nur Standorte, deren Stations-/Systemname dies enthält")
]
DaysArg = Annotated[int, Field(ge=1, le=30, description="Zeitraum in Tagen (1–30, Standard 7)")]


def register_character_more_tools(server: MCPServer, services: Services) -> None:
    @server.tool(name="get_assets", annotations=TOOL_ANNOTATIONS)
    @tool_guard
    async def get_assets_tool(
        character: CharacterArg = None,
        name_contains: NameContainsArg = None,
        location: LocationArg = None,
        limit: LimitArg = DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        """Assets des Charakters gruppiert nach Standort (Station/Struktur/System mit Sicherheitsstatus);
        Inhalte von Schiffen und Containern werden dem Standort zugeordnet. Filter nach Itemname und
        Standort, Summen über alle Treffer."""
        return await get_assets(services, character, name_contains, location, limit)

    @server.tool(name="get_wallet", annotations=TOOL_ANNOTATIONS)
    @tool_guard
    async def get_wallet_tool(
        character: CharacterArg = None, days: DaysArg = 7, limit: LimitArg = DEFAULT_LIMIT
    ) -> dict[str, Any]:
        """Wallet: Saldo, Journal und Markttransaktionen der letzten `days` Tage mit Einnahmen,
        Ausgaben, Saldo-Änderung und Summen gekaufter/verkaufter Waren."""
        return await get_wallet(services, character, days, limit)

    @server.tool(name="get_market_orders", annotations=TOOL_ANNOTATIONS)
    @tool_guard
    async def get_market_orders_tool(
        character: CharacterArg = None, limit: LimitArg = DEFAULT_LIMIT
    ) -> dict[str, Any]:
        """Eigene offene Marktorders (Kauf/Verkauf) mit Item, Preis, Restmenge, Standort, Region und
        Ablaufdatum sowie Gesamtwert der Verkaufsorders und gebundenem Escrow."""
        return await get_market_orders(services, character, limit)

    @server.tool(name="get_standings", annotations=TOOL_ANNOTATIONS)
    @tool_guard
    async def get_standings_tool(
        character: CharacterArg = None, limit: LimitArg = DEFAULT_LIMIT
    ) -> dict[str, Any]:
        """Standings des Charakters zu Fraktionen, NPC-Corporations und Agenten, absteigend sortiert."""
        return await get_standings(services, character, limit)

    @server.tool(name="get_loyalty_points", annotations=TOOL_ANNOTATIONS)
    @tool_guard
    async def get_loyalty_points_tool(character: CharacterArg = None) -> dict[str, Any]:
        """Loyalty Points (LP) je NPC-Corporation und Summe."""
        return await get_loyalty_points(services, character)

    @server.tool(name="get_fittings", annotations=TOOL_ANNOTATIONS)
    @tool_guard
    async def get_fittings_tool(
        character: CharacterArg = None, name_contains: NameContainsArg = None, limit: LimitArg = DEFAULT_LIMIT
    ) -> dict[str, Any]:
        """Im Spiel gespeicherte Fittings mit Schiff, Modulen und fertigem EFT-Text (für check_fit
        oder zum Import ins Spiel)."""
        return await get_fittings(services, character, name_contains, limit)
