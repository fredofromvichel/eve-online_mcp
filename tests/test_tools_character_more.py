from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import respx
from mcp.server.mcpserver import MCPServer

from eve_mcp.eft import parse_eft
from eve_mcp.services import Services
from eve_mcp.tools import character_more
from tests.toolkit import (
    CID,
    CORP_ID,
    CORP_NAME,
    ESI,
    JITA_STATION_ID,
    JITA_STATION_NAME,
    call,
    esi_get,
    mock_universe_names,
)

STRUCTURE_ID = 1035466617946
SHIP_ITEM, CARGO_ITEM = 1_000_000_000_001, 1_000_000_000_002


def ago(days: float) -> str:
    return (datetime.now(UTC) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


ASSETS = [
    {  # Schiff im Stationshangar
        "item_id": SHIP_ITEM,
        "type_id": 627,
        "location_id": JITA_STATION_ID,
        "location_type": "station",
        "location_flag": "Hangar",
        "quantity": 1,
        "is_singleton": True,
    },
    {  # Drohnen im Schiff
        "item_id": 1_000_000_000_010,
        "type_id": 2454,
        "location_id": SHIP_ITEM,
        "location_type": "item",
        "location_flag": "DroneBay",
        "quantity": 5,
        "is_singleton": False,
    },
    {  # Munition im Schiff
        "item_id": CARGO_ITEM,
        "type_id": 230,
        "location_id": SHIP_ITEM,
        "location_type": "item",
        "location_flag": "Cargo",
        "quantity": 1000,
        "is_singleton": False,
    },
    {  # Mineralien in einer Struktur ohne Zugriff
        "item_id": 1_000_000_000_020,
        "type_id": 34,
        "location_id": STRUCTURE_ID,
        "location_type": "item",
        "location_flag": "Hangar",
        "quantity": 500,
        "is_singleton": False,
    },
    {
        "item_id": 1_000_000_000_021,
        "type_id": 34,
        "location_id": STRUCTURE_ID,
        "location_type": "item",
        "location_flag": "Hangar",
        "quantity": 250,
        "is_singleton": False,
    },
]


def mock_assets(router: respx.MockRouter, *, pages: int = 1) -> respx.Route:
    esi_get(router, f"/characters/{CID}/assets", ASSETS, pages=pages)
    router.get(f"{ESI}/universe/structures/{STRUCTURE_ID}").mock(
        return_value=httpx.Response(403, json={"error": "Forbidden"})
    )
    mock_universe_names(router)

    def names(request: httpx.Request) -> httpx.Response:
        ids = json.loads(request.content)
        return httpx.Response(
            200, json=[{"item_id": i, "name": "Testschiff" if i == SHIP_ITEM else "None"} for i in ids]
        )

    return router.post(f"{ESI}/characters/{CID}/assets/names").mock(side_effect=names)


def group_by_location(result: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {g["location"]: g for g in result["locations"]}


async def test_assets_grouped_by_top_location_with_container(
    server: MCPServer, router: respx.MockRouter
) -> None:
    names_route = mock_assets(router)
    result = await call(server, "get_assets")
    groups = group_by_location(result)
    jita = groups[JITA_STATION_NAME]
    assert jita["system"] == "Jita"
    assert jita["security"] == 0.9
    assert {"type": "Thorax", "quantity": 1, "name": "Testschiff"} in jita["items"]
    assert {"type": "Hobgoblin I", "quantity": 5, "container": "Testschiff"} in jita["items"]
    assert {"type": "Antimatter Charge M", "quantity": 1000, "container": "Testschiff"} in jita["items"]
    assert jita["item_count"] == 3
    unknown = groups[f"Unbekannte Struktur ({STRUCTURE_ID})"]
    assert unknown["items"] == [{"type": "Tritanium", "quantity": 750}]
    # nur Container-/Schiffsnamen werden abgefragt
    assert json.loads(names_route.calls.last.request.content) == [SHIP_ITEM]


async def test_assets_filters_and_totals(server: MCPServer, router: respx.MockRouter) -> None:
    mock_assets(router)
    everything = await call(server, "get_assets")
    assert everything["total_locations"] == 2
    assert everything["total_items"] == 4
    assert everything["total_quantity"] == 1 + 5 + 1000 + 750
    hob = await call(server, "get_assets", name_contains="HOB")
    assert [g["location"] for g in hob["locations"]] == [JITA_STATION_NAME]
    assert hob["locations"][0]["items"] == [{"type": "Hobgoblin I", "quantity": 5, "container": "Testschiff"}]
    assert hob["total_items"] == 1
    by_location = await call(server, "get_assets", location="jita")
    assert [g["location"] for g in by_location["locations"]] == [JITA_STATION_NAME]
    limited = await call(server, "get_assets", limit=2)
    assert sum(len(g["items"]) for g in limited["locations"]) == 2
    assert limited["truncated"] is True


async def test_assets_partial_flag(
    server: MCPServer, router: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(character_more, "PAGED_BUDGET_SECONDS", -1.0)
    mock_assets(router, pages=3)
    result = await call(server, "get_assets")
    assert result["partial"] is True
    assert any("unvollständig" in hint for hint in result["hinweise"])


async def test_assets_slow_name_resolution_gives_partial_answer(
    server: MCPServer, svc: Services, router: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Viele Strukturen/Namen: lieber Teilantwort mit IDs als Zeitlimit-Fehler."""
    mock_assets(router)
    monkeypatch.setattr(character_more, "ASSET_ENRICH_SECONDS", 0.05)

    async def slow_locations(*args: Any, **kwargs: Any) -> dict[int, Any]:
        await asyncio.sleep(5)
        return {}

    monkeypatch.setattr(svc.names, "locations", slow_locations)
    result = await call(server, "get_assets")
    assert result["partial"] is True
    assert any("Zeitlimit" in hint for hint in result["hinweise"])
    assert result["total_items"] > 0
    assert all(group["location"].startswith("#") for group in result["locations"])


async def test_wallet_days_filter_and_sums(server: MCPServer, router: respx.MockRouter) -> None:
    esi_get(router, f"/characters/{CID}/wallet", 5_000_000.5)
    esi_get(
        router,
        f"/characters/{CID}/wallet/journal",
        [
            {
                "id": 3,
                "date": ago(1),
                "ref_type": "bounty_prizes",
                "amount": 1_000_000.0,
                "balance": 5_000_000.5,
            },
            {"id": 2, "date": ago(3), "ref_type": "market_transaction", "amount": -250_000.0, "balance": 4e6},
            {
                "id": 1,
                "date": ago(20),
                "ref_type": "player_donation",
                "amount": 9_999_999.0,
                "balance": 4.25e6,
            },
        ],
        pages=1,
    )
    esi_get(
        router,
        f"/characters/{CID}/wallet/transactions",
        [
            {
                "transaction_id": 11,
                "date": ago(2),
                "type_id": 34,
                "quantity": 1000,
                "unit_price": 4.5,
                "is_buy": True,
                "location_id": JITA_STATION_ID,
                "client_id": CORP_ID,
                "journal_ref_id": 2,
                "is_personal": True,
            },
            {
                "transaction_id": 12,
                "date": ago(2),
                "type_id": 230,
                "quantity": 100,
                "unit_price": 20.0,
                "is_buy": False,
                "location_id": JITA_STATION_ID,
                "client_id": CORP_ID,
                "journal_ref_id": 4,
                "is_personal": True,
            },
            {
                "transaction_id": 10,
                "date": ago(15),
                "type_id": 34,
                "quantity": 1,
                "unit_price": 1e9,
                "is_buy": True,
                "location_id": JITA_STATION_ID,
                "client_id": CORP_ID,
                "journal_ref_id": 1,
                "is_personal": True,
            },
        ],
    )
    mock_universe_names(router)
    result = await call(server, "get_wallet", days=7)
    assert result["balance_isk"] == 5_000_000.5
    assert [j["type"] for j in result["journal"]] == ["bounty_prizes", "market_transaction"]
    assert result["income"] == 1_000_000.0
    assert result["expenses"] == 250_000.0
    assert result["net"] == 750_000.0
    assert result["transactions_bought_isk"] == 4500.0
    assert result["transactions_sold_isk"] == 2000.0
    bought = next(t for t in result["transactions"] if t["is_buy"])
    assert bought == {
        "date": bought["date"],
        "type": "Tritanium",
        "quantity": 1000,
        "unit_price": 4.5,
        "total": 4500.0,
        "is_buy": True,
        "location": JITA_STATION_NAME,
    }


async def test_market_orders_sums(server: MCPServer, router: respx.MockRouter) -> None:
    esi_get(
        router,
        f"/characters/{CID}/orders",
        [
            {
                "order_id": 1,
                "type_id": 230,
                "region_id": 10000002,
                "location_id": JITA_STATION_ID,
                "range": "region",
                "price": 25.0,
                "volume_total": 1000,
                "volume_remain": 400,
                "issued": "2026-12-10T12:00:00Z",
                "duration": 90,
                "min_volume": 1,
                "is_corporation": False,
            },
            {
                "order_id": 2,
                "type_id": 34,
                "region_id": 10000002,
                "location_id": JITA_STATION_ID,
                "range": "station",
                "is_buy_order": True,
                "price": 4.0,
                "volume_total": 100000,
                "volume_remain": 100000,
                "escrow": 400000.0,
                "issued": "2026-12-15T12:00:00Z",
                "duration": 30,
                "min_volume": 1,
                "is_corporation": False,
            },
        ],
    )
    mock_universe_names(router)
    result = await call(server, "get_market_orders")
    assert result["count_sell"] == 1
    assert result["count_buy"] == 1
    assert result["sell_value"] == 10_000.0
    assert result["buy_escrow"] == 400_000.0
    sell = next(o for o in result["orders"] if not o["is_buy_order"])
    assert sell["type"] == "Antimatter Charge M"
    assert sell["location"] == JITA_STATION_NAME
    assert sell["region"] == "The Forge"
    assert sell["expires"] == "2027-03-10T12:00:00Z"


async def test_standings_grouped_sorted(server: MCPServer, router: respx.MockRouter) -> None:
    esi_get(
        router,
        f"/characters/{CID}/standings",
        [
            {"from_id": 500001, "from_type": "faction", "standing": 2.5},
            {"from_id": 500004, "from_type": "faction", "standing": 5.1},
            {"from_id": 1000035, "from_type": "npc_corp", "standing": -1.0},
            {"from_id": 3008416, "from_type": "agent", "standing": 4.0},
        ],
    )
    mock_universe_names(
        router,
        {
            500001: ("Caldari State", "faction"),
            500004: ("Gallente Federation", "faction"),
            1000035: ("Caldari Navy", "corporation"),
            3008416: ("Testagent", "character"),
        },
    )
    result = await call(server, "get_standings")
    assert result["factions"] == [
        {"name": "Gallente Federation", "standing": 5.1},
        {"name": "Caldari State", "standing": 2.5},
    ]
    assert result["npc_corps"] == [{"name": "Caldari Navy", "standing": -1.0}]
    assert result["agents"] == [{"name": "Testagent", "standing": 4.0}]


async def test_loyalty_points_named(server: MCPServer, router: respx.MockRouter) -> None:
    esi_get(
        router,
        f"/characters/{CID}/loyalty/points",
        [
            {"corporation_id": CORP_ID, "loyalty_points": 1500},
            {"corporation_id": 1000035, "loyalty_points": 90000},
        ],
    )
    mock_universe_names(router, {1000035: ("Caldari Navy", "corporation")})
    result = await call(server, "get_loyalty_points")
    assert result["corporations"] == [
        {"corporation": "Caldari Navy", "loyalty_points": 90000},
        {"corporation": CORP_NAME, "loyalty_points": 1500},
    ]
    assert result["total_loyalty_points"] == 91500


FITTING = {
    "fitting_id": 77,
    "name": "Blaster Thorax",
    "description": "",
    "ship_type_id": 627,
    "items": [
        {"type_id": 569, "flag": "HiSlot1", "quantity": 1},
        {"type_id": 569, "flag": "HiSlot0", "quantity": 1},
        {"type_id": 2046, "flag": "LoSlot0", "quantity": 1},
        {"type_id": 9944, "flag": "LoSlot1", "quantity": 1},
        {"type_id": 12052, "flag": "MedSlot0", "quantity": 1},
        {"type_id": 31047, "flag": "RigSlot0", "quantity": 1},
        {"type_id": 2454, "flag": "DroneBay", "quantity": 5},
        {"type_id": 230, "flag": "Cargo", "quantity": 1000},
    ],
}


async def test_fittings_eft_roundtrip(server: MCPServer, router: respx.MockRouter) -> None:
    other = {**FITTING, "fitting_id": 78, "name": "Anderes Fit", "items": []}
    esi_get(router, f"/characters/{CID}/fittings", [FITTING, other])
    result = await call(server, "get_fittings", name_contains="blaster")
    assert result["total_count"] == 1
    fit = result["fittings"][0]
    assert fit["name"] == "Blaster Thorax"
    assert fit["ship"] == "Thorax"
    eft = fit["eft"]
    lines = eft.splitlines()
    assert lines[0] == "[Thorax, Blaster Thorax]"
    # Low vor Mid vor High vor Rigs, dann Drohnen/Cargo
    assert lines.index("Damage Control I") < lines.index("50MN Microwarpdrive I")
    assert lines.index("50MN Microwarpdrive I") < lines.index("Heavy Ion Blaster I")
    assert lines.index("Heavy Ion Blaster I") < lines.index("Medium Auxiliary Nano Pump I")
    assert lines.index("Medium Auxiliary Nano Pump I") < lines.index("Hobgoblin I x5")
    parsed = parse_eft(eft)
    assert parsed.ship == "Thorax"
    assert parsed.name == "Blaster Thorax"
    assert sorted((i.name, i.quantity) for i in parsed.items) == sorted(
        [
            ("Heavy Ion Blaster I", 1),
            ("Heavy Ion Blaster I", 1),
            ("Damage Control I", 1),
            ("Magnetic Field Stabilizer I", 1),
            ("50MN Microwarpdrive I", 1),
            ("Medium Auxiliary Nano Pump I", 1),
            ("Hobgoblin I", 5),
            ("Antimatter Charge M", 1000),
        ]
    )
