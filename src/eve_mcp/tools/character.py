"""Tools zu Charakterdaten (Übersicht, Skills, Skill-Queue)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from eve_mcp.capabilities import TOOL_SCOPES
from eve_mcp.esi import EsiError, EsiResult
from eve_mcp.security import display_security, security_class
from eve_mcp.services import Services
from eve_mcp.skills import format_duration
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


def _parse_time(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


async def character_overview(services: Services, character: str | None) -> dict[str, Any]:
    char = await resolve_character(services, character)
    cid = char.character_id
    esi = services.esi
    labels = ("Standort", "Schiff", "Online-Status", "Wallet", "Skills")
    public, *parts = await asyncio.gather(
        esi.get(f"/characters/{cid}"),
        esi.get(f"/characters/{cid}/location", character_id=cid),
        esi.get(f"/characters/{cid}/ship", character_id=cid),
        esi.get(f"/characters/{cid}/online", character_id=cid),
        esi.get(f"/characters/{cid}/wallet", character_id=cid),
        esi.get(f"/characters/{cid}/skills", character_id=cid),
        return_exceptions=True,
    )
    if isinstance(public, BaseException):
        raise public
    results: list[EsiResult] = [public]
    hints: list[str] = []
    data: list[Any] = []
    for label, part in zip(labels, parts, strict=True):
        if isinstance(part, EsiError):
            hints.append(esi_hint(label, part))
            data.append(None)
        elif isinstance(part, BaseException):
            raise part
        else:
            results.append(part)
            data.append(part.data)
    location, ship, online, wallet, skills = data

    info = public.data
    corp_id, alliance_id = info.get("corporation_id"), info.get("alliance_id")
    names = await services.names.entity_names([i for i in (corp_id, alliance_id) if i])

    location_out: dict[str, Any] | None = None
    if location:
        system = services.sde.get_system(int(location["solar_system_id"]))
        place_id = location.get("station_id") or location.get("structure_id")
        place = None
        if place_id:
            place = (await services.names.locations([place_id], character_id=cid))[int(place_id)]
        location_out = {
            "system": system.name if system else f"#{location['solar_system_id']}",
            "security": display_security(system.security) if system else None,
            "security_class": security_class(system.security) if system else None,
            "region": system.region_name if system else None,
            "station": place.name if place else None,
            "docked": place is not None,
        }

    return envelope(
        {
            "character_id": cid,
            "name": info.get("name", char.name),
            "corporation": names.get(corp_id) if corp_id else None,
            "alliance": names.get(alliance_id) if alliance_id else None,
            "security_status": round(float(info.get("security_status", 0.0)), 2),
            "location": location_out,
            "ship": (
                {"type": services.names.type_name(int(ship["ship_type_id"])), "name": ship.get("ship_name")}
                if ship
                else None
            ),
            "online": online.get("online") if online else None,
            "last_login": online.get("last_login") if online else None,
            "wallet_isk": float(wallet) if wallet is not None else None,
            "total_sp": skills.get("total_sp") if skills else None,
            "unallocated_sp": skills.get("unallocated_sp", 0) if skills else None,
        },
        *results,
        hints=hints,
    )


async def get_skills(
    services: Services, character: str | None, name_contains: str | None, group: str | None, limit: int
) -> dict[str, Any]:
    char = await resolve_character(services, character, TOOL_SCOPES["get_skills"][0])
    cid = char.character_id
    result = await services.esi.get(f"/characters/{cid}/skills", character_id=cid)
    data = result.data or {}
    skills = data.get("skills", [])
    types = services.sde.get_types(int(s["skill_id"]) for s in skills)
    name_filter = (name_contains or "").strip().casefold()
    group_filter = (group or "").strip().casefold()
    rows: list[dict[str, Any]] = []
    for skill in skills:
        sde_type = types.get(int(skill["skill_id"]))
        name = sde_type.name if sde_type else f"#{skill['skill_id']}"
        group_name = sde_type.group_name if sde_type else None
        if name_filter and name_filter not in name.casefold():
            continue
        if group_filter and group_filter not in (group_name or "").casefold():
            continue
        row: dict[str, Any] = {
            "name": name,
            "group": group_name,
            "level": skill.get("trained_skill_level", 0),
            "skillpoints": skill.get("skillpoints_in_skill", 0),
        }
        active = skill.get("active_skill_level")
        if active is not None and active < row["level"]:
            row["active_level"] = active  # Alpha-Klon: nur bis zu dieser Stufe wirksam
        rows.append(row)
    rows.sort(key=lambda r: (r["group"] or "", r["name"]))
    return envelope(
        {
            "character": char.name,
            "skills": rows[:limit],
            "total_count": len(rows),
            "total_sp": sum(r["skillpoints"] for r in rows),
            "truncated": len(rows) > limit,
            "character_total_sp": data.get("total_sp"),
            "unallocated_sp": data.get("unallocated_sp", 0),
        },
        result,
    )


async def get_skill_queue(services: Services, character: str | None, limit: int) -> dict[str, Any]:
    char = await resolve_character(services, character, TOOL_SCOPES["get_skill_queue"][0])
    cid = char.character_id
    result = await services.esi.get(f"/characters/{cid}/skillqueue", character_id=cid)
    entries = sorted(result.data or [], key=lambda e: int(e.get("queue_position", 0)))
    types = services.sde.get_types(int(e["skill_id"]) for e in entries)
    now = datetime.now(UTC)
    queue: list[dict[str, Any]] = []
    finishes: list[datetime] = []
    for entry in entries:
        sde_type = types.get(int(entry["skill_id"]))
        finish = _parse_time(entry.get("finish_date"))
        item: dict[str, Any] = {
            "position": entry.get("queue_position"),
            "skill": sde_type.name if sde_type else f"#{entry['skill_id']}",
            "finished_level": entry.get("finished_level"),
            "start_date": iso(_parse_time(entry.get("start_date"))),
            "finish_date": iso(finish),
        }
        if finish is not None:
            finishes.append(finish)
            seconds = int((finish - now).total_seconds())
            item["remaining"] = format_duration(seconds) if seconds > 0 else "fertig"
        queue.append(item)
    paused = bool(entries) and not finishes
    hints = []
    if not entries:
        hints.append("Die Skill-Queue ist leer.")
    elif paused:
        hints.append("Die Skill-Queue ist pausiert (keine Endzeiten).")
    return envelope(
        {
            "character": char.name,
            "queue": queue[:limit],
            "total_count": len(queue),
            "truncated": len(queue) > limit,
            "queue_end": iso(max(finishes)) if finishes else None,
            "paused": paused,
        },
        result,
        hints=hints,
    )


NameContainsArg = Annotated[
    str | None, Field(description="Nur Skills, deren Name diesen Text enthält (ohne Groß-/Kleinschreibung)")
]
GroupArg = Annotated[
    str | None, Field(description="Nur Skills dieser Skill-Gruppe, z. B. 'Gunnery', 'Navigation'")
]


def register_character_tools(server: MCPServer, services: Services) -> None:
    @server.tool(name="character_overview", annotations=TOOL_ANNOTATIONS)
    @tool_guard
    async def character_overview_tool(character: CharacterArg = None) -> dict[str, Any]:
        """Überblick über einen Charakter: Name, Corp/Allianz, Sicherheitsstatus, Standort (System
        mit Sicherheitsstatus und Station/Struktur), aktuelles Schiff, online, Wallet (ISK), Skillpunkte."""
        return await character_overview(services, character)

    @server.tool(name="get_skills", annotations=TOOL_ANNOTATIONS)
    @tool_guard
    async def get_skills_tool(
        character: CharacterArg = None,
        name_contains: NameContainsArg = None,
        group: GroupArg = None,
        limit: LimitArg = DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        """Trainierte Skills mit Stufe und Skillpunkten, optional gefiltert nach Name oder Skill-Gruppe;
        mit Gesamtzahl und SP-Summe der Treffer."""
        return await get_skills(services, character, name_contains, group, limit)

    @server.tool(name="get_skill_queue", annotations=TOOL_ANNOTATIONS)
    @tool_guard
    async def get_skill_queue_tool(
        character: CharacterArg = None, limit: LimitArg = DEFAULT_LIMIT
    ) -> dict[str, Any]:
        """Aktuelle Skill-Queue mit Zielstufe, Endzeit je Eintrag, Restzeit und Ende der gesamten Queue."""
        return await get_skill_queue(services, character, limit)
