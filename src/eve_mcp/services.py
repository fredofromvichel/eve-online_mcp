"""Zentraler Container für alle langlebigen Objekte (DB, HTTP-Client, ESI, SDE, SSO, Tokens)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from dataclasses import dataclass, field

import httpx

from eve_mcp import httpcache, sde, tokens, writes
from eve_mcp.config import Settings
from eve_mcp.crypto import TokenCipher
from eve_mcp.db import Database
from eve_mcp.esi import EsiClient
from eve_mcp.httpcache import HttpCache
from eve_mcp.names import NameResolver
from eve_mcp.sde import Sde, SdeSync
from eve_mcp.sso import SsoClient
from eve_mcp.tokens import TokenStore
from eve_mcp.writes import WriteGuard

log = logging.getLogger(__name__)

CACHE_RETENTION_SECONDS = 7 * 24 * 3600


@dataclass
class Services:
    settings: Settings
    db: Database
    http: httpx.AsyncClient
    esi: EsiClient
    sde: Sde
    sde_sync: SdeSync
    sso: SsoClient
    tokens: TokenStore
    names: NameResolver
    writes: WriteGuard
    _background: list[asyncio.Task[None]] = field(default_factory=list)

    async def startup(self, *, background_tasks: bool = True) -> None:
        removed = HttpCache(self.db).prune(time.time() - CACHE_RETENTION_SECONDS)
        if removed:
            log.info("%d veraltete Cache-Einträge entfernt", removed)
        self._log_character_state()
        if background_tasks:
            self._background.append(asyncio.create_task(self.sde_sync.run_forever(), name="sde-sync"))

    async def shutdown(self) -> None:
        for task in self._background:
            task.cancel()
        for task in self._background:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._background.clear()
        await self.http.aclose()
        self.db.close()

    def _log_character_state(self) -> None:
        for character_id in self.settings.allowed_character_ids:
            stored = self.tokens.get(character_id)
            if stored is None:
                log.warning("Charakter %d ist noch nicht angemeldet (/auth/login)", character_id)
                continue
            if stored.status != "ok":
                log.warning("Login von Charakter %d ist ungültig, bitte /auth/login", character_id)
            missing = self.tokens.missing_scopes(character_id)
            if missing:
                log.warning("Charakter %d fehlen Scopes: %s", character_id, ", ".join(missing))


def build_services(settings: Settings) -> Services:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    db = Database(settings.database_path)
    httpcache.ensure_schema(db)
    sde.ensure_schema(db)
    tokens.ensure_schema(db)
    writes.ensure_schema(db)
    http = httpx.AsyncClient(timeout=15.0)
    sso = SsoClient(settings, http)
    token_store = TokenStore(db, TokenCipher(settings.token_encryption_key.get_secret_value()), sso)
    esi = EsiClient(settings, HttpCache(db), http, token_store)
    sde_data = Sde(db)
    return Services(
        settings=settings,
        db=db,
        http=http,
        esi=esi,
        sde=sde_data,
        sde_sync=SdeSync(settings, db, http),
        sso=sso,
        tokens=token_store,
        names=NameResolver(esi, sde_data),
        writes=WriteGuard(db),
    )
