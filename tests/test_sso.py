from __future__ import annotations

import base64
import hashlib
from collections.abc import AsyncIterator, Callable
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import respx

from eve_mcp.config import Settings
from eve_mcp.sso import SCOPES, InvalidGrant, SsoClient, SsoError, make_pkce
from tests.conftest import TEST_CHAR_ID, TEST_CHAR_NAME
from tests.jwt_helpers import CLIENT_ID, make_jwks_and_signer

SSO = "https://login.eveonline.com"


@pytest.fixture(scope="module")
def keys() -> tuple[dict[str, Any], Callable[..., str]]:
    return make_jwks_and_signer()


@pytest.fixture
async def sso(settings: Settings) -> AsyncIterator[SsoClient]:
    async with httpx.AsyncClient() as http:
        yield SsoClient(settings, http)


def token_response(access: str, refresh: str = "rt-1") -> httpx.Response:
    return httpx.Response(
        200,
        json={"access_token": access, "expires_in": 1199, "token_type": "Bearer", "refresh_token": refresh},
    )


def test_scopes_match_operator_decision() -> None:
    """DESIGN §10: alle Lese-Rechte der EVE-App plus Wegpunkte; keine sonstigen Schreibrechte."""
    assert SCOPES[0] == "publicData"
    assert len(SCOPES) == len(set(SCOPES)) == 63
    assert "esi-characters.read_contacts.v1" in SCOPES
    # vom Betreiber in der EVE-App abgewählt (Einzahl veraltet, Mehrzahl ohne Corp-Rolle nutzlos)
    assert "esi-wallet.read_corporation_wallet.v1" not in SCOPES
    assert "esi-wallet.read_corporation_wallets.v1" not in SCOPES
    assert "esi-universe.read_structures.v1" in SCOPES
    assert "esi-corporations.read_projects.v1" in SCOPES
    assert "esi.cosmetic.char:read" in SCOPES
    writes = [s for s in SCOPES if "write" in s or "manage" in s or "send" in s or "respond" in s]
    assert writes == ["esi-ui.write_waypoint.v1", "esi-fittings.write_fittings.v1"]
    assert "esi-ui.open_window.v1" in SCOPES
    assert "esi-characters.write_contacts.v1" not in SCOPES


def test_authorize_url_has_pkce_state_and_scopes(sso: SsoClient) -> None:
    url = urlparse(sso.authorize_url("state-123", "challenge-abc"))
    assert f"{url.scheme}://{url.netloc}{url.path}" == f"{SSO}/v2/oauth/authorize"
    query = {k: v[0] for k, v in parse_qs(url.query).items()}
    assert query["response_type"] == "code"
    assert query["client_id"] == CLIENT_ID
    assert query["redirect_uri"] == "https://eve-mcp.example.com/auth/callback"
    assert query["code_challenge"] == "challenge-abc"
    assert query["code_challenge_method"] == "S256"
    assert query["state"] == "state-123"
    assert query["scope"].split(" ") == list(SCOPES)


def test_pkce_challenge_is_s256() -> None:
    verifier, challenge = make_pkce()
    assert 43 <= len(verifier) <= 128
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    assert challenge == expected


@respx.mock
async def test_exchange_uses_basic_auth_and_verifier(
    sso: SsoClient, keys: tuple[dict[str, Any], Callable[..., str]]
) -> None:
    jwks, sign = keys
    respx.get(f"{SSO}/oauth/jwks").mock(return_value=httpx.Response(200, json=jwks))
    access = sign(TEST_CHAR_ID, TEST_CHAR_NAME, scopes=list(SCOPES))
    route = respx.post(f"{SSO}/v2/oauth/token").mock(return_value=token_response(access))
    tokens = await sso.exchange_code("code-1", "verifier-1")
    request = route.calls.last.request
    expected_auth = base64.b64encode(b"test-client-id:test-client-secret").decode()
    assert request.headers["Authorization"] == f"Basic {expected_auth}"
    form = parse_qs(request.content.decode())
    assert form["grant_type"] == ["authorization_code"]
    assert form["code"] == ["code-1"]
    assert form["code_verifier"] == ["verifier-1"]
    assert tokens.character_id == TEST_CHAR_ID
    assert tokens.character_name == TEST_CHAR_NAME
    assert tokens.refresh_token == "rt-1"
    assert tokens.scopes == SCOPES


@respx.mock
async def test_single_scope_string_claim(
    sso: SsoClient, keys: tuple[dict[str, Any], Callable[..., str]]
) -> None:
    jwks, sign = keys
    respx.get(f"{SSO}/oauth/jwks").mock(return_value=httpx.Response(200, json=jwks))
    respx.post(f"{SSO}/v2/oauth/token").mock(
        return_value=token_response(sign(TEST_CHAR_ID, TEST_CHAR_NAME, scopes="publicData"))
    )
    tokens = await sso.exchange_code("c", "v")
    assert tokens.scopes == ("publicData",)


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"aud": ["anderer-client", "EVE Online"]}, "audience"),
        ({"aud": [CLIENT_ID]}, "EVE Online fehlt"),
        ({"iss": "https://evil.example.com"}, "issuer"),
        ({"exp_in": -120}, "abgelaufen (jenseits der Toleranz)"),
    ],
)
@respx.mock
async def test_verify_rejects_bad_tokens(
    sso: SsoClient, keys: tuple[dict[str, Any], Callable[..., str]], kwargs: dict[str, Any], reason: str
) -> None:
    jwks, sign = keys
    respx.get(f"{SSO}/oauth/jwks").mock(return_value=httpx.Response(200, json=jwks))
    with pytest.raises(SsoError):
        await sso.verify(sign(TEST_CHAR_ID, TEST_CHAR_NAME, **kwargs))


@respx.mock
async def test_verify_accepts_issuer_without_scheme(
    sso: SsoClient, keys: tuple[dict[str, Any], Callable[..., str]]
) -> None:
    jwks, sign = keys
    respx.get(f"{SSO}/oauth/jwks").mock(return_value=httpx.Response(200, json=jwks))
    claims = await sso.verify(sign(TEST_CHAR_ID, TEST_CHAR_NAME, iss="login.eveonline.com"))
    assert claims["name"] == TEST_CHAR_NAME


@respx.mock
async def test_verify_tolerates_small_clock_skew(
    sso: SsoClient, keys: tuple[dict[str, Any], Callable[..., str]]
) -> None:
    """Geht die Serveruhr gegenüber EVE SSO etwas nach, liegt `iat` in der Zukunft – das muss gehen."""
    jwks, sign = keys
    respx.get(f"{SSO}/oauth/jwks").mock(return_value=httpx.Response(200, json=jwks))
    claims = await sso.verify(sign(TEST_CHAR_ID, TEST_CHAR_NAME, iat_in=30))
    assert claims["name"] == TEST_CHAR_NAME


@respx.mock
async def test_verify_rejects_foreign_signature(sso: SsoClient) -> None:
    jwks, _ = make_jwks_and_signer()
    _, other_sign = make_jwks_and_signer()
    respx.get(f"{SSO}/oauth/jwks").mock(return_value=httpx.Response(200, json=jwks))
    with pytest.raises(SsoError):
        await sso.verify(other_sign(TEST_CHAR_ID, TEST_CHAR_NAME))


@respx.mock
async def test_jwks_cached(sso: SsoClient, keys: tuple[dict[str, Any], Callable[..., str]]) -> None:
    jwks, sign = keys
    route = respx.get(f"{SSO}/oauth/jwks").mock(return_value=httpx.Response(200, json=jwks))
    await sso.verify(sign(TEST_CHAR_ID, TEST_CHAR_NAME))
    await sso.verify(sign(TEST_CHAR_ID, TEST_CHAR_NAME))
    assert route.call_count == 1


@respx.mock
async def test_refresh_sends_refresh_token(
    sso: SsoClient, keys: tuple[dict[str, Any], Callable[..., str]]
) -> None:
    jwks, sign = keys
    respx.get(f"{SSO}/oauth/jwks").mock(return_value=httpx.Response(200, json=jwks))
    route = respx.post(f"{SSO}/v2/oauth/token").mock(
        return_value=token_response(sign(TEST_CHAR_ID, TEST_CHAR_NAME), refresh="rt-2")
    )
    tokens = await sso.refresh("rt-1")
    form = parse_qs(route.calls.last.request.content.decode())
    assert form == {"grant_type": ["refresh_token"], "refresh_token": ["rt-1"]}
    assert tokens.refresh_token == "rt-2"


@respx.mock
async def test_refresh_invalid_grant_raises(sso: SsoClient) -> None:
    respx.post(f"{SSO}/v2/oauth/token").mock(
        return_value=httpx.Response(400, json={"error": "invalid_grant", "error_description": "x"})
    )
    with pytest.raises(InvalidGrant):
        await sso.refresh("rt-alt")


@respx.mock
async def test_refresh_server_error_is_not_invalid_grant(sso: SsoClient) -> None:
    respx.post(f"{SSO}/v2/oauth/token").mock(return_value=httpx.Response(503))
    with pytest.raises(SsoError) as info:
        await sso.refresh("rt-1")
    assert not isinstance(info.value, InvalidGrant)


@respx.mock
async def test_revoke_posts_refresh_token(sso: SsoClient) -> None:
    route = respx.post(f"{SSO}/v2/oauth/revoke").mock(return_value=httpx.Response(200))
    await sso.revoke("rt-weg")
    request = route.calls.last.request
    form = parse_qs(request.content.decode())
    assert form == {"token_type_hint": ["refresh_token"], "token": ["rt-weg"]}
    assert request.headers["Authorization"].startswith("Basic ")
