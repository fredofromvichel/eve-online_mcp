from __future__ import annotations

import json

import httpx
import pytest
import respx
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from eve_mcp.hubs import HUBS
from eve_mcp.security import display_security
from eve_mcp.services import Services
from tests.toolkit import (
    CORP_ID,
    CORP_NAME,
    ESI,
    JITA_STATION_ID,
    JITA_STATION_NAME,
    call,
    esi_get,
    mock_universe_names,
)

OTHER_STATION = 60003761
JITA, PERIMETER, TAMA, AMARR = 30000142, 30000144, 30002813, 30002187


def order(price: float, volume: int, *, buy: bool, station: int = JITA_STATION_ID, type_id: int = 34) -> dict:
    return {
        "order_id": int(price * 1000) + volume,
        "type_id": type_id,
        "location_id": station,
        "system_id": JITA,
        "is_buy_order": buy,
        "price": price,
        "volume_remain": volume,
        "volume_total": volume,
        "min_volume": 1,
        "range": "station",
        "duration": 90,
        "issued": "2026-12-15T10:00:00Z",
    }


TRITANIUM_ORDERS = [
    order(4.0, 1000, buy=False),
    order(3.9, 500, buy=False, station=OTHER_STATION),
    order(4.2, 2000, buy=False),
    order(3.5, 5000, buy=True),
    order(3.8, 700, buy=True, station=OTHER_STATION),
]


def mock_market(router: respx.MockRouter) -> respx.Route:
    route = esi_get(router, "/markets/10000002/orders", TRITANIUM_ORDERS, pages=1)
    esi_get(router, "/markets/prices", [{"type_id": 34, "average_price": 4.1, "adjusted_price": 4.05}])
    return route


async def test_market_prices_hub_filters_station(server: MCPServer, router: respx.MockRouter) -> None:
    route = mock_market(router)
    result = await call(server, "get_market_prices", items=["tritanium"], hub="jita")
    assert result["market"] == "jita"
    assert result["station"] == HUBS["jita"].station_name
    price = result["prices"][0]
    assert price["type"] == "Tritanium"
    assert price["best_sell"] == 4.0
    assert price["best_buy"] == 3.5
    assert price["sell_volume"] == 3000
    assert price["buy_volume"] == 5000
    assert price["order_count"] == 3
    assert price["spread_pct"] == 12.5
    assert price["average_price"] == 4.1
    assert price["adjusted_price"] == 4.05
    params = route.calls.last.request.url.params
    assert params["type_id"] == "34"
    assert params["order_type"] == "all"


async def test_market_prices_default_hub(server: MCPServer, router: respx.MockRouter) -> None:
    mock_market(router)
    result = await call(server, "get_market_prices", items=["34"])
    assert result["market"] == "jita"
    assert result["prices"][0]["type"] == "Tritanium"


async def test_market_prices_region_without_station_filter(
    server: MCPServer, router: respx.MockRouter
) -> None:
    mock_market(router)
    result = await call(server, "get_market_prices", items=["Tritanium"], region="the forge")
    assert result["market"] == "The Forge"
    assert result["station"] is None
    price = result["prices"][0]
    assert price["best_sell"] == 3.9
    assert price["best_buy"] == 3.8
    assert price["order_count"] == 5


async def test_market_prices_no_orders(server: MCPServer, router: respx.MockRouter) -> None:
    esi_get(router, "/markets/10000002/orders", [], pages=1)
    esi_get(router, "/markets/prices", [])
    price = (await call(server, "get_market_prices", items=["Tritanium"]))["prices"][0]
    assert price["best_sell"] is None
    assert price["best_buy"] is None
    assert price["spread_pct"] is None
    assert price["order_count"] == 0


async def test_market_prices_rejects_more_than_20(server: MCPServer) -> None:
    with pytest.raises(ToolError, match="20"):
        await server.call_tool("get_market_prices", {"items": ["Tritanium"] * 21})


async def test_market_prices_unknown_hub_and_region(server: MCPServer) -> None:
    with pytest.raises(ToolError, match="jita"):
        await server.call_tool("get_market_prices", {"items": ["Tritanium"], "hub": "perimeter"})
    with pytest.raises(ToolError, match="Region"):
        await server.call_tool("get_market_prices", {"items": ["Tritanium"], "region": "Nirgendwo"})


async def test_market_prices_unknown_item_reported(server: MCPServer, router: respx.MockRouter) -> None:
    mock_market(router)
    result = await call(server, "get_market_prices", items=["Tritanium", "Gibtsnicht"])
    assert [p["type"] for p in result["prices"]] == ["Tritanium"]
    assert result["unresolved"] == ["Gibtsnicht"]


async def test_route_maps_mode_and_enriches(
    server: MCPServer, svc: Services, router: respx.MockRouter
) -> None:
    route = router.post(f"{ESI}/route/{JITA}/{AMARR}").mock(
        return_value=httpx.Response(200, json={"route": [JITA, PERIMETER, TAMA, AMARR]})
    )
    esi_get(
        router,
        "/universe/system_kills",
        [{"system_id": TAMA, "ship_kills": 3, "pod_kills": 1, "npc_kills": 10}],
    )
    esi_get(router, "/universe/system_jumps", [{"system_id": JITA, "ship_jumps": 500}])
    result = await call(server, "get_route", origin="jita", destination="Amarr", mode="secure")
    assert json.loads(route.calls.last.request.content) == {"preference": "Safer"}
    systems = result["systems"]
    assert [s["name"] for s in systems] == ["Jita", "Perimeter", "Tama", "Amarr"]
    tama = systems[2]
    assert tama == {
        "name": "Tama",
        "security": 0.3,
        "security_class": "lowsec",
        "region": "The Citadel",
        "ship_kills": 3,
        "pod_kills": 1,
        "npc_kills": 10,
        "jumps": 0,
    }
    assert systems[0]["jumps"] == 500
    assert result["jumps"] == 3
    assert result["lowsec_systems"] == 1
    assert result["nullsec_systems"] == 0
    assert result["ship_kills_total"] == 3
    assert result["pod_kills_total"] == 1
    assert result["min_security"] == display_security(svc.sde.get_system(TAMA).security)  # type: ignore[union-attr]
    assert result["mode"] == "secure"


async def test_route_unknown_system(server: MCPServer) -> None:
    with pytest.raises(ToolError, match="Unbekanntes System"):
        await server.call_tool("get_route", {"origin": "Jita", "destination": "Nirgendwo"})


async def test_route_not_found(server: MCPServer, router: respx.MockRouter) -> None:
    router.post(f"{ESI}/route/{JITA}/{AMARR}").mock(
        return_value=httpx.Response(404, json={"error": "No route found"})
    )
    with pytest.raises(ToolError, match="Keine Route"):
        await server.call_tool("get_route", {"origin": "Jita", "destination": "Amarr"})


async def test_system_info_jita(server: MCPServer, router: respx.MockRouter) -> None:
    esi_get(
        router,
        "/universe/system_kills",
        [{"system_id": JITA, "ship_kills": 2, "pod_kills": 0, "npc_kills": 1}],
    )
    esi_get(router, "/universe/system_jumps", [{"system_id": JITA, "ship_jumps": 1234}])
    mock_universe_names(router)
    result = await call(server, "get_system_info", name="JITA")
    assert result["system"] == "Jita"
    assert result["system_id"] == JITA
    assert result["region"] == "The Forge"
    assert result["constellation"] == "Kimotoro"
    assert result["security"] == 0.9
    assert result["security_raw"] == pytest.approx(0.9459, abs=1e-4)
    assert result["security_class"] == "highsec"
    assert JITA_STATION_NAME in result["stations"]
    assert result["station_count"] == 18
    assert result["ship_kills"] == 2
    assert result["jumps"] == 1234


async def test_resolve_names_both_directions(server: MCPServer, router: respx.MockRouter) -> None:
    ids_route = router.post(f"{ESI}/universe/ids").mock(
        return_value=httpx.Response(
            200,
            json={
                "systems": [{"id": JITA, "name": "Jita"}],
                "inventory_types": [{"id": 34, "name": "Tritanium"}],
            },
        )
    )
    mock_universe_names(router)
    result = await call(
        server, "resolve_names", names=["Jita", "Tritanium", "Niemand Bekannt"], ids=[CORP_ID, 1]
    )
    assert json.loads(ids_route.calls.last.request.content) == ["Jita", "Tritanium", "Niemand Bekannt"]
    assert result["by_name"] == {
        "systems": [{"id": JITA, "name": "Jita"}],
        "inventory_types": [{"id": 34, "name": "Tritanium"}],
    }
    assert result["unresolved_names"] == ["Niemand Bekannt"]
    assert result["by_id"] == {"corporation": [{"id": CORP_ID, "name": CORP_NAME}]}
    assert result["unresolved_ids"] == [1]


async def test_resolve_names_limits(server: MCPServer) -> None:
    with pytest.raises(ToolError, match="100"):
        await server.call_tool("resolve_names", {"ids": list(range(1, 102))})
    with pytest.raises(ToolError, match="names"):
        await server.call_tool("resolve_names", {})
