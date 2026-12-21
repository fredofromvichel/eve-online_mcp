"""ESI-Client: Pflicht-Header, Cache, Paginierung, Rate-/Error-Limits, Retries (SPEC §4.3)."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import random
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, Protocol

import httpx

from eve_mcp.config import Settings
from eve_mcp.httpcache import CacheEntry, HttpCache, expiry_from_headers

log = logging.getLogger(__name__)

MAX_RETRIES = 2
ERROR_LIMIT_THRESHOLD = 10
DEFAULT_LIMIT_WAIT = 60.0
POST_CACHE_SECONDS: dict[str, int] = {"/universe/names": 86_400, "/universe/ids": 86_400}

Clock = Callable[[], float]
Sleep = Callable[[float], Awaitable[None]]


class TokenUnavailable(Exception):
    """Access-Token gerade nicht erneuerbar (z. B. EVE-SSO gestört); vorübergehend."""


class TokenProvider(Protocol):
    async def access_token(self, character_id: int) -> str:
        """Liefert ein gültiges Access-Token; wirft `TokenUnavailable` bei vorübergehenden Störungen."""
        ...


class EsiError(Exception):
    """Fehler beim Zugriff auf ESI. `transient` = vorübergehend (Cache darf aushelfen)."""

    def __init__(self, status: int | None, message: str, *, transient: bool = False) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.transient = transient


class EsiForbidden(EsiError):
    pass


class EsiNotFound(EsiError):
    pass


@dataclass(frozen=True)
class EsiResult:
    data: Any
    as_of: datetime
    cached_until: datetime | None
    stale: bool = False
    partial: bool = False
    pages: int = 1


def _ts(value: float) -> datetime:
    return datetime.fromtimestamp(value, UTC)


def _float_header(headers: Mapping[str, str], name: str) -> float | None:
    raw = headers.get(name)
    if raw is None:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


class EsiClient:
    def __init__(
        self,
        settings: Settings,
        cache: HttpCache,
        http: httpx.AsyncClient,
        tokens: TokenProvider | None,
        *,
        clock: Clock = time.time,
        sleep: Sleep = asyncio.sleep,
        max_wait_seconds: float = 8.0,
    ) -> None:
        self._settings = settings
        self._cache = cache
        self._http = http
        self._tokens = tokens
        self._clock = clock
        self._sleep = sleep
        self._max_wait = max_wait_seconds
        self._pause_until = 0.0

    # ------------------------------------------------------------------ public API

    async def get(
        self,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        character_id: int | None = None,
    ) -> EsiResult:
        key = self._key("GET", path, params, character_id)
        entry = self._cache.get(key)
        if entry is not None and self._clock() < entry.expires_at:
            return self._result(entry)
        extra = {"If-None-Match": entry.etag} if entry is not None and entry.etag else {}
        try:
            response = await self._send("GET", path, params=params, character_id=character_id, extra=extra)
        except EsiError as exc:
            if exc.transient and entry is not None:
                log.warning("ESI %s nicht verfügbar (%s), liefere Cache", path, exc.status)
                return self._result(entry, stale=True)
            raise
        now = self._clock()
        expires_at = expiry_from_headers(response.headers, now)
        if response.status_code == 304 and entry is not None:
            entry = replace(
                entry,
                etag=response.headers.get("ETag", entry.etag),
                expires_at=expires_at,
                fetched_at=now,
            )
        else:
            pages = int(_float_header(response.headers, "X-Pages") or 1)
            entry = CacheEntry(
                body=response.content,
                etag=response.headers.get("ETag"),
                expires_at=expires_at,
                fetched_at=now,
                pages=pages,
            )
        self._cache.put(key, entry)
        return self._result(entry)

    async def get_paged(
        self,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        character_id: int | None = None,
        budget_seconds: float = 8.0,
    ) -> EsiResult:
        """Alle Seiten (`X-Pages`) holen; bei Budget-Überschreitung Teilergebnis."""
        start = self._clock()
        base = dict(params or {})
        first = await self.get(path, params={**base, "page": 1}, character_id=character_id)
        results = [first]
        partial = False
        for page in range(2, first.pages + 1):
            if self._clock() - start > budget_seconds:
                partial = True
                break
            results.append(await self.get(path, params={**base, "page": page}, character_id=character_id))
        data: list[Any] = []
        for result in results:
            data.extend(result.data or [])
        cached_until = [r.cached_until for r in results if r.cached_until is not None]
        return EsiResult(
            data=data,
            as_of=min(r.as_of for r in results),
            cached_until=min(cached_until) if cached_until else None,
            stale=any(r.stale for r in results),
            partial=partial,
            pages=first.pages,
        )

    async def post(self, path: str, payload: Any, *, character_id: int | None = None) -> EsiResult:
        cache_seconds = POST_CACHE_SECONDS.get(path)
        key = self._key("POST", path, {"body": json.dumps(payload, sort_keys=True)}, character_id)
        entry = self._cache.get(key) if cache_seconds else None
        if entry is not None and self._clock() < entry.expires_at:
            return self._result(entry)
        try:
            response = await self._send("POST", path, json_body=payload, character_id=character_id)
        except EsiError as exc:
            if exc.transient and entry is not None:
                return self._result(entry, stale=True)
            raise
        now = self._clock()
        expires_at = now + cache_seconds if cache_seconds else expiry_from_headers(response.headers, now)
        new_entry = CacheEntry(response.content, None, expires_at, now, 1)
        if cache_seconds:
            self._cache.put(key, new_entry)
        return self._result(new_entry)

    async def post_action(self, path: str, *, params: Mapping[str, Any], character_id: int) -> None:
        """Einmalige Aktion im Spiel (z. B. Wegpunkt setzen): kein Cache, Antwort ohne Inhalt."""
        await self.write("POST", path, params=params, character_id=character_id)

    async def write(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json_body: Any = None,
        character_id: int,
    ) -> Any:
        """Schreibende Aktion (POST/DELETE): ohne Cache und ohne automatische Wiederholung, damit
        nichts doppelt angelegt wird. Liefert den JSON-Inhalt der Antwort oder None."""
        response = await self._send(
            method, path, params=params, json_body=json_body, character_id=character_id, retry=False
        )
        return response.json() if response.content else None

    # ------------------------------------------------------------------ internals

    def _key(self, method: str, path: str, params: Mapping[str, Any] | None, character_id: int | None) -> str:
        items = "&".join(f"{k}={v}" for k, v in sorted((params or {}).items()))
        return f"{character_id or 0}|{method}|{self._settings.esi_base_url}{path}|{items}"

    def _result(self, entry: CacheEntry, *, stale: bool = False) -> EsiResult:
        data = json.loads(entry.body) if entry.body else None
        return EsiResult(
            data=data,
            as_of=_ts(entry.fetched_at),
            cached_until=_ts(entry.expires_at),
            stale=stale,
            pages=entry.pages,
        )

    async def _headers(self, character_id: int | None) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "Accept-Language": "en",
            "User-Agent": self._settings.user_agent,
            "X-Compatibility-Date": self._settings.esi_compatibility_date,
        }
        if character_id is not None:
            if self._tokens is None:
                raise EsiError(None, "Kein Token-Speicher verfügbar")
            try:
                token = await self._tokens.access_token(character_id)
            except TokenUnavailable as exc:
                raise EsiError(None, str(exc), transient=True) from exc
            headers["Authorization"] = f"Bearer {token}"
        return headers

    async def _respect_pause(self) -> None:
        wait = self._pause_until - self._clock()
        if wait <= 0:
            return
        if wait > self._max_wait:
            raise EsiError(
                420,
                f"ESI-Fehlerlimit fast erreicht, bitte in {math.ceil(wait)} s erneut versuchen",
                transient=True,
            )
        await self._sleep(wait)

    def _track_error_limit(self, headers: Mapping[str, str]) -> None:
        remain = _float_header(headers, "X-ESI-Error-Limit-Remain")
        reset = _float_header(headers, "X-ESI-Error-Limit-Reset")
        if remain is not None and reset is not None and remain < ERROR_LIMIT_THRESHOLD:
            self._pause_until = max(self._pause_until, self._clock() + reset)

    async def _send(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json_body: Any = None,
        character_id: int | None = None,
        extra: Mapping[str, str] | None = None,
        retry: bool = True,
    ) -> httpx.Response:
        url = f"{self._settings.esi_base_url}{path}"
        retries_left = MAX_RETRIES if retry else 0
        limit_waits_left = 1
        while True:
            await self._respect_pause()
            headers = {**await self._headers(character_id), **(extra or {})}
            try:
                response = await self._http.request(
                    method, url, params=dict(params or {}), json=json_body, headers=headers, timeout=10.0
                )
            except httpx.TransportError as exc:
                if retries_left:
                    retries_left -= 1
                    await self._sleep(random.uniform(0.2, 0.8))  # noqa: S311 - Jitter, keine Kryptografie
                    continue
                raise EsiError(None, "ESI ist nicht erreichbar", transient=True) from exc

            self._track_error_limit(response.headers)
            status = response.status_code
            if 200 <= status < 300 or status == 304:
                return response
            if status in (420, 429):
                if status == 420:
                    wait = _float_header(response.headers, "X-ESI-Error-Limit-Reset")
                else:
                    wait = _float_header(response.headers, "Retry-After")
                wait = DEFAULT_LIMIT_WAIT if wait is None else wait
                if limit_waits_left and wait <= self._max_wait:
                    limit_waits_left -= 1
                    await self._sleep(wait)
                    continue
                raise EsiError(status, "ESI-Limit erreicht, bitte später erneut versuchen", transient=True)
            if status >= 500:
                if retries_left:
                    retries_left -= 1
                    await self._sleep(random.uniform(0.2, 0.8))  # noqa: S311 - Jitter, keine Kryptografie
                    continue
                raise EsiError(
                    status, f"ESI antwortet mit Fehler {status} (evtl. Downtime 11:00 UTC)", transient=True
                )
            message = _error_message(response)
            if status == 403:
                raise EsiForbidden(status, message)
            if status == 404:
                raise EsiNotFound(status, message)
            raise EsiError(status, message)


def _error_message(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return f"ESI-Fehler {response.status_code}"
    if isinstance(body, dict) and isinstance(body.get("error"), str):
        return f"ESI-Fehler {response.status_code}: {body['error']}"
    return f"ESI-Fehler {response.status_code}"
