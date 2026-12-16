"""HTTP-Schicht: Bearer-Schutz für /mcp, Zugriffslog, Healthcheck und EVE-SSO-Routen."""

from __future__ import annotations

import hmac
import logging
import secrets
import time
from collections import OrderedDict
from collections.abc import Callable
from datetime import UTC, datetime
from html import escape

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from eve_mcp.logsetup import anonymize_ip
from eve_mcp.services import Services
from eve_mcp.sso import SsoError, make_pkce

log = logging.getLogger(__name__)
access_log = logging.getLogger("eve_mcp.access")

STATE_TTL_SECONDS = 600
MAX_PENDING_LOGINS = 50
PAGE_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}


# ---------------------------------------------------------------------- Middleware


def _header(scope: Scope, name: bytes) -> str | None:
    for key, value in scope.get("headers", []):
        if key.lower() == name:
            return str(value.decode("latin-1"))
    return None


def _is_protected(path: str) -> bool:
    return path == "/mcp" or path.startswith("/mcp/")


class BearerAuthMiddleware:
    """Lässt Anfragen an /mcp nur mit `Authorization: Bearer <MCP_API_TOKEN>` durch."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self._app = app
        self._token = token.encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and _is_protected(scope["path"]) and not self._authorized(scope):
            response = JSONResponse(
                {"error": "unauthorized", "message": "Gültiger Bearer-Token erforderlich"},
                status_code=401,
                headers={"WWW-Authenticate": 'Bearer realm="eve-mcp"', "Cache-Control": "no-store"},
            )
            await response(scope, receive, send)
            return
        await self._app(scope, receive, send)

    def _authorized(self, scope: Scope) -> bool:
        value = _header(scope, b"authorization")
        if not value:
            return False
        scheme, _, credentials = value.partition(" ")
        if scheme.lower() != "bearer":
            return False
        return hmac.compare_digest(credentials.strip().encode(), self._token)


def client_ip(scope: Scope) -> str:
    """Client-IP (von nginx über X-Real-IP/X-Forwarded-For), immer gekürzt."""
    ip = _header(scope, b"x-real-ip")
    if not ip:
        forwarded = _header(scope, b"x-forwarded-for")
        ip = forwarded.split(",")[0].strip() if forwarded else None
    if not ip and scope.get("client"):
        ip = scope["client"][0]
    return anonymize_ip(ip)


class AccessLogMiddleware:
    """Eine Logzeile pro Anfrage: Methode, Pfad ohne Query, Status, Dauer, gekürzte IP."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        started = time.perf_counter()
        status = 500

        async def send_wrapper(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = int(message["status"])
            await send(message)

        try:
            await self._app(scope, receive, send_wrapper)
        finally:
            access_log.info(
                "%s %s %d %.0fms %s",
                scope["method"],
                scope["path"],
                status,
                (time.perf_counter() - started) * 1000,
                client_ip(scope),
            )


# ---------------------------------------------------------------------- Login-Zustand


class LoginStateStore:
    """Offene SSO-Anmeldungen (state → PKCE-Verifier), 10 Minuten gültig, nur im Speicher."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        ttl: float = STATE_TTL_SECONDS,
        max_entries: int = MAX_PENDING_LOGINS,
    ) -> None:
        self._clock = clock
        self._ttl = ttl
        self._max = max_entries
        self._entries: OrderedDict[str, tuple[str, float]] = OrderedDict()

    def put(self, state: str, verifier: str) -> None:
        self._purge()
        while len(self._entries) >= self._max:
            self._entries.popitem(last=False)
        self._entries[state] = (verifier, self._clock() + self._ttl)

    def pop(self, state: str) -> str | None:
        self._purge()
        entry = self._entries.pop(state, None)
        return entry[0] if entry else None

    def _purge(self) -> None:
        now = self._clock()
        for key in [k for k, (_, expires) in self._entries.items() if expires <= now]:
            del self._entries[key]


# ---------------------------------------------------------------------- HTML


def _page(title: str, body: str, status_code: int = 200) -> HTMLResponse:
    html = (
        '<!DOCTYPE html>\n<html lang="de"><head><meta charset="utf-8">'
        f"<title>{escape(title)} – eve-mcp</title>"
        "<style>body{font-family:sans-serif;max-width:52rem;margin:2rem auto;padding:0 1rem;"
        "line-height:1.5}table{border-collapse:collapse}td,th{border:1px solid #999;padding:.3rem .6rem;"
        "text-align:left;vertical-align:top}.bad{color:#a00}.ok{color:#070}code{background:#eee}</style>"
        f"</head><body><h1>{escape(title)}</h1>\n{body}\n</body></html>"
    )
    return HTMLResponse(html, status_code=status_code, headers=PAGE_HEADERS)


def _format_time(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


# ---------------------------------------------------------------------- Routen


async def healthz(request: Request) -> Response:
    return JSONResponse({"status": "ok"}, headers={"Cache-Control": "no-store"})


def auth_routes(services: Services, states: LoginStateStore) -> list[Route]:
    settings = services.settings

    async def login(request: Request) -> Response:
        state = secrets.token_urlsafe(32)
        verifier, challenge = make_pkce()
        states.put(state, verifier)
        return RedirectResponse(
            services.sso.authorize_url(state, challenge), status_code=302, headers=PAGE_HEADERS
        )

    async def callback(request: Request) -> Response:
        params = request.query_params
        verifier = states.pop(params.get("state", ""))
        if verifier is None:
            return _page(
                "Anmeldung ungültig",
                '<p>Unbekannte oder abgelaufene Anmeldung. Bitte <a href="/auth/login">neu starten</a>.</p>',
                400,
            )
        if params.get("error") or not params.get("code"):
            return _page(
                "Anmeldung abgebrochen",
                '<p>EVE-SSO hat keine Freigabe erteilt. Bitte <a href="/auth/login">erneut anmelden</a>.</p>',
                400,
            )
        try:
            token_set = await services.sso.exchange_code(params["code"], verifier)
        except SsoError as exc:
            log.warning("SSO-Anmeldung fehlgeschlagen: %s", exc)
            return _page(
                "Anmeldung fehlgeschlagen",
                f'<p>{escape(str(exc))}</p><p><a href="/auth/login">Erneut versuchen</a></p>',
                502,
            )
        character_id = token_set.character_id
        if character_id not in settings.allowed_character_ids:
            try:
                await services.sso.revoke(token_set.refresh_token)
            except SsoError as exc:
                log.warning("Widerruf für abgelehnten Charakter fehlgeschlagen: %s", exc)
            log.warning("Anmeldung von nicht freigegebenem Charakter %d abgelehnt", character_id)
            return _page(
                "Charakter nicht freigegeben",
                f"<p>Der Charakter <strong>{escape(token_set.character_name)}</strong> "
                f"(ID <code>{character_id}</code>) ist nicht freigegeben. Der Token wurde widerrufen "
                "und nicht gespeichert.</p>"
                "<p>Zum Freigeben die ID in <code>ALLOWED_CHARACTER_IDS</code> in der <code>.env</code> "
                "eintragen, den Container neu starten und die Anmeldung wiederholen.</p>",
                403,
            )
        services.tokens.save(token_set)
        log.info("Charakter %d angemeldet", character_id)
        missing = services.tokens.missing_scopes(character_id)
        hint = (
            f'<p class="bad">Fehlende Scopes: {escape(", ".join(missing))}</p>'
            if missing
            else '<p class="ok">Alle benötigten Scopes wurden erteilt.</p>'
        )
        return _page(
            "Anmeldung erfolgreich",
            f"<p><strong>{escape(token_set.character_name)}</strong> (ID <code>{character_id}</code>) "
            f'ist verbunden.</p>{hint}<p><a href="/auth/status">Status anzeigen</a></p>',
        )

    async def status(request: Request) -> Response:
        stored = {c.character_id: c for c in services.tokens.list_characters()}
        ids = list(dict.fromkeys([*settings.allowed_character_ids, *stored]))
        rows = []
        for character_id in ids:
            character = stored.get(character_id)
            allowed = character_id in settings.allowed_character_ids
            if character is None:
                rows.append(
                    f"<tr><td>–</td><td><code>{character_id}</code></td>"
                    '<td class="bad">nicht angemeldet – <a href="/auth/login">/auth/login</a></td>'
                    "<td>–</td><td>–</td></tr>"
                )
                continue
            if not allowed:
                state = '<span class="bad">nicht mehr in ALLOWED_CHARACTER_IDS</span>'
            elif character.status != "ok":
                reason = f" ({escape(character.last_error)})" if character.last_error else ""
                state = (
                    f'<span class="bad">Login ungültig{reason} – bitte '
                    '<a href="/auth/login">erneut /auth/login</a> aufrufen</span>'
                )
            else:
                state = '<span class="ok">ok</span>'
            missing = services.tokens.missing_scopes(character_id)
            missing_html = (
                '<span class="bad">' + "<br>".join(escape(s) for s in missing) + "</span>"
                if missing
                else "keine"
            )
            rows.append(
                f"<tr><td>{escape(character.name)}</td><td><code>{character_id}</code></td>"
                f"<td>{state}</td><td>{_format_time(character.updated_at)}</td><td>{missing_html}</td></tr>"
            )
        table = (
            "<table><tr><th>Charakter</th><th>ID</th><th>Status</th><th>Aktualisiert</th>"
            "<th>Fehlende Scopes</th></tr>" + "".join(rows) + "</table>"
        )
        sde_release = services.sde.release() or "noch nicht geladen"
        return _page(
            "eve-mcp Status",
            f"{table}<p>SDE-Stand: {escape(sde_release)}</p>"
            '<p><a href="/auth/login">Charakter anmelden</a></p>',
        )

    return [
        Route("/auth/login", login, methods=["GET"]),
        Route("/auth/callback", callback, methods=["GET"]),
        Route("/auth/status", status, methods=["GET"]),
    ]
