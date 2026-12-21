"""Schreibende Tools: Fittings speichern/löschen, Client-Fenster öffnen, Rate-Limit, Audit-Log."""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

import httpx
import pytest
import respx
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from eve_mcp.eft import parse_eft
from eve_mcp.fitting import build_fitting
from eve_mcp.sde import Sde
from eve_mcp.services import Services
from eve_mcp.sso import SCOPES, TokenSet
from tests.conftest import TEST_CHAR_NAME
from tests.toolkit import ACCESS_TOKEN, CID, ESI, call

FIT_SCOPE = "esi-fittings.write_fittings.v1"
WINDOW_SCOPE = "esi-ui.open_window.v1"
VEXOR = (Path(__file__).parent / "fixtures" / "vexor_drones.eft").read_text()
FITTINGS = f"{ESI}/characters/{CID}/fittings"


def grant(svc: Services, scopes: tuple[str, ...]) -> None:
    svc.tokens.save(TokenSet(ACCESS_TOKEN, "refresh-test", time.time() + 3600, CID, TEST_CHAR_NAME, scopes))


def test_new_scopes_requested() -> None:
    assert FIT_SCOPE in SCOPES
    assert WINDOW_SCOPE in SCOPES


# ---------------------------------------------------------------- save_fitting


async def test_save_fitting_posts_exact_body(
    server: MCPServer, svc: Services, router: respx.MockRouter, caplog: pytest.LogCaptureFixture
) -> None:
    route = router.post(FITTINGS).mock(return_value=httpx.Response(201, json={"fitting_id": 501}))
    with caplog.at_level(logging.INFO):
        result = await call(server, "save_fitting", eft=VEXOR, description="Test")
    expected = build_fitting(parse_eft(VEXOR), Sde(svc.db), description="Test").esi_body()
    assert json.loads(route.calls.last.request.content) == expected
    assert route.calls.last.request.headers["Authorization"] == f"Bearer {ACCESS_TOKEN}"
    assert result["fitting_id"] == 501
    assert result["name"] == "Testfit Drohnen"
    assert result["ship"] == "Vexor"
    assert result["item_count"] == len(expected["items"])
    assert any("Personal Fittings" in h for h in result["hinweise"])
    assert svc.writes.own_fitting(CID, 501) == "Testfit Drohnen"
    audit = [r.getMessage() for r in caplog.records if "Schreibaktion" in r.getMessage()]
    assert audit and "save_fitting" in audit[0] and str(CID) in audit[0] and "Testfit Drohnen" in audit[0]
    assert ACCESS_TOKEN not in caplog.text


async def test_save_fitting_name_override(server: MCPServer, router: respx.MockRouter) -> None:
    route = router.post(FITTINGS).mock(return_value=httpx.Response(201, json={"fitting_id": 502}))
    await call(server, "save_fitting", eft=VEXOR, name="Mein Vexor")
    assert json.loads(route.calls.last.request.content)["name"] == "Mein Vexor"


@pytest.mark.parametrize(
    ("eft", "code"),
    [
        ("[Vexor, X]\nGibts Nicht I", "unresolved_items"),
        ("[Vexor, X]\n" + "Damage Control I\n" * 6, "too_many_modules"),
    ],
)
async def test_save_fitting_errors_do_not_post(
    server: MCPServer, router: respx.MockRouter, eft: str, code: str
) -> None:
    route = router.post(FITTINGS).mock(return_value=httpx.Response(201, json={"fitting_id": 1}))
    with pytest.raises(ToolError, match=code):
        await server.call_tool("save_fitting", {"eft": eft})
    assert route.call_count == 0


async def test_save_fitting_missing_scope(server: MCPServer, svc: Services, router: respx.MockRouter) -> None:
    grant(svc, tuple(s for s in SCOPES if s != FIT_SCOPE))
    route = router.post(FITTINGS).mock(return_value=httpx.Response(201, json={"fitting_id": 1}))
    with pytest.raises(ToolError, match=rf"missing_scope.*{FIT_SCOPE}"):
        await server.call_tool("save_fitting", {"eft": VEXOR})
    assert route.call_count == 0


async def test_save_fitting_limit_reached(server: MCPServer, router: respx.MockRouter) -> None:
    router.post(FITTINGS).mock(return_value=httpx.Response(400, json={"error": "Fitting limit reached"}))
    with pytest.raises(ToolError, match="fitting_limit_reached"):
        await server.call_tool("save_fitting", {"eft": VEXOR})


# ---------------------------------------------------------------- delete_fitting


async def test_delete_own_fitting(server: MCPServer, svc: Services, router: respx.MockRouter) -> None:
    svc.writes.remember_fitting(CID, 501, "Testfit Drohnen")
    route = router.delete(f"{FITTINGS}/501").mock(return_value=httpx.Response(204))
    result = await call(server, "delete_fitting", fitting_id=501)
    assert route.call_count == 1
    assert result["deleted"] is True
    assert result["name"] == "Testfit Drohnen"
    assert svc.writes.own_fitting(CID, 501) is None


async def test_delete_foreign_fitting_refused(server: MCPServer, router: respx.MockRouter) -> None:
    route = router.delete(f"{FITTINGS}/777").mock(return_value=httpx.Response(204))
    with pytest.raises(ToolError, match="not_own_fitting"):
        await server.call_tool("delete_fitting", {"fitting_id": 777})
    assert route.call_count == 0


async def test_delete_already_gone(server: MCPServer, svc: Services, router: respx.MockRouter) -> None:
    svc.writes.remember_fitting(CID, 503, "Weg")
    router.delete(f"{FITTINGS}/503").mock(return_value=httpx.Response(404, json={"error": "not found"}))
    with pytest.raises(ToolError, match="nicht gefunden"):
        await server.call_tool("delete_fitting", {"fitting_id": 503})
    assert svc.writes.own_fitting(CID, 503) is None


# ---------------------------------------------------------------- Fenster


async def test_open_market_window(server: MCPServer, router: respx.MockRouter) -> None:
    route = router.post(f"{ESI}/ui/openwindow/marketdetails").mock(return_value=httpx.Response(204))
    result = await call(server, "open_market_window", item="Hobgoblin I")
    assert route.calls.last.request.url.params["type_id"] == "2454"
    assert result["item"] == "Hobgoblin I"
    assert any("eingeloggt" in h for h in result["hinweise"])


async def test_open_market_window_unknown_item(server: MCPServer, router: respx.MockRouter) -> None:
    route = router.post(f"{ESI}/ui/openwindow/marketdetails").mock(return_value=httpx.Response(204))
    with pytest.raises(ToolError, match="unresolved_items"):
        await server.call_tool("open_market_window", {"item": "Gibts Nicht I"})
    assert route.call_count == 0


@pytest.mark.parametrize(
    ("target", "target_id"),
    [("Jita", "30000142"), ("Vexor", "626"), ("98000001", "98000001"), ("Testkorporation", "98000001")],
)
async def test_open_info_window(
    server: MCPServer, router: respx.MockRouter, target: str, target_id: str
) -> None:
    router.post(f"{ESI}/universe/ids").mock(
        return_value=httpx.Response(200, json={"corporations": [{"id": 98000001, "name": "Testkorporation"}]})
    )
    route = router.post(f"{ESI}/ui/openwindow/information").mock(return_value=httpx.Response(204))
    await call(server, "open_info_window", target=target)
    assert route.calls.last.request.url.params["target_id"] == target_id


async def test_open_contract_window(server: MCPServer, router: respx.MockRouter) -> None:
    route = router.post(f"{ESI}/ui/openwindow/contract").mock(return_value=httpx.Response(204))
    await call(server, "open_contract_window", contract_id=123456)
    assert route.calls.last.request.url.params["contract_id"] == "123456"


async def test_open_window_missing_scope(server: MCPServer, svc: Services, router: respx.MockRouter) -> None:
    grant(svc, tuple(s for s in SCOPES if s != WINDOW_SCOPE))
    route = router.post(f"{ESI}/ui/openwindow/marketdetails").mock(return_value=httpx.Response(204))
    with pytest.raises(ToolError, match=rf"missing_scope.*{WINDOW_SCOPE}"):
        await server.call_tool("open_market_window", {"item": "Hobgoblin I"})
    assert route.call_count == 0


# ---------------------------------------------------------------- Rate-Limit


async def test_write_rate_limit_counts_all_write_tools(server: MCPServer, router: respx.MockRouter) -> None:
    window = router.post(f"{ESI}/ui/openwindow/marketdetails").mock(return_value=httpx.Response(204))
    waypoint = router.post(f"{ESI}/ui/autopilot/waypoint").mock(return_value=httpx.Response(204))
    for _ in range(5):
        await call(server, "open_market_window", item="Hobgoblin I")
        await call(server, "set_waypoint", destination="Jita")
    with pytest.raises(ToolError, match="rate_limited"):
        await server.call_tool("open_market_window", {"item": "Hobgoblin I"})
    assert window.call_count == 5
    assert waypoint.call_count == 5


def test_capabilities_list_write_tools() -> None:
    from eve_mcp.capabilities import TOOL_SCOPES

    assert TOOL_SCOPES["save_fitting"][0] == (FIT_SCOPE,)
    assert TOOL_SCOPES["delete_fitting"][0] == (FIT_SCOPE,)
    for tool in ("open_market_window", "open_info_window", "open_contract_window"):
        assert TOOL_SCOPES[tool][0] == (WINDOW_SCOPE,)
