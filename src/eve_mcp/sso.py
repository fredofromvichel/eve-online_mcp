"""EVE-SSO: OAuth 2.0 Authorization Code mit PKCE, JWT-Prüfung, Refresh, Revoke (SPEC §4.1)."""

from __future__ import annotations

import base64
import hashlib
import secrets
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt

from eve_mcp.config import Settings

# Alle Lese-Rechte, die in der EVE-Anwendung freigegeben sind, plus Wegpunkte setzen (DESIGN §10).
# Achtung: EVE-SSO lehnt den Login ab, wenn hier ein Recht steht, das die Anwendung nicht freigibt.
SCOPES: tuple[str, ...] = (
    "publicData",
    "esi-calendar.read_calendar_events.v1",
    "esi-location.read_location.v1",
    "esi-location.read_ship_type.v1",
    "esi-skills.read_skills.v1",
    "esi-skills.read_skillqueue.v1",
    "esi-wallet.read_character_wallet.v1",
    "esi-clones.read_clones.v1",
    "esi-universe.read_structures.v1",
    "esi-killmails.read_killmails.v1",
    "esi-corporations.read_corporation_membership.v1",
    "esi-assets.read_assets.v1",
    "esi-fleets.read_fleet.v1",
    "esi-ui.write_waypoint.v1",
    "esi-ui.open_window.v1",
    "esi-fittings.read_fittings.v1",
    "esi-fittings.write_fittings.v1",
    "esi-corporations.read_structures.v1",
    "esi-characters.read_loyalty.v1",
    "esi-characters.read_medals.v1",
    "esi-characters.read_standings.v1",
    "esi-characters.read_contacts.v1",
    "esi-characters.read_agents_research.v1",
    "esi-industry.read_character_jobs.v1",
    "esi-markets.read_character_orders.v1",
    "esi-characters.read_blueprints.v1",
    "esi-characters.read_corporation_roles.v1",
    "esi-location.read_online.v1",
    "esi-contracts.read_character_contracts.v1",
    "esi-clones.read_implants.v1",
    "esi-characters.read_fatigue.v1",
    "esi-killmails.read_corporation_killmails.v1",
    "esi-corporations.track_members.v1",
    "esi-characters.read_notifications.v1",
    "esi-corporations.read_divisions.v1",
    "esi-corporations.read_contacts.v1",
    "esi-assets.read_corporation_assets.v1",
    "esi-corporations.read_titles.v1",
    "esi-corporations.read_blueprints.v1",
    "esi-contracts.read_corporation_contracts.v1",
    "esi-corporations.read_standings.v1",
    "esi-corporations.read_starbases.v1",
    "esi-industry.read_corporation_jobs.v1",
    "esi-markets.read_corporation_orders.v1",
    "esi-corporations.read_container_logs.v1",
    "esi-industry.read_character_mining.v1",
    "esi-industry.read_corporation_mining.v1",
    "esi-planets.read_customs_offices.v1",
    "esi-corporations.read_facilities.v1",
    "esi-corporations.read_medals.v1",
    "esi-characters.read_titles.v1",
    "esi-alliances.read_contacts.v1",
    "esi-characters.read_fw_stats.v1",
    "esi-corporations.read_fw_stats.v1",
    "esi-corporations.read_projects.v1",
    "esi-corporations.read_freelance_jobs.v1",
    "esi-characters.read_freelance_jobs.v1",
    "esi-structures.read_corporation.v1",
    "esi-structures.read_character.v1",
    "esi-activities.read_character.v1",
    "esi-access.read_lists.v1",
    "esi.activity.char:read",
    "esi.cosmetic.char:read",
)

VALID_ISSUERS = frozenset({"login.eveonline.com", "https://login.eveonline.com"})
EVE_AUDIENCE = "EVE Online"
JWT_LEEWAY_SECONDS = 60  # Uhrabweichung zwischen Server und EVE SSO
_SUB_PREFIX = "CHARACTER:EVE:"


class SsoError(Exception):
    pass


class InvalidGrant(SsoError):
    """Refresh-Token ungültig (z. B. Passwortwechsel oder Zugriff entzogen)."""


@dataclass(frozen=True)
class TokenSet:
    access_token: str
    refresh_token: str
    expires_at: float
    character_id: int
    character_name: str
    scopes: tuple[str, ...]


def make_pkce() -> tuple[str, str]:
    """Liefert (code_verifier, code_challenge) für PKCE mit S256."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode()).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    return verifier, challenge


class SsoClient:
    def __init__(self, settings: Settings, http: httpx.AsyncClient) -> None:
        self._settings = settings
        self._http = http
        self._jwks: dict[str, jwt.PyJWK] = {}

    @property
    def _auth(self) -> httpx.BasicAuth:
        return httpx.BasicAuth(
            self._settings.eve_client_id, self._settings.eve_client_secret.get_secret_value()
        )

    def _url(self, path: str) -> str:
        return f"{self._settings.sso_base_url}{path}"

    def authorize_url(self, state: str, code_challenge: str) -> str:
        query = urlencode(
            {
                "response_type": "code",
                "redirect_uri": self._settings.eve_callback_url,
                "client_id": self._settings.eve_client_id,
                "scope": " ".join(SCOPES),
                "state": state,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
            }
        )
        return f"{self._url('/v2/oauth/authorize')}?{query}"

    async def exchange_code(self, code: str, verifier: str) -> TokenSet:
        return await self._token_request(
            {"grant_type": "authorization_code", "code": code, "code_verifier": verifier}
        )

    async def refresh(self, refresh_token: str) -> TokenSet:
        return await self._token_request({"grant_type": "refresh_token", "refresh_token": refresh_token})

    async def revoke(self, refresh_token: str) -> None:
        try:
            response = await self._http.post(
                self._url("/v2/oauth/revoke"),
                data={"token_type_hint": "refresh_token", "token": refresh_token},
                auth=self._auth,
                headers=self._headers(),
                timeout=15.0,
            )
        except httpx.HTTPError as exc:
            raise SsoError("Token konnte nicht widerrufen werden (SSO nicht erreichbar)") from exc
        if response.status_code >= 400:
            raise SsoError(f"Token konnte nicht widerrufen werden (HTTP {response.status_code})")

    async def verify(self, access_token: str) -> dict[str, Any]:
        """Prüft Signatur (JWKS), Ablauf, Aussteller und Zielgruppe des Access-Tokens."""
        try:
            header = jwt.get_unverified_header(access_token)
        except jwt.PyJWTError as exc:
            raise SsoError("Access-Token ist kein gültiges JWT") from exc
        kid = header.get("kid")
        key = await self._jwk(kid)
        try:
            claims: dict[str, Any] = jwt.decode(
                access_token,
                key.key,
                algorithms=[key.algorithm_name],
                audience=self._settings.eve_client_id,
                options={"require": ["exp", "iss", "sub", "aud"], "verify_iss": False},
                leeway=JWT_LEEWAY_SECONDS,
            )
        except jwt.PyJWTError as exc:
            raise SsoError(f"Access-Token ungültig: {exc}") from exc
        if claims.get("iss") not in VALID_ISSUERS:
            raise SsoError("Access-Token hat einen unbekannten Aussteller")
        audience = claims.get("aud")
        audiences = audience if isinstance(audience, list) else [audience]
        if EVE_AUDIENCE not in audiences:
            raise SsoError("Access-Token ist nicht für EVE Online ausgestellt")
        if not str(claims.get("sub", "")).startswith(_SUB_PREFIX):
            raise SsoError("Access-Token gehört zu keinem Charakter")
        return claims

    # ------------------------------------------------------------------ internals

    def _headers(self) -> dict[str, str]:
        return {"User-Agent": self._settings.user_agent}

    async def _jwk(self, kid: str | None) -> jwt.PyJWK:
        if kid not in self._jwks:
            await self._load_jwks()
        key = self._jwks.get(kid or "")
        if key is None:
            raise SsoError("Signaturschlüssel des Access-Tokens unbekannt")
        return key

    async def _load_jwks(self) -> None:
        try:
            response = await self._http.get(self._url("/oauth/jwks"), headers=self._headers(), timeout=15.0)
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise SsoError("JWKS von EVE-SSO nicht abrufbar") from exc
        keys: dict[str, jwt.PyJWK] = {}
        for item in data.get("keys", []):
            try:
                keys[str(item["kid"])] = jwt.PyJWK(item)
            except (jwt.PyJWKError, KeyError):
                continue
        self._jwks = keys

    async def _token_request(self, form: dict[str, str]) -> TokenSet:
        try:
            response = await self._http.post(
                self._url("/v2/oauth/token"),
                data=form,
                auth=self._auth,
                headers=self._headers(),
                timeout=15.0,
            )
        except httpx.HTTPError as exc:
            raise SsoError("EVE-SSO ist nicht erreichbar") from exc
        if response.status_code >= 400:
            error = ""
            try:
                error = str(response.json().get("error", ""))
            except ValueError:
                pass
            if response.status_code in (400, 401) and error == "invalid_grant":
                raise InvalidGrant("Refresh-Token ist ungültig")
            raise SsoError(f"EVE-SSO lehnt die Anfrage ab (HTTP {response.status_code} {error})".strip())
        body = response.json()
        access_token = str(body["access_token"])
        claims = await self.verify(access_token)
        scopes = claims.get("scp", [])
        scope_tuple = (scopes,) if isinstance(scopes, str) else tuple(str(s) for s in scopes)
        return TokenSet(
            access_token=access_token,
            refresh_token=str(body.get("refresh_token") or form.get("refresh_token", "")),
            expires_at=time.time() + float(body.get("expires_in", 1199)),
            character_id=int(str(claims["sub"]).removeprefix(_SUB_PREFIX)),
            character_name=str(claims.get("name", "")),
            scopes=scope_tuple,
        )
