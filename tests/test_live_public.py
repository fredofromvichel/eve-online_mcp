"""Echte Aufrufe an öffentliche ESI-Endpunkte (ohne Login). Nur manuell: `uv run pytest -m live`."""

from __future__ import annotations

import pytest
from mcp.server.mcpserver import MCPServer

from tests.toolkit import call

pytestmark = pytest.mark.live


async def test_live_tritanium_price_in_jita(server: MCPServer) -> None:
    result = await call(server, "get_market_prices", items=["Tritanium"], hub="jita")
    price = result["prices"][0]
    assert price["best_sell"] is not None and price["best_sell"] > 0
    assert price["order_count"] > 0


async def test_live_route_jita_amarr(server: MCPServer) -> None:
    result = await call(server, "get_route", origin="Jita", destination="Amarr")
    assert result["jumps"] > 5


async def test_live_system_info_jita(server: MCPServer) -> None:
    result = await call(server, "get_system_info", name="Jita")
    assert result["region"] == "The Forge"
    assert "Jita IV - Moon 4 - Caldari Navy Assembly Plant" in result["stations"]
