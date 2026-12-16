from __future__ import annotations

import pytest
from pydantic import ValidationError

from eve_mcp.config import Settings


def make(**_: object) -> Settings:
    return Settings(_env_file=None)  # type: ignore[call-arg]


def test_allowed_ids_parsed_from_csv(base_env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALLOWED_CHARACTER_IDS", "2100000001, 2100000002")
    assert make().allowed_character_ids == [2100000001, 2100000002]


def test_empty_allowed_ids_is_empty_list(base_env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALLOWED_CHARACTER_IDS", "")
    assert make().allowed_character_ids == []


def test_callback_defaults_to_public_base_url(
    base_env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://eve-mcp.example.com/")
    s = make()
    assert s.public_base_url == "https://eve-mcp.example.com"
    assert s.eve_callback_url == "https://eve-mcp.example.com/auth/callback"
    assert s.public_host == "eve-mcp.example.com"


def test_short_api_token_rejected(base_env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCP_API_TOKEN", "kurz")
    with pytest.raises(ValidationError):
        make()


def test_invalid_fernet_key_rejected(base_env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", "kein-gueltiger-schluessel")
    with pytest.raises(ValidationError):
        make()


def test_invalid_compat_date_rejected(base_env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ESI_COMPATIBILITY_DATE", "2026-13-01")
    with pytest.raises(ValidationError):
        make()


def test_empty_env_uses_default_compat_date(
    base_env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ESI_COMPATIBILITY_DATE", "")
    assert make().esi_compatibility_date == "2026-11-19"


def test_invalid_hub_rejected(base_env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEFAULT_HUB", "perimeter")
    with pytest.raises(ValidationError):
        make()


def test_user_agent(base_env: dict[str, str]) -> None:
    assert make().user_agent == "eve-mcp/0.1.0 (ops@example.com; https://github.com/example/eve-mcp)"


def test_secret_values_lists_all_secrets(base_env: dict[str, str]) -> None:
    secrets = make().secret_values()
    assert base_env["MCP_API_TOKEN"] in secrets
    assert "test-client-secret" in secrets
    assert base_env["TOKEN_ENCRYPTION_KEY"] in secrets
