"""Rechte (Scopes): get_capabilities, Vorabprüfung in Tools, esi_get und set_waypoint."""

from __future__ import annotations

import time

import httpx
import pytest
import respx
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from eve_mcp.capabilities import TOOL_SCOPES, find_route, routes
from eve_mcp.services import Services
from eve_mcp.sso import SCOPES, TokenSet
from tests.conftest import TEST_CHAR_NAME
from tests.toolkit import ACCESS_TOKEN, CID, CORP_ID, ESI, call, esi_get, mock_universe_names

WALLET = "esi-wallet.read_character_wallet.v1"
WAYPOINT = "esi-ui.write_waypoint.v1"


def grant(svc: Services, scopes: tuple[str, ...]) -> None:
    svc.tokens.save(TokenSet(ACCESS_TOKEN, "refresh-test", time.time() + 3600, CID, TEST_CHAR_NAME, scopes))


# ---------------------------------------------------------------- Routen-Tabelle


def test_route_table_covers_requested_scopes() -> None:
    scoped = {r.scope for r in routes() if r.scope}
    # publicData hat keine eigene GET-Route, die Schreib-Scopes nur POST/DELETE-Routen
    exempt = {"publicData", WAYPOINT, "esi-fittings.write_fittings.v1", "esi-ui.open_window.v1"}
    assert [s for s in SCOPES if s not in scoped and s not in exempt] == []


def test_find_route_matches_templates() -> None:
    route = find_route("/characters/2100000001/wallet/journal/")
    assert route is not None
    assert route.path == "/characters/{character_id}/wallet/journal"
    assert route.scope == WALLET
    assert find_route("/status") is not None
    assert find_route("/characters/abc/wallet") is None
    assert find_route("/gibt/es/nicht") is None


def test_tool_scopes_reference_known_scopes() -> None:
    for tool, (required, optional) in TOOL_SCOPES.items():
        for scope in (*required, *optional):
            assert scope in SCOPES, (tool, scope)


# ---------------------------------------------------------------- get_capabilities


async def test_capabilities_report_granted_missing_and_tools(
    server: MCPServer, svc: Services, router: respx.MockRouter
) -> None:
    grant(svc, tuple(s for s in SCOPES if s != WALLET))
    esi_get(router, f"/characters/{CID}/roles", {"roles": ["Accountant"]})
    result = await call(server, "get_capabilities")
    char = result["characters"][0]
    assert char["name"] == TEST_CHAR_NAME
    assert char["status"] == "ok"
    assert WALLET in char["missing_scopes"]
    assert WAYPOINT in char["granted_scopes"]
    assert char["corporation_roles"] == ["Accountant"]
    tools = {t["tool"]: t for t in char["tools"]}
    assert tools["get_wallet"]["available"] is False
    assert WALLET in tools["get_wallet"]["missing_scopes"]
    assert tools["get_skills"]["available"] is True
    assert tools["set_waypoint"]["available"] is True
    assert tools["get_market_prices"]["available"] is True
    assert char["esi_get_routes"] > 50
    assert any("/auth/login" in hint for hint in result["hinweise"])


async def test_tool_checks_scope_before_calling_esi(
    server: MCPServer, svc: Services, router: respx.MockRouter
) -> None:
    grant(svc, tuple(s for s in SCOPES if s != WALLET))
    route = esi_get(router, f"/characters/{CID}/wallet", 1.0)
    with pytest.raises(ToolError, match=WALLET):
        await server.call_tool("get_wallet", {})
    assert route.call_count == 0


# ---------------------------------------------------------------- esi_get


async def test_esi_get_reads_scoped_route_with_names(server: MCPServer, router: respx.MockRouter) -> None:
    mock_universe_names(router)
    esi_get(
        router,
        f"/characters/{CID}/blueprints",
        [{"item_id": 1, "type_id": 627, "location_id": 30000142, "quantity": -1, "runs": 5}],
    )
    result = await call(server, "esi_get", path=f"/characters/{CID}/blueprints")
    assert result["route"] == "/characters/{character_id}/blueprints"
    assert result["scope"] == "esi-characters.read_blueprints.v1"
    assert result["data"][0]["runs"] == 5
    assert result["names"]["627"] == "Thorax"
    assert result["names"]["30000142"] == "Jita"


async def test_esi_get_public_route_and_limit(server: MCPServer, router: respx.MockRouter) -> None:
    esi_get(router, "/alliances", list(range(120)))
    result = await call(server, "esi_get", path="/alliances", limit=10)
    assert result["data"] == list(range(10))
    assert result["total_count"] == 120
    assert result["truncated"] is True


async def test_esi_get_fills_own_character_placeholder(server: MCPServer, router: respx.MockRouter) -> None:
    esi_get(router, f"/characters/{CID}/fatigue", {"jump_fatigue_expire_date": "2026-12-17T10:00:00Z"})
    result = await call(server, "esi_get", path="/characters/{character_id}/fatigue")
    assert result["data"]["jump_fatigue_expire_date"].startswith("2026-12-17")


@pytest.mark.parametrize(
    ("path", "message"),
    [
        ("/gibt/es/nicht", "Unbekannter"),
        ("/characters/2100000002/wallet", "anderen Charakter"),
        ("/ui/autopilot/waypoint", "Unbekannter"),
    ],
)
async def test_esi_get_rejects_bad_paths(server: MCPServer, path: str, message: str) -> None:
    with pytest.raises(ToolError, match=message):
        await server.call_tool("esi_get", {"path": path})


async def test_esi_get_missing_scope(server: MCPServer, svc: Services) -> None:
    grant(svc, ("publicData",))
    with pytest.raises(ToolError, match=r"esi-characters\.read_fatigue\.v1.*/auth/login"):
        await server.call_tool("esi_get", {"path": f"/characters/{CID}/fatigue"})


async def test_esi_get_refuses_token_parameter(server: MCPServer) -> None:
    with pytest.raises(ToolError, match="token"):
        await server.call_tool("esi_get", {"path": "/status", "params": {"token": "x"}})


async def test_esi_get_corporation_route_forbidden_explains_roles(
    server: MCPServer, router: respx.MockRouter
) -> None:
    router.get(f"{ESI}/corporations/{CORP_ID}/divisions").mock(
        return_value=httpx.Response(403, json={"error": "Character does not have required role(s)"})
    )
    with pytest.raises(ToolError, match="Rolle"):
        await server.call_tool("esi_get", {"path": f"/corporations/{CORP_ID}/divisions"})


# ---------------------------------------------------------------- set_waypoint


async def test_set_waypoint_posts_resolved_system(server: MCPServer, router: respx.MockRouter) -> None:
    route = router.post(f"{ESI}/ui/autopilot/waypoint").mock(return_value=httpx.Response(204))
    result = await call(server, "set_waypoint", destination="Jita", clear_other_waypoints=True)
    request = route.calls.last.request
    assert request.url.params["destination_id"] == "30000142"
    assert request.url.params["clear_other_waypoints"] == "true"
    assert request.url.params["add_to_beginning"] == "false"
    assert request.headers["Authorization"] == f"Bearer {ACCESS_TOKEN}"
    assert result["destination"] == "Jita"
    assert result["set"] is True


async def test_set_waypoint_needs_scope(server: MCPServer, svc: Services, router: respx.MockRouter) -> None:
    grant(svc, tuple(s for s in SCOPES if s != WAYPOINT))
    route = router.post(f"{ESI}/ui/autopilot/waypoint").mock(return_value=httpx.Response(204))
    with pytest.raises(ToolError, match=WAYPOINT):
        await server.call_tool("set_waypoint", {"destination": "Jita"})
    assert route.call_count == 0


async def test_set_waypoint_unknown_destination(server: MCPServer) -> None:
    with pytest.raises(ToolError, match="Unbekanntes Ziel"):
        await server.call_tool("set_waypoint", {"destination": "Nirgendwo"})


def test_route_table_is_tracked_and_packaged() -> None:
    """esi_routes.json muss in Git und im Wheel landen (nicht von .gitignore erfasst)."""
    import subprocess
    from pathlib import Path

    route_file = Path(__file__).parents[1] / "src" / "eve_mcp" / "data" / "esi_routes.json"
    result = subprocess.run(
        ["git", "check-ignore", "-q", str(route_file)], cwd=route_file.parents[3], check=False
    )
    assert result.returncode == 1, "esi_routes.json wird von .gitignore ausgeschlossen"
