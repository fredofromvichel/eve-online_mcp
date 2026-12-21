from __future__ import annotations

import time
from collections.abc import AsyncIterator
from datetime import datetime, timedelta

import httpx
import pytest
import respx
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from eve_mcp.config import Settings
from eve_mcp.hubs import HUBS
from eve_mcp.services import Services
from eve_mcp.sso import SCOPES, TokenSet
from tests.conftest import TEST_CHAR_NAME
from tests.toolkit import (
    ACCESS_TOKEN,
    ALLIANCE_ID,
    ALLIANCE_NAME,
    CID,
    CORP_ID,
    CORP_NAME,
    ESI,
    call,
    esi_get,
    make_server,
    make_services,
    mock_universe_names,
)

STRUCTURE_ID = 1035466617946
SKILLS = {
    "skills": [
        {"skill_id": 3300, "trained_skill_level": 4, "active_skill_level": 4, "skillpoints_in_skill": 45255},
        {"skill_id": 3304, "trained_skill_level": 3, "active_skill_level": 3, "skillpoints_in_skill": 24000},
        {"skill_id": 3332, "trained_skill_level": 3, "active_skill_level": 3, "skillpoints_in_skill": 40000},
        {"skill_id": 3449, "trained_skill_level": 5, "active_skill_level": 5, "skillpoints_in_skill": 256000},
        {"skill_id": 3327, "trained_skill_level": 4, "active_skill_level": 4, "skillpoints_in_skill": 45255},
    ],
    "total_sp": 410510,
    "unallocated_sp": 1000,
}


def mock_overview(router: respx.MockRouter, location: dict[str, int]) -> None:
    esi_get(
        router,
        f"/characters/{CID}",
        {
            "name": TEST_CHAR_NAME,
            "corporation_id": CORP_ID,
            "alliance_id": ALLIANCE_ID,
            "security_status": 1.2345,
            "birthday": "2020-01-01T00:00:00Z",
        },
        expires_in=3600,
    )
    esi_get(router, f"/characters/{CID}/location", location, expires_in=5)
    esi_get(
        router,
        f"/characters/{CID}/ship",
        {"ship_type_id": 627, "ship_item_id": 1000000016991, "ship_name": "Testschiff"},
    )
    esi_get(router, f"/characters/{CID}/online", {"online": True, "last_login": "2026-12-16T08:00:00Z"})
    esi_get(router, f"/characters/{CID}/wallet", 1234567.89)
    esi_get(router, f"/characters/{CID}/skills", SKILLS)
    mock_universe_names(router)


async def test_overview_resolves_names(server: MCPServer, router: respx.MockRouter) -> None:
    mock_overview(router, {"solar_system_id": 30000142, "station_id": 60003760})
    result = await call(server, "character_overview")
    assert result["name"] == TEST_CHAR_NAME
    assert result["character_id"] == CID
    assert result["corporation"] == CORP_NAME
    assert result["alliance"] == ALLIANCE_NAME
    assert result["security_status"] == 1.23
    assert result["location"]["system"] == "Jita"
    assert result["location"]["security"] == 0.9
    assert result["location"]["region"] == "The Forge"
    assert result["location"]["station"] == HUBS["jita"].station_name
    assert result["ship"] == {"type": "Thorax", "name": "Testschiff"}
    assert result["online"] is True
    assert result["wallet_isk"] == 1234567.89
    assert result["total_sp"] == 410510
    assert result["as_of"].endswith("Z")
    as_of = datetime.fromisoformat(result["as_of"])
    cached_until = datetime.fromisoformat(result["cached_until"])
    # frühestes Ablaufdatum aller Teilabfragen (Standort: 5 s)
    assert timedelta(0) <= cached_until - as_of <= timedelta(seconds=10)
    assert "hinweise" not in result


async def test_overview_structure_forbidden(server: MCPServer, router: respx.MockRouter) -> None:
    mock_overview(router, {"solar_system_id": 30000142, "structure_id": STRUCTURE_ID})
    router.get(f"{ESI}/universe/structures/{STRUCTURE_ID}").mock(
        return_value=httpx.Response(403, json={"error": "Forbidden"})
    )
    result = await call(server, "character_overview")
    assert result["location"]["station"] == f"Unbekannte Struktur ({STRUCTURE_ID})"
    assert result["location"]["system"] == "Jita"


async def test_overview_missing_scope_degrades(server: MCPServer, router: respx.MockRouter) -> None:
    mock_overview(router, {"solar_system_id": 30000142})
    router.get(f"{ESI}/characters/{CID}/wallet").mock(
        return_value=httpx.Response(403, json={"error": "token not valid for scope(s)"})
    )
    result = await call(server, "character_overview")
    assert result["wallet_isk"] is None
    assert result["location"]["station"] is None
    assert any("Wallet" in hint for hint in result["hinweise"])


async def test_skills_filter_name_and_group_with_totals(server: MCPServer, router: respx.MockRouter) -> None:
    esi_get(router, f"/characters/{CID}/skills", SKILLS)
    result = await call(server, "get_skills", name_contains="gun")
    assert [s["name"] for s in result["skills"]] == ["Gunnery"]
    assert result["skills"][0] == {"name": "Gunnery", "group": "Gunnery", "level": 4, "skillpoints": 45255}
    assert result["total_count"] == 1
    assert result["total_sp"] == 45255
    by_group = await call(server, "get_skills", group="GUNNERY")
    assert [s["name"] for s in by_group["skills"]] == ["Gunnery", "Medium Hybrid Turret"]
    assert by_group["total_sp"] == 45255 + 24000
    assert by_group["character_total_sp"] == 410510


async def test_skills_limit_reports_truncation(server: MCPServer, router: respx.MockRouter) -> None:
    esi_get(router, f"/characters/{CID}/skills", SKILLS)
    result = await call(server, "get_skills", limit=2)
    assert len(result["skills"]) == 2
    assert result["total_count"] == 5
    assert result["truncated"] is True


async def test_skill_queue_with_end_times(server: MCPServer, router: respx.MockRouter) -> None:
    esi_get(
        router,
        f"/characters/{CID}/skillqueue",
        [
            {
                "skill_id": 3332,
                "finished_level": 4,
                "queue_position": 1,
                "start_date": "2026-12-17T00:00:00Z",
                "finish_date": "2099-12-20T12:00:00Z",
                "level_start_sp": 40000,
                "level_end_sp": 226275,
            },
            {
                "skill_id": 3304,
                "finished_level": 4,
                "queue_position": 0,
                "start_date": "2026-12-16T00:00:00Z",
                "finish_date": "2099-12-17T00:00:00Z",
                "level_start_sp": 24000,
                "level_end_sp": 135765,
            },
        ],
    )
    result = await call(server, "get_skill_queue")
    queue = result["queue"]
    assert [q["skill"] for q in queue] == ["Medium Hybrid Turret", "Gallente Cruiser"]
    assert queue[0]["finished_level"] == 4
    assert queue[0]["finish_date"] == "2099-12-17T00:00:00Z"
    assert queue[0]["remaining"]
    assert result["queue_end"] == "2099-12-20T12:00:00Z"
    assert result["paused"] is False


async def test_skill_queue_paused(server: MCPServer, router: respx.MockRouter) -> None:
    esi_get(
        router,
        f"/characters/{CID}/skillqueue",
        [{"skill_id": 3332, "finished_level": 4, "queue_position": 0}],
    )
    result = await call(server, "get_skill_queue")
    assert result["paused"] is True
    assert result["queue_end"] is None


async def test_default_character_is_first_allowed(server: MCPServer, router: respx.MockRouter) -> None:
    esi_get(router, f"/characters/{CID}/skills", SKILLS)
    assert (await call(server, "get_skills"))["character"] == TEST_CHAR_NAME
    assert (await call(server, "get_skills", character=str(CID)))["character"] == TEST_CHAR_NAME


async def test_character_by_name_case_insensitive(server: MCPServer, router: respx.MockRouter) -> None:
    esi_get(router, f"/characters/{CID}/skills", SKILLS)
    assert (await call(server, "get_skills", character="  testpilot EINS "))["character"] == TEST_CHAR_NAME


@pytest.mark.parametrize(
    ("character", "message"),
    [
        ("Niemand", "Unbekannter Charakter"),
        ("2100000099", "nicht freigegeben"),
        ("2100000002", "/auth/login"),
    ],
)
async def test_unknown_character_rejected(server: MCPServer, character: str, message: str) -> None:
    with pytest.raises(ToolError, match=message):
        await server.call_tool("get_skills", {"character": character})


async def test_invalid_login_rejected(server: MCPServer, svc: Services) -> None:
    svc.tokens.mark_invalid(CID, "Refresh-Token ungültig")
    with pytest.raises(ToolError, match="/auth/login"):
        await server.call_tool("get_skills", {})


async def test_esi_forbidden_becomes_tool_error(server: MCPServer, router: respx.MockRouter) -> None:
    router.get(f"{ESI}/characters/{CID}/skills").mock(return_value=httpx.Response(403, json={"error": "x"}))
    with pytest.raises(ToolError, match="Kein Zugriff"):
        await server.call_tool("get_skills", {})


async def test_empty_allowlist_reports_setup_hint(settings: Settings) -> None:
    services = make_services(settings.model_copy(update={"allowed_character_ids": []}))
    try:
        with pytest.raises(ToolError, match="ALLOWED_CHARACTER_IDS"):
            await make_server(services).call_tool("get_skills", {})
    finally:
        await services.http.aclose()
        services.db.close()


async def test_sso_outage_without_cache_is_readable(
    server: MCPServer, svc: Services, router: respx.MockRouter
) -> None:
    # Access-Token abgelaufen → Erneuerung nötig, SSO antwortet aber nicht
    svc.tokens.save(TokenSet(ACCESS_TOKEN, "refresh-test", time.time() - 10, CID, TEST_CHAR_NAME, SCOPES))
    router.post("https://login.eveonline.com/v2/oauth/token").mock(return_value=httpx.Response(503))
    with pytest.raises(ToolError, match="EVE-SSO"):
        await server.call_tool("get_skills", {})


@pytest.fixture
async def empty_sde_server(settings: Settings) -> AsyncIterator[MCPServer]:
    services = make_services(settings, load_sde=False)
    yield make_server(services)
    await services.http.aclose()


async def test_tool_reports_sde_not_ready(empty_sde_server: MCPServer, router: respx.MockRouter) -> None:
    esi_get(router, f"/characters/{CID}/skills", SKILLS)
    with pytest.raises(ToolError, match="Statische Daten werden noch geladen"):
        await empty_sde_server.call_tool("get_skills", {})


WRITE_TOOLS = {
    "set_waypoint", "save_fitting", "delete_fitting",
    "open_market_window", "open_info_window", "open_contract_window",
}  # fmt: skip


async def test_all_tools_read_only(server: MCPServer) -> None:
    tools = await server.list_tools()
    assert tools
    for tool in tools:
        assert tool.annotations is not None, tool.name
        assert tool.description, tool.name
        # Ausnahmen (DESIGN §10, §11): Wegpunkt, Fittings, Client-Fenster
        assert tool.annotations.read_only_hint is (tool.name not in WRITE_TOOLS), tool.name
        if tool.name not in WRITE_TOOLS:
            continue
        assert tool.description.startswith(("SCHREIBT ins Spiel", "ÖFFNET ein Fenster im Client")), tool.name
        assert "Nur auf ausdrücklichen Wunsch des Nutzers aufrufen" in " ".join(tool.description.split())
        assert tool.annotations.destructive_hint is (tool.name == "delete_fitting"), tool.name
    assert WRITE_TOOLS <= {tool.name for tool in tools}
