"""Hilfen für Tool-Tests: Services mit Testdaten, Tool-Aufruf, ESI-Antworten."""

from __future__ import annotations

import json
import time
from email.utils import formatdate
from typing import Any

import httpx
import respx
from mcp.server.mcpserver import MCPServer

from eve_mcp.config import Settings
from eve_mcp.services import Services, build_services
from eve_mcp.sso import SCOPES, TokenSet
from eve_mcp.tools import register_tools
from tests.conftest import TEST_CHAR_ID, TEST_CHAR_NAME
from tests.sde_helpers import load_fixture_sde

ESI = "https://esi.evetech.net"
ACCESS_TOKEN = "access-test"
CID = TEST_CHAR_ID

# Erfundene Corp/Allianz für Namensauflösung
CORP_ID, CORP_NAME = 98000001, "Testkorporation"
ALLIANCE_ID, ALLIANCE_NAME = 99000001, "Testallianz"
JITA_STATION_ID = 60003760
JITA_STATION_NAME = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
NAMES = {
    CORP_ID: (CORP_NAME, "corporation"),
    ALLIANCE_ID: (ALLIANCE_NAME, "alliance"),
    JITA_STATION_ID: (JITA_STATION_NAME, "station"),
    TEST_CHAR_ID: (TEST_CHAR_NAME, "character"),
}


def make_services(settings: Settings, *, load_sde: bool = True) -> Services:
    services = build_services(settings)
    if load_sde:
        load_fixture_sde(services.db)
    services.tokens.save(
        TokenSet(ACCESS_TOKEN, "refresh-test", time.time() + 3600, TEST_CHAR_ID, TEST_CHAR_NAME, SCOPES)
    )
    return services


def make_server(services: Services) -> MCPServer:
    server = MCPServer(name="eve-mcp-test")
    register_tools(server, services)
    return server


async def call(server: MCPServer, tool: str, /, **args: Any) -> dict[str, Any]:
    result = await server.call_tool(tool, args)
    assert not getattr(result, "is_error", False), result
    data = getattr(result, "structured_content", None)
    assert isinstance(data, dict), result
    return data


def esi_response(
    data: Any, *, status: int = 200, expires_in: int = 300, pages: int | None = None
) -> httpx.Response:
    headers = {"Expires": formatdate(time.time() + expires_in, usegmt=True)}
    if pages is not None:
        headers["X-Pages"] = str(pages)
    return httpx.Response(status, json=data, headers=headers)


def esi_get(router: respx.MockRouter, path: str, data: Any, **kwargs: Any) -> respx.Route:
    return router.get(f"{ESI}{path}").mock(return_value=esi_response(data, **kwargs))


def mock_universe_names(
    router: respx.MockRouter, extra: dict[int, tuple[str, str]] | None = None
) -> respx.Route:
    """POST /universe/names: kennt NAMES (+ extra); unbekannte IDs → 404 wie ESI."""
    known = {**NAMES, **(extra or {})}

    def handler(request: httpx.Request) -> httpx.Response:
        ids = json.loads(request.content)
        if any(i not in known for i in ids):
            return httpx.Response(404, json={"error": "Ensure all IDs are valid before resolving."})
        return httpx.Response(
            200, json=[{"id": i, "name": known[i][0], "category": known[i][1]} for i in ids]
        )

    return router.post(f"{ESI}/universe/names").mock(side_effect=handler)
