"""ASGI-App: MCP-Endpunkt (Streamable HTTP) plus Auth- und Health-Routen."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.routing import Mount, Route
from starlette.types import ASGIApp

from eve_mcp.config import Settings, load_settings
from eve_mcp.logsetup import setup_logging
from eve_mcp.services import Services, build_services
from eve_mcp.tools import register_tools
from eve_mcp.web import AccessLogMiddleware, BearerAuthMiddleware, LoginStateStore, auth_routes, healthz

INSTRUCTIONS = (
    "Überwiegend lesender Zugriff auf EVE-Online-Daten der freigegebenen Charaktere (ESI) und auf statische "
    "Spieldaten (SDE). Aktionen im Spiel nur auf ausdrücklichen Wunsch des Nutzers: `set_waypoint` "
    "(Autopilot-Wegpunkt), `save_fitting`/`delete_fitting` (nur selbst angelegte Fittings) und "
    "`open_market_window`/`open_info_window`/`open_contract_window` (Fenster im Client; wirken nur bei "
    "eingeloggtem Charakter). Fehler beginnen mit einem Code wie `missing_scope:`. "
    "Welche Rechte (Scopes) je Charakter erteilt sind und welche Tools damit "
    "funktionieren, zeigt `get_capabilities`; für Daten ohne eigenes Tool (Kalender, Blueprints, "
    "Kontrakte, Industrie, Klone, Killmails, Flotte, Corporation …) gibt es `esi_get`. Antworten "
    "enthalten `as_of` und `cached_until`; Daten können bis dahin zwischengespeichert sein. "
    "Spielbegriffe (Item-, Skill-, Systemnamen) sind englisch. Ohne Angabe von `character` wird der "
    "erste freigegebene Charakter verwendet."
)


def create_app(
    settings: Settings, services: Services | None = None, *, background_tasks: bool = True
) -> ASGIApp:
    svc = services or build_services(settings)
    server = MCPServer(name="eve-mcp", instructions=INSTRUCTIONS)
    register_tools(server, svc)
    mcp_app = server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[settings.public_host, "127.0.0.1:*", "localhost:*"],
            allowed_origins=[settings.public_base_url],
        ),
    )

    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        await svc.startup(background_tasks=background_tasks)
        try:
            async with server.session_manager.run():
                yield
        finally:
            await svc.shutdown()

    routes = [
        Route("/healthz", healthz, methods=["GET"]),
        *auth_routes(svc, LoginStateStore()),
        Mount("/", app=mcp_app),
    ]
    app = Starlette(routes=routes, lifespan=lifespan)
    # Log außen, damit auch abgewiesene Zugriffe (401) protokolliert werden
    return AccessLogMiddleware(BearerAuthMiddleware(app, settings.mcp_api_token.get_secret_value()))


def main() -> None:
    settings = load_settings()
    setup_logging(settings)
    uvicorn.run(
        create_app(settings),
        host="0.0.0.0",  # noqa: S104 - nur im Container; Docker veröffentlicht den Port nur auf 127.0.0.1
        port=8000,
        proxy_headers=False,
        access_log=False,
        server_header=False,
    )
