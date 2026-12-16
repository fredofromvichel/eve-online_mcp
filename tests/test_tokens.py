from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from eve_mcp.crypto import TokenCipher
from eve_mcp.db import Database
from eve_mcp.esi import TokenUnavailable
from eve_mcp.sso import SCOPES, InvalidGrant, SsoError, TokenSet
from eve_mcp.tokens import CharacterAuthError, TokenStore, ensure_schema
from tests.conftest import TEST_CHAR_ID, TEST_CHAR_NAME

NOW = 1_800_000_000.0


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> float:
        return self.now


class FakeSso:
    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.refresh_calls: list[str] = []
        self.fail_with: Exception | None = None
        self.counter = 0

    async def refresh(self, refresh_token: str) -> TokenSet:
        self.refresh_calls.append(refresh_token)
        await asyncio.sleep(0)
        if self.fail_with is not None:
            raise self.fail_with
        self.counter += 1
        return make_tokens(self.clock, access=f"access-{self.counter + 1}", refresh=f"rt-{self.counter + 1}")


def make_tokens(
    clock: Clock, *, access: str = "access-1", refresh: str = "rt-1", scopes: tuple[str, ...] = SCOPES
) -> TokenSet:
    return TokenSet(
        access_token=access,
        refresh_token=refresh,
        expires_at=clock() + 1200,
        character_id=TEST_CHAR_ID,
        character_name=TEST_CHAR_NAME,
        scopes=scopes,
    )


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def sso(clock: Clock) -> FakeSso:
    return FakeSso(clock)


@pytest.fixture
def store(tmp_path: Path, clock: Clock, sso: FakeSso) -> TokenStore:
    db = Database(tmp_path / "t.sqlite3")
    ensure_schema(db)
    return TokenStore(db, TokenCipher(Fernet.generate_key().decode()), sso, clock=clock)  # type: ignore[arg-type]


def test_cipher_roundtrip() -> None:
    cipher = TokenCipher(Fernet.generate_key().decode())
    blob = cipher.encrypt("geheim")
    assert b"geheim" not in blob
    assert cipher.decrypt(blob) == "geheim"


def test_refresh_token_stored_encrypted(store: TokenStore, clock: Clock, tmp_path: Path) -> None:
    store.save(make_tokens(clock, refresh="rt-sehr-geheim"))
    raw = (tmp_path / "t.sqlite3").read_bytes()
    assert b"rt-sehr-geheim" not in raw
    stored = store.get(TEST_CHAR_ID)
    assert stored is not None
    assert stored.name == TEST_CHAR_NAME
    assert stored.status == "ok"


async def test_access_token_cached_until_expiry(store: TokenStore, clock: Clock, sso: FakeSso) -> None:
    store.save(make_tokens(clock))
    assert await store.access_token(TEST_CHAR_ID) == "access-1"
    assert sso.refresh_calls == []
    clock.now += 1200 - 61
    assert await store.access_token(TEST_CHAR_ID) == "access-1"
    clock.now += 2  # weniger als 60 s Restlaufzeit
    assert await store.access_token(TEST_CHAR_ID) == "access-2"
    assert sso.refresh_calls == ["rt-1"]


async def test_rotated_refresh_token_saved(store: TokenStore, clock: Clock, sso: FakeSso) -> None:
    store.save(make_tokens(clock))
    clock.now += 2000
    await store.access_token(TEST_CHAR_ID)
    clock.now += 2000
    await store.access_token(TEST_CHAR_ID)
    assert sso.refresh_calls == ["rt-1", "rt-2"]


async def test_after_restart_refresh_from_db(tmp_path: Path, clock: Clock, sso: FakeSso) -> None:
    key = Fernet.generate_key().decode()
    db = Database(tmp_path / "r.sqlite3")
    ensure_schema(db)
    TokenStore(db, TokenCipher(key), sso, clock=clock).save(make_tokens(clock))  # type: ignore[arg-type]
    fresh = TokenStore(db, TokenCipher(key), sso, clock=clock)  # type: ignore[arg-type]
    assert await fresh.access_token(TEST_CHAR_ID) == "access-2"
    assert sso.refresh_calls == ["rt-1"]


async def test_invalid_grant_marks_character_invalid(store: TokenStore, clock: Clock, sso: FakeSso) -> None:
    store.save(make_tokens(clock))
    clock.now += 2000
    sso.fail_with = InvalidGrant("invalid_grant")
    with pytest.raises(CharacterAuthError) as info:
        await store.access_token(TEST_CHAR_ID)
    assert "/auth/login" in str(info.value)
    stored = store.get(TEST_CHAR_ID)
    assert stored is not None
    assert stored.status == "invalid"
    # Ungültiger Charakter: kein weiterer Refresh-Versuch
    with pytest.raises(CharacterAuthError):
        await store.access_token(TEST_CHAR_ID)
    assert len(sso.refresh_calls) == 1


async def test_unknown_character_raises(store: TokenStore) -> None:
    with pytest.raises(CharacterAuthError) as info:
        await store.access_token(TEST_CHAR_ID)
    assert "/auth/login" in str(info.value)


def test_new_login_resets_invalid_status(store: TokenStore, clock: Clock) -> None:
    store.save(make_tokens(clock))
    store.mark_invalid(TEST_CHAR_ID, "invalid_grant")
    store.save(make_tokens(clock))
    stored = store.get(TEST_CHAR_ID)
    assert stored is not None
    assert stored.status == "ok"
    assert stored.last_error is None


def test_missing_scopes(store: TokenStore, clock: Clock) -> None:
    scopes = tuple(s for s in SCOPES if s != "esi-wallet.read_character_wallet.v1")
    store.save(make_tokens(clock, scopes=scopes))
    assert store.missing_scopes(TEST_CHAR_ID) == ["esi-wallet.read_character_wallet.v1"]


async def test_concurrent_access_refreshes_once(store: TokenStore, clock: Clock, sso: FakeSso) -> None:
    store.save(make_tokens(clock))
    clock.now += 2000
    results = await asyncio.gather(*(store.access_token(TEST_CHAR_ID) for _ in range(5)))
    assert set(results) == {"access-2"}
    assert len(sso.refresh_calls) == 1


def test_list_characters(store: TokenStore, clock: Clock) -> None:
    store.save(make_tokens(clock))
    assert [c.character_id for c in store.list_characters()] == [TEST_CHAR_ID]


async def test_sso_outage_is_temporary_not_invalid(store: TokenStore, clock: Clock, sso: FakeSso) -> None:
    store.save(make_tokens(clock))
    clock.now += 1200
    sso.fail_with = SsoError("EVE-SSO ist nicht erreichbar")
    with pytest.raises(TokenUnavailable, match="EVE-SSO"):
        await store.access_token(TEST_CHAR_ID)
    stored = store.get(TEST_CHAR_ID)
    assert stored is not None
    assert stored.status == "ok"
