"""Tools zu Fittings und Item-Daten (check_fit, get_type_info)."""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from eve_mcp.capabilities import TOOL_SCOPES
from eve_mcp.eft import EftParseError, parse_eft
from eve_mcp.sde import SdeType
from eve_mcp.services import Services
from eve_mcp.skills import (
    REQUIRED_SKILL_ATTRS,
    TrainedSkill,
    direct_requirements,
    format_duration,
    missing_skills,
    requirement_closure,
)
from eve_mcp.tools.common import TOOL_ANNOTATIONS, CharacterArg, envelope, resolve_character, tool_guard

CATEGORY_SHIP = 6
FLYABLE_CARGO_CATEGORIES = {18, 87}  # Drohnen, Fighter
SHIP_FITTING = {"powergrid": 11, "cpu": 48, "calibration": 1132}
MODULE_FITTING = {"powergrid": 30, "cpu": 50, "calibration": 1153}
SHIP_SLOTS = {
    "high": 14,
    "mid": 13,
    "low": 12,
    "rig": 1137,
    "turret_hardpoints": 102,
    "launcher_hardpoints": 101,
}
SKILL_ATTR_IDS = {attr for pair in REQUIRED_SKILL_ATTRS for attr in pair}
MAX_ATTRIBUTES = 80
OMEGA_HINT = (
    "Trainingszeiten gelten für Omega-Klone mit den aktuellen Charakterattributen "
    "(ohne Booster, Alpha-Klone trainieren halb so schnell)."
)


def _number(value: float) -> float | int:
    return int(value) if float(value).is_integer() else round(value, 4)


async def check_fit(services: Services, eft: str, character: str | None) -> dict[str, Any]:
    try:
        fit = parse_eft(eft)
    except EftParseError as exc:
        raise ToolError(str(exc)) from exc
    char = await resolve_character(services, character, TOOL_SCOPES["check_fit"][0])
    cid = char.character_id
    sde = services.sde

    names = [fit.ship]
    for item in fit.items:
        names.append(item.name)
        if item.charge:
            names.append(item.charge)
    types = sde.find_types(names)
    unresolved = list(dict.fromkeys(n for n in names if n.strip().lower() not in types))

    def lookup(name: str) -> SdeType | None:
        return types.get(name.strip().lower())

    required_items: dict[str, SdeType] = {}
    cargo_ignored: list[str] = []
    ship = lookup(fit.ship)
    if ship:
        required_items[ship.name] = ship
    for item in fit.items:
        sde_type = lookup(item.name)
        if item.section == "drone_or_cargo":
            if sde_type and sde_type.category_id in FLYABLE_CARGO_CATEGORIES:
                required_items[sde_type.name] = sde_type
            elif sde_type:
                cargo_ignored.append(sde_type.name)
            continue
        if sde_type:
            required_items[sde_type.name] = sde_type
        charge = lookup(item.charge) if item.charge else None
        if charge:
            required_items[charge.name] = charge

    attrs_of = sde.type_attributes
    roots: dict[int, int] = {}
    required_by: dict[int, set[str]] = {}
    for item_name, sde_type in required_items.items():
        for skill_id, level in direct_requirements(attrs_of(sde_type.type_id)).items():
            roots[skill_id] = max(level, roots.get(skill_id, 0))
            required_by.setdefault(skill_id, set()).add(item_name)
    closure = requirement_closure(roots, attrs_of)
    skill_types = sde.get_types(closure)

    def skill_name(skill_id: int) -> str:
        found = skill_types.get(skill_id)
        return found.name if found else f"#{skill_id}"

    for skill_id in closure:
        for prerequisite in direct_requirements(attrs_of(skill_id)):
            required_by.setdefault(prerequisite, set()).add(skill_name(skill_id))

    skills_result, attributes_result = await asyncio.gather(
        services.esi.get(f"/characters/{cid}/skills", character_id=cid),
        services.esi.get(f"/characters/{cid}/attributes", character_id=cid),
    )
    trained = {
        int(s["skill_id"]): TrainedSkill(
            int(s.get("trained_skill_level", 0)), int(s.get("skillpoints_in_skill", 0))
        )
        for s in (skills_result.data or {}).get("skills", [])
    }
    char_attributes = {k: int(v) for k, v in (attributes_result.data or {}).items() if isinstance(v, int)}
    missing = missing_skills(closure, trained, attrs_of, char_attributes)

    hints = [OMEGA_HINT]
    if unresolved:
        hints.append(
            "Nicht erkannte Namen (nicht geprüft, Schreibweise wie im Spiel verwenden): "
            + ", ".join(unresolved)
        )
    if not ship:
        hints.append(f"Schiffstyp „{fit.ship}“ nicht gefunden.")
    return envelope(
        {
            "character": char.name,
            "ship": ship.name if ship else fit.ship,
            "fit_name": fit.name,
            "flyable": not missing and not unresolved,
            "unresolved": unresolved,
            "cargo_ignored": list(dict.fromkeys(cargo_ignored)),
            "missing_skills": [
                {
                    "skill": skill_name(m.skill_id),
                    "current_level": m.current_level,
                    "required_level": m.required_level,
                    "required_by": sorted(required_by.get(m.skill_id, set())),
                    "sp_needed": m.sp_needed,
                    "training_time": format_duration(m.seconds),
                }
                for m in missing
            ],
            "total_training_time": format_duration(sum(m.seconds for m in missing)),
            "training_order": [skill_name(m.skill_id) for m in missing],
        },
        skills_result,
        attributes_result,
        hints=hints,
    )


def _find_type(services: Services, name_or_id: str) -> SdeType:
    text = name_or_id.strip()
    sde = services.sde
    if text.isdigit():
        found = sde.get_type(int(text))
        if found:
            return found
        raise ToolError(f"Kein Item mit der ID {text}.")
    match = sde.find_types([text]).get(text.lower())
    if match:
        return match
    suggestions = [t.name for t in sde.search_types(text, limit=8)]
    if suggestions:
        raise ToolError(f"Unbekannter Name „{text}“. Meinten Sie: {', '.join(suggestions)}?")
    raise ToolError(f"Keine Treffer für „{text}“ (englische Itemnamen verwenden).")


def get_type_info(services: Services, name_or_id: str) -> dict[str, Any]:
    sde = services.sde
    sde_type = _find_type(services, name_or_id)
    attrs = sde.type_attributes(sde_type.type_id)
    meta = sde.get_attributes(attrs)
    is_ship = sde_type.category_id == CATEGORY_SHIP

    fitting_ids = SHIP_FITTING if is_ship else MODULE_FITTING
    fitting: dict[str, Any] | None = None
    if any(attr in attrs for attr in fitting_ids.values()):
        fitting = {"kind": "output" if is_ship else "usage"}
        fitting.update({key: _number(attrs[a]) if a in attrs else None for key, a in fitting_ids.items()})

    requirements = direct_requirements(attrs)
    skill_types = sde.get_types(requirements)
    attributes: list[dict[str, Any]] = []
    for attr_id, value in attrs.items():
        info = meta.get(attr_id)
        if info is None or not info.display_name or attr_id in SKILL_ATTR_IDS:
            continue
        shown: Any = _number(value)
        if info.unit_name == "typeID":
            shown = services.names.type_name(int(value))
        attributes.append(
            {"name": info.name, "display_name": info.display_name, "value": shown, "unit": info.unit_name}
        )
    attributes.sort(key=lambda a: a["display_name"])

    data: dict[str, Any] = {
        "type_id": sde_type.type_id,
        "name": sde_type.name,
        "group": sde_type.group_name,
        "category": sde_type.category_name,
        "published": sde_type.published,
        "volume": sde_type.volume,
    }
    if fitting:
        data["fitting"] = fitting
    if is_ship:
        data["slots"] = {key: int(attrs.get(a, 0)) for key, a in SHIP_SLOTS.items()}
    data["required_skills"] = [
        {"skill": skill_types[s].name if s in skill_types else f"#{s}", "level": level}
        for s, level in requirements.items()
    ]
    data["attributes"] = attributes[:MAX_ATTRIBUTES]
    data["attributes_truncated"] = len(attributes) > MAX_ATTRIBUTES
    data["sde_release"] = sde.release()
    return envelope(data)


EftArg = Annotated[
    str,
    Field(description="Fitting im EFT-Format (im Spiel: Fitting-Fenster → Copy to Clipboard)"),
]
NameOrIdArg = Annotated[str, Field(description="Englischer Itemname (z. B. 'Thorax') oder Type-ID")]


def register_fit_tools(server: MCPServer, services: Services) -> None:
    @server.tool(name="check_fit", annotations=TOOL_ANNOTATIONS)
    @tool_guard
    async def check_fit_tool(eft: EftArg, character: CharacterArg = None) -> dict[str, Any]:
        """Prüft, ob ein Charakter ein Fitting (EFT-Text) fliegen kann: löst Schiff, Module, Ladungen
        und Drohnen auf, ermittelt alle benötigten Skills inkl. Voraussetzungskette und vergleicht mit
        den trainierten Skills. Liefert fehlende Skills mit SP, Trainingszeit und Reihenfolge."""
        return await check_fit(services, eft, character)

    @server.tool(name="get_type_info", annotations=TOOL_ANNOTATIONS)
    @tool_guard
    async def get_type_info_tool(name_or_id: NameOrIdArg) -> dict[str, Any]:
        """Item- oder Schiffsdaten: Gruppe, Kategorie, Fitting-Werte (Powergrid, CPU, Kalibrierung),
        Slots und Hardpoints, benötigte Skills und Dogma-Attribute mit Klartextnamen und Einheit."""
        return get_type_info(services, name_or_id)
