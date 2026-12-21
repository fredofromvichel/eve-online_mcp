"""Gemeinsame Bausteine aller Tools: Antwort-Hülle, Charakterauswahl, Fehlerbehandlung."""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Annotated, Any

from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from eve_mcp.esi import EsiError, EsiForbidden, EsiNotFound, EsiResult
from eve_mcp.sde import SdeNotReady
from eve_mcp.services import Services
from eve_mcp.tokens import LOGIN_HINT, CharacterAuthError, StoredCharacter
from eve_mcp.writes import WRITE_LIMIT_PER_MINUTE, WriteRateLimited

log = logging.getLogger(__name__)

TOOL_ANNOTATIONS = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=True)
TOOL_BUDGET_SECONDS = 9.0
DEFAULT_LIMIT = 50

CharacterArg = Annotated[
    str | None,
    Field(description="Name oder Character-ID; leer = erster freigegebener Charakter"),
]
LimitArg = Annotated[int, Field(ge=1, le=500, description="Maximale Anzahl Einträge (Standard 50)")]

HINT_STALE = "ESI war nicht erreichbar: Teile der Antwort stammen aus dem Cache und können veraltet sein."
HINT_PARTIAL = "Zeitlimit erreicht: nicht alle Seiten konnten geladen werden, Antwort ist unvollständig."


def iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def envelope(data: dict[str, Any], *results: EsiResult, hints: list[str] | None = None) -> dict[str, Any]:
    """Ergänzt `as_of`, `cached_until` (frühestes Ablaufdatum) und Hinweise auf Cache/Teilantworten."""
    now = datetime.now(UTC)
    expiries = [r.cached_until for r in results if r.cached_until is not None]
    out = dict(data)
    out["as_of"] = iso(now)
    out["cached_until"] = iso(min(expiries) if expiries else now)
    all_hints = list(hints or [])
    if any(r.stale for r in results):
        out["stale"] = True
        all_hints.append(HINT_STALE)
    if any(r.partial for r in results):
        out["partial"] = True
        all_hints.append(HINT_PARTIAL)
    if all_hints:
        out["hinweise"] = all_hints
    return out


async def resolve_character(
    services: Services, character: str | None, scopes: tuple[str, ...] = ()
) -> StoredCharacter:
    allowed = services.settings.allowed_character_ids
    if not allowed:
        raise ToolError(
            "Kein Charakter freigegeben: ALLOWED_CHARACTER_IDS in der .env ist leer "
            "(Einrichtung siehe README, Schritt 7)."
        )
    text = (character or "").strip()
    if not text:
        character_id = allowed[0]
    elif text.isdigit():
        character_id = int(text)
        if character_id not in allowed:
            raise ToolError(f"Charakter {character_id} ist nicht freigegeben (ALLOWED_CHARACTER_IDS).")
    else:
        stored = [c for c in services.tokens.list_characters() if c.character_id in allowed]
        match = next((c for c in stored if c.name.casefold() == text.casefold()), None)
        if match is None:
            known = ", ".join(c.name for c in stored) or "keine"
            raise ToolError(f"Unbekannter Charakter „{text}“. Angemeldete Charaktere: {known}.")
        character_id = match.character_id
    found = services.tokens.get(character_id)
    if found is None:
        raise ToolError(f"Charakter {character_id} ist nicht angemeldet – {LOGIN_HINT}.")
    if found.status != "ok":
        raise ToolError(f"Login für {found.name} ist ungültig – {LOGIN_HINT}.")
    lacking = [s for s in scopes if s not in found.scopes]
    if lacking:
        raise coded_error(
            "missing_scope",
            f"{found.name} hat das Recht {', '.join(lacking)} nicht erteilt. In der EVE-Anwendung "
            f"(developers.eveonline.com) freigeben, dann {LOGIN_HINT}. Übersicht: Tool get_capabilities.",
        )
    return found


def coded_error(code: str, message: str) -> ToolError:
    """Tool-Fehler mit maschinenlesbarem Code vorne, z. B. `missing_scope: …`."""
    return ToolError(f"{code}: {message}")


HINT_CLIENT_ONLINE = (
    "Der Charakter muss im Spiel eingeloggt sein, sonst passiert nichts (ESI meldet trotzdem Erfolg)."
)


async def perform_write[T](
    services: Services, char: StoredCharacter, tool: str, target: str, action: Callable[[], Awaitable[T]]
) -> T:
    """Rate-Limit je Charakter und Audit-Log (ohne Tokens) für jede Aktion, die ins Spiel wirkt."""
    try:
        services.writes.acquire(char.character_id)
    except WriteRateLimited as exc:
        log.warning(
            "Schreibaktion %s abgelehnt (Limit): Charakter %d, Ziel %s", tool, char.character_id, target
        )
        raise coded_error(
            "rate_limited",
            f"Höchstens {WRITE_LIMIT_PER_MINUTE} Schreibaktionen pro Minute je Charakter; "
            f"in {exc.retry_after:.0f} s erneut versuchen.",
        ) from exc
    try:
        result = await action()
    except Exception:
        log.warning("Schreibaktion %s fehlgeschlagen: Charakter %d, Ziel %s", tool, char.character_id, target)
        raise
    log.info("Schreibaktion %s: Charakter %d (%s), Ziel %s", tool, char.character_id, char.name, target)
    return result


def tool_guard[**P, R](fn: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
    """Zeitbudget und Übersetzung interner Fehler in verständliche Tool-Fehler."""

    @functools.wraps(fn)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            async with asyncio.timeout(TOOL_BUDGET_SECONDS):
                return await fn(*args, **kwargs)
        except ToolError:
            raise
        except TimeoutError as exc:
            raise ToolError(
                "Zeitlimit überschritten: ESI antwortet zu langsam, bitte in Kürze erneut versuchen."
            ) from exc
        except SdeNotReady as exc:
            raise ToolError(str(exc)) from exc
        except CharacterAuthError as exc:
            raise ToolError(str(exc)) from exc
        except EsiForbidden as exc:
            if "role" in exc.message.lower():
                raise ToolError(
                    "Kein Zugriff: dem Charakter fehlt die nötige Corporation-Rolle "
                    f"(ESI 403: {exc.message})."
                ) from exc
            raise ToolError(
                f"Kein Zugriff (ESI 403: {exc.message}). Fehlt ein Scope? "
                f"Siehe /auth/status, ggf. {LOGIN_HINT}."
            ) from exc
        except EsiNotFound as exc:
            raise ToolError(f"Nicht gefunden (ESI 404: {exc.message}).") from exc
        except EsiError as exc:
            raise ToolError(f"ESI-Fehler: {exc.message}") from exc
        except Exception as exc:
            log.exception("Unerwarteter Fehler im Tool %s", fn.__name__)
            raise ToolError(
                "Interner Fehler im Tool (Details im Server-Log). Bitte später erneut versuchen."
            ) from exc

    return wrapper


def esi_hint(label: str, exc: BaseException) -> str:
    if isinstance(exc, EsiForbidden):
        return f"{label}: kein Zugriff (Scope fehlt? siehe /auth/status)."
    if isinstance(exc, EsiError):
        return f"{label}: nicht verfügbar ({exc.message})."
    return f"{label}: nicht verfügbar."
