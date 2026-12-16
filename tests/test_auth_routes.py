from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import respx
from starlette.testclient import TestClient

from eve_mcp.app import create_app
from eve_mcp.config import Settings
from eve_mcp.services import Services, build_services
from eve_mcp.sso import SCOPES, TokenSet
from eve_mcp.web import LoginStateStore
from tests.conftest import FOREIGN_CHAR_ID, FOREIGN_CHAR_NAME, TEST_CHAR_ID, TEST_CHAR_NAME
from tests.jwt_helpers import make_jwks_and_signer

SSO = "https://login.eveonline.com"
BASE_URL = "https://eve-mcp.example.com"


@pytest.fixture(scope="module")
def keys() -> tuple[dict[str, Any], Callable[..., str]]:
    return make_jwks_and_signer()


@pytest.fixture
def services(settings: Settings) -> Services:
    return build_services(settings)


@pytest.fixture
def client(settings: Settings, services: Services) -> Iterator[TestClient]:
    app = create_app(settings, services, background_tasks=False)
    with TestClient(app, base_url=BASE_URL) as test_client:
        yield test_client


def start_login(client: TestClient) -> str:
    response = client.get("/auth/login", follow_redirects=False)
    assert response.status_code == 302
    return parse_qs(urlparse(response.headers["location"]).query)["state"][0]


def mock_sso(
    router: respx.MockRouter, keys: tuple[dict[str, Any], Callable[..., str]], char_id: int, name: str
) -> respx.Route:
    jwks, sign = keys
    router.get(f"{SSO}/oauth/jwks").mock(return_value=httpx.Response(200, json=jwks))
    router.post(f"{SSO}/v2/oauth/token").mock(
        return_value=httpx.Response(
            200,
            json={
                "access_token": sign(char_id, name, scopes=list(SCOPES)),
                "expires_in": 1199,
                "token_type": "Bearer",
                "refresh_token": "rt-login",
            },
        )
    )
    return router.post(f"{SSO}/v2/oauth/revoke").mock(return_value=httpx.Response(200))


def test_login_redirects_to_sso_with_state(client: TestClient) -> None:
    response = client.get("/auth/login", follow_redirects=False)
    assert response.status_code == 302
    location = response.headers["location"]
    assert location.startswith(f"{SSO}/v2/oauth/authorize?")
    query = parse_qs(urlparse(location).query)
    assert query["state"][0]
    assert query["code_challenge_method"] == ["S256"]
    assert response.headers["cache-control"] == "no-store"


def test_callback_unknown_state_400(client: TestClient) -> None:
    response = client.get("/auth/callback", params={"code": "abc", "state": "unbekannt"})
    assert response.status_code == 400


def test_callback_sso_error_param_400(client: TestClient) -> None:
    state = start_login(client)
    response = client.get("/auth/callback", params={"error": "access_denied", "state": state})
    assert response.status_code == 400


def test_callback_stores_allowed_character(
    client: TestClient, services: Services, keys: tuple[dict[str, Any], Callable[..., str]]
) -> None:
    state = start_login(client)
    with respx.mock(assert_all_called=False) as router:
        revoke = mock_sso(router, keys, TEST_CHAR_ID, TEST_CHAR_NAME)
        response = client.get("/auth/callback", params={"code": "abc", "state": state})
    assert response.status_code == 200
    assert TEST_CHAR_NAME in response.text
    assert revoke.call_count == 0
    stored = services.tokens.get(TEST_CHAR_ID)
    assert stored is not None
    assert stored.status == "ok"
    # Zustand ist verbraucht: zweiter Aufruf mit gleichem state schlägt fehl
    assert client.get("/auth/callback", params={"code": "abc", "state": state}).status_code == 400


def test_callback_rejects_foreign_character_and_revokes(
    client: TestClient, services: Services, keys: tuple[dict[str, Any], Callable[..., str]]
) -> None:
    state = start_login(client)
    with respx.mock(assert_all_called=False) as router:
        revoke = mock_sso(router, keys, FOREIGN_CHAR_ID, FOREIGN_CHAR_NAME)
        response = client.get("/auth/callback", params={"code": "abc", "state": state})
    assert response.status_code == 403
    assert str(FOREIGN_CHAR_ID) in response.text
    assert "ALLOWED_CHARACTER_IDS" in response.text
    assert revoke.call_count == 1
    assert parse_qs(revoke.calls.last.request.content.decode())["token"] == ["rt-login"]
    assert services.tokens.get(FOREIGN_CHAR_ID) is None


def test_state_expires_after_10_minutes() -> None:
    now = [1000.0]
    store = LoginStateStore(clock=lambda: now[0])
    store.put("s1", "v1")
    store.put("s2", "v2")
    assert store.pop("s1") == "v1"
    now[0] += 601
    assert store.pop("s2") is None


def test_status_lists_characters_and_missing_scopes(client: TestClient, services: Services) -> None:
    scopes = tuple(s for s in SCOPES if s != "esi-wallet.read_character_wallet.v1")
    services.tokens.save(
        TokenSet("geheimer-access", "geheimer-refresh", 9e12, TEST_CHAR_ID, TEST_CHAR_NAME, scopes)
    )
    response = client.get("/auth/status")
    assert response.status_code == 200
    assert TEST_CHAR_NAME in response.text
    assert "esi-wallet.read_character_wallet.v1" in response.text
    assert "nicht angemeldet" in response.text  # Testpilot Zwei fehlt noch
    assert "geheimer" not in response.text


def test_status_shows_invalid_token(client: TestClient, services: Services) -> None:
    services.tokens.save(TokenSet("a", "rt", 9e12, TEST_CHAR_ID, TEST_CHAR_NAME, SCOPES))
    services.tokens.mark_invalid(TEST_CHAR_ID, "Refresh-Token ungültig")
    response = client.get("/auth/status")
    assert "ungültig" in response.text
    assert "erneut /auth/login" in response.text


def test_status_escapes_html(client: TestClient, services: Services) -> None:
    services.tokens.save(TokenSet("a", "rt", 9e12, TEST_CHAR_ID, "<script>x</script>", SCOPES))
    response = client.get("/auth/status")
    assert "<script>x</script>" not in response.text
    assert "&lt;script&gt;" in response.text
