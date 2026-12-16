from __future__ import annotations

import json

import httpx
import respx

from eve_mcp.names import LocationInfo
from eve_mcp.services import Services
from tests.toolkit import (
    ACCESS_TOKEN,
    ALLIANCE_ID,
    ALLIANCE_NAME,
    CID,
    CORP_ID,
    CORP_NAME,
    ESI,
    JITA_STATION_ID,
    JITA_STATION_NAME,
    esi_get,
    mock_universe_names,
)

STRUCTURE_ID = 1035466617946


async def test_entity_names_batch(svc: Services, router: respx.MockRouter) -> None:
    route = mock_universe_names(router)
    names = await svc.names.entity_names([CORP_ID, ALLIANCE_ID, CORP_ID])
    assert names == {CORP_ID: CORP_NAME, ALLIANCE_ID: ALLIANCE_NAME}
    assert route.call_count == 1
    assert sorted(json.loads(route.calls.last.request.content)) == [CORP_ID, ALLIANCE_ID]


async def test_entity_names_cached(svc: Services, router: respx.MockRouter) -> None:
    route = mock_universe_names(router)
    await svc.names.entity_names([CORP_ID])
    await svc.names.entity_names([CORP_ID])
    assert route.call_count == 1


async def test_entity_names_404_falls_back_individually(svc: Services, router: respx.MockRouter) -> None:
    mock_universe_names(router)
    names = await svc.names.entity_names([1, CORP_ID, ALLIANCE_ID])
    assert names == {1: "#1", CORP_ID: CORP_NAME, ALLIANCE_ID: ALLIANCE_NAME}


async def test_entity_names_empty_no_request(svc: Services, router: respx.MockRouter) -> None:
    route = mock_universe_names(router)
    assert await svc.names.entity_names([]) == {}
    assert route.call_count == 0


async def test_location_station_and_system(svc: Services, router: respx.MockRouter) -> None:
    mock_universe_names(router)
    locations = await svc.names.locations([JITA_STATION_ID, 30000142], character_id=CID)
    assert locations[JITA_STATION_ID] == LocationInfo(JITA_STATION_ID, JITA_STATION_NAME, "station", 30000142)
    assert locations[30000142] == LocationInfo(30000142, "Jita", "system", 30000142)


async def test_structure_resolved_with_token(svc: Services, router: respx.MockRouter) -> None:
    route = esi_get(
        router,
        f"/universe/structures/{STRUCTURE_ID}",
        {"name": "Jita - Testfestung", "solar_system_id": 30000142, "owner_id": CORP_ID, "type_id": 35832},
    )
    locations = await svc.names.locations([STRUCTURE_ID], character_id=CID)
    assert locations[STRUCTURE_ID] == LocationInfo(STRUCTURE_ID, "Jita - Testfestung", "structure", 30000142)
    assert route.calls.last.request.headers["Authorization"] == f"Bearer {ACCESS_TOKEN}"


async def test_structure_forbidden_named_unknown(svc: Services, router: respx.MockRouter) -> None:
    router.get(f"{ESI}/universe/structures/{STRUCTURE_ID}").mock(
        return_value=httpx.Response(403, json={"error": "Forbidden"})
    )
    locations = await svc.names.locations([STRUCTURE_ID], character_id=CID)
    assert locations[STRUCTURE_ID] == LocationInfo(
        STRUCTURE_ID, f"Unbekannte Struktur ({STRUCTURE_ID})", "structure", None
    )


async def test_other_location(svc: Services, router: respx.MockRouter) -> None:
    locations = await svc.names.locations([2004], character_id=CID)
    assert locations[2004] == LocationInfo(2004, "Asset Safety", "other", None)


def test_type_name(svc: Services) -> None:
    assert svc.names.type_name(627) == "Thorax"
    assert svc.names.type_name(1) == "#1"


async def test_structure_forbidden_is_remembered(svc: Services, router: respx.MockRouter) -> None:
    """Jede 403 zählt gegen das ESI-Fehlerlimit: nicht bei jedem Aufruf erneut fragen."""
    route = router.get(f"{ESI}/universe/structures/{STRUCTURE_ID}").mock(
        return_value=httpx.Response(403, json={"error": "Forbidden"})
    )
    await svc.names.locations([STRUCTURE_ID], character_id=CID)
    second = await svc.names.locations([STRUCTURE_ID], character_id=CID)
    assert second[STRUCTURE_ID].name == f"Unbekannte Struktur ({STRUCTURE_ID})"
    assert route.call_count == 1


async def test_structure_esi_failure_named_unknown(svc: Services, router: respx.MockRouter) -> None:
    router.get(f"{ESI}/universe/structures/{STRUCTURE_ID}").mock(return_value=httpx.Response(503))
    locations = await svc.names.locations([STRUCTURE_ID], character_id=CID)
    assert locations[STRUCTURE_ID].name == f"Unbekannte Struktur ({STRUCTURE_ID})"
