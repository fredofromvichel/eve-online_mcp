from __future__ import annotations

import json
from collections.abc import AsyncIterator
from email.utils import formatdate
from pathlib import Path

import httpx
import pytest
import respx

from eve_mcp.config import Settings
from eve_mcp.db import Database
from eve_mcp.esi import EsiClient, EsiError, EsiForbidden, EsiNotFound, TokenUnavailable
from eve_mcp.httpcache import HttpCache, ensure_schema

ESI = "https://esi.evetech.net"
NOW = 1_800_000_000.0


class FakeClock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> float:
        return self.now


class FakeSleep:
    def __init__(self, clock: FakeClock) -> None:
        self.calls: list[float] = []
        self.clock = clock

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)
        self.clock.now += seconds


class FakeTokens:
    def __init__(self) -> None:
        self.unavailable = False

    async def access_token(self, character_id: int) -> str:
        if self.unavailable:
            raise TokenUnavailable("EVE-SSO ist nicht erreichbar")
        return "access-1"


def expires_in(clock: FakeClock, seconds: int) -> str:
    return formatdate(clock.now + seconds, usegmt=True)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def sleep(clock: FakeClock) -> FakeSleep:
    return FakeSleep(clock)


@pytest.fixture
async def esi(
    settings: Settings, tmp_path: Path, clock: FakeClock, sleep: FakeSleep
) -> AsyncIterator[EsiClient]:
    db = Database(tmp_path / "esi.sqlite3")
    ensure_schema(db)
    async with httpx.AsyncClient() as http:
        yield EsiClient(settings, HttpCache(db), http, FakeTokens(), clock=clock, sleep=sleep)


@respx.mock
async def test_sends_required_headers(esi: EsiClient, clock: FakeClock) -> None:
    route = respx.get(f"{ESI}/characters/2100000001/wallet").mock(
        return_value=httpx.Response(200, json=123.4, headers={"Expires": expires_in(clock, 120)})
    )
    result = await esi.get("/characters/2100000001/wallet", character_id=2100000001)
    assert result.data == 123.4
    request = route.calls.last.request
    assert request.headers["X-Compatibility-Date"] == "2026-11-19"
    assert request.headers["User-Agent"] == (
        "eve-mcp/0.1.0 (ops@example.com; https://github.com/example/eve-mcp)"
    )
    assert request.headers["Authorization"] == "Bearer access-1"


@respx.mock
async def test_public_request_has_no_authorization(esi: EsiClient, clock: FakeClock) -> None:
    route = respx.get(f"{ESI}/status").mock(return_value=httpx.Response(200, json={"players": 1}))
    await esi.get("/status")
    assert "Authorization" not in route.calls.last.request.headers


@respx.mock
async def test_no_request_before_expires(esi: EsiClient, clock: FakeClock) -> None:
    expires = expires_in(clock, 300)
    route = respx.get(f"{ESI}/markets/prices").mock(
        return_value=httpx.Response(200, json=[{"type_id": 34}], headers={"Expires": expires})
    )
    first = await esi.get("/markets/prices")
    clock.now += 299
    second = await esi.get("/markets/prices")
    assert route.call_count == 1
    assert second.data == first.data
    assert second.cached_until is not None
    assert second.cached_until.timestamp() == NOW + 300


@respx.mock
async def test_revalidates_with_etag_and_handles_304(esi: EsiClient, clock: FakeClock) -> None:
    route = respx.get(f"{ESI}/markets/prices")
    route.side_effect = [
        httpx.Response(200, json=[1], headers={"Expires": expires_in(clock, 60), "ETag": '"v1"'}),
        httpx.Response(304, headers={"Expires": expires_in(clock, 600), "ETag": '"v1"'}),
    ]
    await esi.get("/markets/prices")
    clock.now += 61
    result = await esi.get("/markets/prices")
    assert route.call_count == 2
    assert route.calls.last.request.headers["If-None-Match"] == '"v1"'
    assert result.data == [1]
    assert result.cached_until is not None
    assert result.cached_until.timestamp() == NOW + 600


@respx.mock
async def test_paginates_all_pages(esi: EsiClient, clock: FakeClock) -> None:
    def page(request: httpx.Request) -> httpx.Response:
        number = int(request.url.params.get("page", "1"))
        return httpx.Response(
            200,
            json=[number * 10, number * 10 + 1],
            headers={"X-Pages": "3", "Expires": expires_in(clock, 60)},
        )

    route = respx.get(f"{ESI}/characters/2100000001/assets").mock(side_effect=page)
    result = await esi.get_paged("/characters/2100000001/assets", character_id=2100000001)
    assert route.call_count == 3
    assert result.data == [10, 11, 20, 21, 30, 31]
    assert result.partial is False


@respx.mock
async def test_paged_budget_returns_partial(esi: EsiClient, clock: FakeClock) -> None:
    def page(request: httpx.Request) -> httpx.Response:
        clock.now += 4.5  # jede Seite dauert 4,5 s
        number = int(request.url.params.get("page", "1"))
        return httpx.Response(200, json=[number], headers={"X-Pages": "5", "Expires": expires_in(clock, 60)})

    respx.get(f"{ESI}/markets/10000002/orders").mock(side_effect=page)
    result = await esi.get_paged("/markets/10000002/orders", budget_seconds=8.0)
    assert result.partial is True
    assert result.data == [1, 2]


@respx.mock
async def test_retries_5xx_twice_then_raises(esi: EsiClient, sleep: FakeSleep) -> None:
    route = respx.get(f"{ESI}/status").mock(return_value=httpx.Response(503))
    with pytest.raises(EsiError) as info:
        await esi.get("/status")
    assert info.value.status == 503
    assert route.call_count == 3
    assert len(sleep.calls) == 2
    assert all(0.2 <= s <= 0.8 for s in sleep.calls)


@respx.mock
async def test_network_error_retried(esi: EsiClient) -> None:
    route = respx.get(f"{ESI}/status")
    route.side_effect = [httpx.ConnectError("weg"), httpx.Response(200, json={"ok": True})]
    result = await esi.get("/status")
    assert result.data == {"ok": True}
    assert route.call_count == 2


@respx.mock
async def test_stale_cache_served_on_5xx(esi: EsiClient, clock: FakeClock) -> None:
    route = respx.get(f"{ESI}/markets/prices")
    route.side_effect = [
        httpx.Response(200, json=["alt"], headers={"Expires": expires_in(clock, 60)}),
        httpx.Response(502),
        httpx.Response(502),
        httpx.Response(502),
    ]
    await esi.get("/markets/prices")
    clock.now += 120
    result = await esi.get("/markets/prices")
    assert result.stale is True
    assert result.data == ["alt"]


@respx.mock
async def test_stale_cache_served_when_sso_unavailable(
    settings: Settings, tmp_path: Path, clock: FakeClock, sleep: FakeSleep
) -> None:
    db = Database(tmp_path / "esi-sso.sqlite3")
    ensure_schema(db)
    tokens = FakeTokens()
    respx.get(f"{ESI}/characters/1/skills").mock(
        return_value=httpx.Response(200, json={"total_sp": 5}, headers={"Expires": expires_in(clock, 60)})
    )
    async with httpx.AsyncClient() as http:
        esi = EsiClient(settings, HttpCache(db), http, tokens, clock=clock, sleep=sleep)
        await esi.get("/characters/1/skills", character_id=1)
        clock.now += 120
        tokens.unavailable = True
        result = await esi.get("/characters/1/skills", character_id=1)
        assert result.stale is True
        assert result.data == {"total_sp": 5}
        with pytest.raises(EsiError, match="EVE-SSO") as excinfo:
            await esi.get("/characters/1/wallet", character_id=1)
        assert excinfo.value.transient is True


@respx.mock
async def test_420_waits_for_error_limit_reset(esi: EsiClient, sleep: FakeSleep) -> None:
    route = respx.get(f"{ESI}/status")
    route.side_effect = [
        httpx.Response(420, headers={"X-ESI-Error-Limit-Remain": "0", "X-ESI-Error-Limit-Reset": "7"}),
        httpx.Response(200, json={"ok": True}),
    ]
    result = await esi.get("/status")
    assert result.data == {"ok": True}
    assert sleep.calls == [7]


@respx.mock
async def test_429_waits_retry_after(esi: EsiClient, sleep: FakeSleep) -> None:
    route = respx.get(f"{ESI}/status")
    route.side_effect = [
        httpx.Response(429, headers={"Retry-After": "3"}),
        httpx.Response(200, json={"ok": True}),
    ]
    result = await esi.get("/status")
    assert result.data == {"ok": True}
    assert sleep.calls == [3]


@respx.mock
async def test_low_error_limit_pauses_before_next_request(esi: EsiClient, sleep: FakeSleep) -> None:
    respx.get(f"{ESI}/a").mock(
        return_value=httpx.Response(
            200, json=1, headers={"X-ESI-Error-Limit-Remain": "5", "X-ESI-Error-Limit-Reset": "4"}
        )
    )
    respx.get(f"{ESI}/b").mock(return_value=httpx.Response(200, json=2))
    await esi.get("/a")
    assert sleep.calls == []
    await esi.get("/b")
    assert sleep.calls == [4]


@respx.mock
async def test_long_error_limit_pause_raises_without_request(esi: EsiClient, sleep: FakeSleep) -> None:
    respx.get(f"{ESI}/a").mock(
        return_value=httpx.Response(
            200, json=1, headers={"X-ESI-Error-Limit-Remain": "5", "X-ESI-Error-Limit-Reset": "20"}
        )
    )
    route_b = respx.get(f"{ESI}/b").mock(return_value=httpx.Response(200, json=2))
    await esi.get("/a")
    with pytest.raises(EsiError) as info:
        await esi.get("/b")
    assert info.value.status == 420
    assert route_b.call_count == 0
    assert sleep.calls == []


@respx.mock
async def test_403_raises_forbidden(esi: EsiClient) -> None:
    route = respx.get(f"{ESI}/universe/structures/1035466617946").mock(
        return_value=httpx.Response(403, json={"error": "Forbidden"})
    )
    with pytest.raises(EsiForbidden):
        await esi.get("/universe/structures/1035466617946", character_id=2100000001)
    assert route.call_count == 1


@respx.mock
async def test_404_raises_not_found(esi: EsiClient) -> None:
    route = respx.get(f"{ESI}/characters/1").mock(return_value=httpx.Response(404, json={"error": "x"}))
    with pytest.raises(EsiNotFound):
        await esi.get("/characters/1")
    assert route.call_count == 1


@respx.mock
async def test_post_universe_names_cached(esi: EsiClient, clock: FakeClock) -> None:
    route = respx.post(f"{ESI}/universe/names").mock(
        return_value=httpx.Response(200, json=[{"id": 60003760, "name": "Jita IV", "category": "station"}])
    )
    first = await esi.post("/universe/names", [60003760])
    second = await esi.post("/universe/names", [60003760])
    assert route.call_count == 1
    assert json.loads(route.calls.last.request.content) == [60003760]
    assert second.data == first.data


@respx.mock
async def test_post_route_not_cached(esi: EsiClient) -> None:
    route = respx.post(f"{ESI}/route/30000142/30002187").mock(
        return_value=httpx.Response(200, json={"route": [30000142, 30002187]})
    )
    await esi.post("/route/30000142/30002187", {"preference": "Shorter"})
    await esi.post("/route/30000142/30002187", {"preference": "Shorter"})
    assert route.call_count == 2


@respx.mock
async def test_write_posts_json_and_returns_body(esi: EsiClient) -> None:
    route = respx.post(f"{ESI}/characters/2100000001/fittings").mock(
        return_value=httpx.Response(201, json={"fitting_id": 77})
    )
    data = await esi.write(
        "POST", "/characters/2100000001/fittings", json_body={"a": 1}, character_id=2100000001
    )
    assert data == {"fitting_id": 77}
    assert json.loads(route.calls.last.request.content) == {"a": 1}
    assert route.calls.last.request.headers["Authorization"] == "Bearer access-1"


@respx.mock
async def test_write_delete_without_body(esi: EsiClient) -> None:
    respx.delete(f"{ESI}/characters/2100000001/fittings/77").mock(return_value=httpx.Response(204))
    assert await esi.write("DELETE", "/characters/2100000001/fittings/77", character_id=2100000001) is None


@respx.mock
async def test_write_is_never_retried(esi: EsiClient, sleep: FakeSleep) -> None:
    """Ein wiederholter POST könnte ein Fitting doppelt anlegen."""
    route = respx.post(f"{ESI}/ui/openwindow/marketdetails").mock(return_value=httpx.Response(503))
    with pytest.raises(EsiError):
        await esi.write(
            "POST", "/ui/openwindow/marketdetails", params={"type_id": 34}, character_id=2100000001
        )
    assert route.call_count == 1
    route.side_effect = [httpx.ConnectError("weg")]
    with pytest.raises(EsiError):
        await esi.write(
            "POST", "/ui/openwindow/marketdetails", params={"type_id": 34}, character_id=2100000001
        )
    assert route.call_count == 2
    assert sleep.calls == []
