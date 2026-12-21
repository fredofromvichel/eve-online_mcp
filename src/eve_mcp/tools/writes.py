"""Schreibende Tools: Fittings speichern/löschen und Fenster im Spielclient öffnen (DESIGN §11)."""

from __future__ import annotations

from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

from eve_mcp.capabilities import TOOL_SCOPES
from eve_mcp.eft import EftParseError, parse_eft
from eve_mcp.esi import EsiError, EsiNotFound
from eve_mcp.fitting import DESCRIPTION_MAX, NAME_MAX, FittingBuildError, build_fitting
from eve_mcp.services import Services
from eve_mcp.tokens import StoredCharacter
from eve_mcp.tools.common import (
    HINT_CLIENT_ONLINE,
    CharacterArg,
    coded_error,
    envelope,
    perform_write,
    resolve_character,
    tool_guard,
)

SAVE_ANNOTATIONS = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=True
)
DELETE_ANNOTATIONS = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=True
)
WINDOW_ANNOTATIONS = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=True
)
HINT_FITTING = (
    "Im Spiel unter Fitting → Personal Fittings (Fenster ggf. neu öffnen); „Buy Fit“ kauft die Teile."
)
LIMIT_WORDS = ("limit", "maximum", "too many")
INFO_ID_CATEGORIES = (
    "characters", "corporations", "alliances", "stations", "factions",
    "regions", "constellations", "systems", "inventory_types", "agents",
)  # fmt: skip


# ---------------------------------------------------------------------- Fittings


async def save_fitting(
    services: Services, eft: str, name: str | None, description: str | None, character: str | None
) -> dict[str, Any]:
    char = await resolve_character(services, character, TOOL_SCOPES["save_fitting"][0])
    try:
        built = build_fitting(parse_eft(eft), services.sde, name=name, description=description)
    except EftParseError as exc:
        raise coded_error("invalid_eft", str(exc)) from exc
    except FittingBuildError as exc:
        raise coded_error(exc.code, exc.message) from exc
    path = f"/characters/{char.character_id}/fittings"

    async def post() -> Any:
        try:
            return await services.esi.write(
                "POST", path, json_body=built.esi_body(), character_id=char.character_id
            )
        except EsiError as exc:
            if exc.status == 400 and any(word in exc.message.lower() for word in LIMIT_WORDS):
                raise coded_error(
                    "fitting_limit_reached",
                    f"Höchstzahl gespeicherter Fittings erreicht ({exc.message}); im Spiel alte Fittings "
                    "löschen.",
                ) from exc
            raise

    data = await perform_write(services, char, "save_fitting", f"{built.name} ({built.ship_name})", post)
    fitting_id = int((data or {})["fitting_id"])
    services.writes.remember_fitting(char.character_id, fitting_id, built.name)
    return envelope(
        {
            "character": char.name,
            "fitting_id": fitting_id,
            "name": built.name,
            "ship": built.ship_name,
            "item_count": len(built.items),
            "slots": built.slots,
        },
        hints=[HINT_FITTING],
    )


async def delete_fitting(services: Services, fitting_id: int, character: str | None) -> dict[str, Any]:
    char = await resolve_character(services, character, TOOL_SCOPES["delete_fitting"][0])
    name = services.writes.own_fitting(char.character_id, fitting_id)
    if name is None:
        raise coded_error(
            "not_own_fitting",
            f"Fitting {fitting_id} wurde nicht über diesen Server angelegt; gelöscht werden dürfen nur "
            "Fittings aus save_fitting. Andere Fittings bitte im Spiel löschen.",
        )
    path = f"/characters/{char.character_id}/fittings/{fitting_id}"

    async def delete() -> Any:
        return await services.esi.write("DELETE", path, character_id=char.character_id)

    try:
        await perform_write(services, char, "delete_fitting", f"{name} ({fitting_id})", delete)
    except EsiNotFound as exc:
        services.writes.forget_fitting(char.character_id, fitting_id)
        raise coded_error(
            "not_found", f"Fitting {fitting_id} „{name}“ nicht gefunden (im Spiel schon gelöscht?)."
        ) from exc
    services.writes.forget_fitting(char.character_id, fitting_id)
    return envelope({"character": char.name, "fitting_id": fitting_id, "name": name, "deleted": True})


# ---------------------------------------------------------------------- Fenster


async def _resolve_type(services: Services, item: str) -> tuple[int, str, bool]:
    text = item.strip()
    found = (
        services.sde.get_type(int(text))
        if text.isdigit()
        else services.sde.find_types([text]).get(text.lower())
    )
    if found is None:
        raise coded_error(
            "unresolved_items", f"Unbekanntes Item „{item}“ (englischer Name wie im Spiel oder Type-ID)."
        )
    return found.type_id, found.name, found.market_group_id is not None


async def _resolve_target(services: Services, target: str) -> tuple[int, str]:
    text = target.strip()
    if text.isdigit():
        return int(text), text
    system = services.sde.find_system(text)
    if system:
        return system.system_id, system.name
    item = services.sde.find_types([text]).get(text.lower())
    if item:
        return item.type_id, item.name
    ids = (await services.esi.post("/universe/ids", [text])).data or {}
    for category in INFO_ID_CATEGORIES:
        hits = ids.get(category) or []
        if hits:
            return int(hits[0]["id"]), str(hits[0]["name"])
    raise coded_error(
        "unresolved_items",
        f"Unbekanntes Ziel „{target}“ (Item, Charakter, Corp, Allianz, System, Station oder ID).",
    )


async def _open_window(
    services: Services, char: StoredCharacter, tool: str, path: str, params: dict[str, int], target: str
) -> None:
    async def post() -> Any:
        return await services.esi.write("POST", path, params=params, character_id=char.character_id)

    await perform_write(services, char, tool, target, post)


async def open_market_window(services: Services, item: str, character: str | None) -> dict[str, Any]:
    char = await resolve_character(services, character, TOOL_SCOPES["open_market_window"][0])
    type_id, name, on_market = await _resolve_type(services, item)
    await _open_window(
        services, char, "open_market_window", "/ui/openwindow/marketdetails", {"type_id": type_id}, name
    )
    hints = [HINT_CLIENT_ONLINE]
    if not on_market:
        hints.append(f"{name} ist nicht auf dem Markt handelbar; das Fenster bleibt evtl. leer.")
    return envelope({"character": char.name, "item": name, "type_id": type_id, "opened": True}, hints=hints)


async def open_info_window(services: Services, target: str, character: str | None) -> dict[str, Any]:
    char = await resolve_character(services, character, TOOL_SCOPES["open_info_window"][0])
    target_id, name = await _resolve_target(services, target)
    await _open_window(
        services, char, "open_info_window", "/ui/openwindow/information", {"target_id": target_id}, name
    )
    return envelope(
        {"character": char.name, "target": name, "target_id": target_id, "opened": True},
        hints=[HINT_CLIENT_ONLINE],
    )


async def open_contract_window(services: Services, contract_id: int, character: str | None) -> dict[str, Any]:
    char = await resolve_character(services, character, TOOL_SCOPES["open_contract_window"][0])
    await _open_window(
        services,
        char,
        "open_contract_window",
        "/ui/openwindow/contract",
        {"contract_id": contract_id},
        str(contract_id),
    )
    return envelope(
        {"character": char.name, "contract_id": contract_id, "opened": True}, hints=[HINT_CLIENT_ONLINE]
    )


# ---------------------------------------------------------------------- Registrierung

EftArg = Annotated[str, Field(description="Fitting im EFT-Format (im Spiel: Fitting → Copy to Clipboard)")]
NameArg = Annotated[
    str | None,
    Field(max_length=NAME_MAX, description=f"Name im Spiel (max. {NAME_MAX} Zeichen); leer = aus EFT"),
]
DescriptionArg = Annotated[
    str | None,
    Field(max_length=DESCRIPTION_MAX, description=f"Beschreibung (max. {DESCRIPTION_MAX} Zeichen)"),
]
FittingIdArg = Annotated[int, Field(ge=1, description="fitting_id aus save_fitting")]
ItemArg = Annotated[str, Field(description="Item: englischer Name wie im Spiel oder Type-ID")]
TargetArg = Annotated[
    str, Field(description="Item, Charakter, Corporation, Allianz, System oder Station (Name oder ID)")
]
ContractIdArg = Annotated[int, Field(ge=1, description="contract_id, z. B. aus esi_get Verträge")]


def register_write_tools(server: MCPServer, services: Services) -> None:
    @server.tool(name="save_fitting", annotations=SAVE_ANNOTATIONS)
    @tool_guard
    async def save_fitting_tool(
        eft: EftArg, name: NameArg = None, description: DescriptionArg = None, character: CharacterArg = None
    ) -> dict[str, Any]:
        """SCHREIBT ins Spiel: speichert ein EFT-Fitting unter „Personal Fittings“. Nur auf ausdrücklichen
        Wunsch des Nutzers aufrufen. Speichert nichts, wenn ein Name unbekannt ist oder zu viele Module
        für die Slots des Schiffs angegeben sind."""
        return await save_fitting(services, eft, name, description, character)

    @server.tool(name="delete_fitting", annotations=DELETE_ANNOTATIONS)
    @tool_guard
    async def delete_fitting_tool(fitting_id: FittingIdArg, character: CharacterArg = None) -> dict[str, Any]:
        """SCHREIBT ins Spiel: löscht ein Fitting endgültig – nur solche, die über save_fitting angelegt
        wurden. Nur auf ausdrücklichen Wunsch des Nutzers aufrufen."""
        return await delete_fitting(services, fitting_id, character)

    @server.tool(name="open_market_window", annotations=WINDOW_ANNOTATIONS)
    @tool_guard
    async def open_market_window_tool(item: ItemArg, character: CharacterArg = None) -> dict[str, Any]:
        """ÖFFNET ein Fenster im Client: Marktansicht eines Items. Nur auf ausdrücklichen Wunsch des
        Nutzers aufrufen. Wirkt nur, wenn der Charakter im Spiel eingeloggt ist."""
        return await open_market_window(services, item, character)

    @server.tool(name="open_info_window", annotations=WINDOW_ANNOTATIONS)
    @tool_guard
    async def open_info_window_tool(target: TargetArg, character: CharacterArg = None) -> dict[str, Any]:
        """ÖFFNET ein Fenster im Client: Info-Fenster zu Item, Charakter, Corporation, Allianz, System oder
        Station. Nur auf ausdrücklichen Wunsch des Nutzers aufrufen. Wirkt nur bei eingeloggtem Charakter."""
        return await open_info_window(services, target, character)

    @server.tool(name="open_contract_window", annotations=WINDOW_ANNOTATIONS)
    @tool_guard
    async def open_contract_window_tool(
        contract_id: ContractIdArg, character: CharacterArg = None
    ) -> dict[str, Any]:
        """ÖFFNET ein Fenster im Client: Vertragsansicht zu einer contract_id. Nur auf ausdrücklichen Wunsch
        des Nutzers aufrufen. Wirkt nur bei eingeloggtem Charakter."""
        return await open_contract_window(services, contract_id, character)
