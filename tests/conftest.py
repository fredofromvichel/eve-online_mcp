"""Gemeinsame Test-Fixtures.

Alle Werte sind erfunden: keine echten Domains, Character-IDs, Namen oder Secrets.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from eve_mcp.config import Settings

TEST_TOKEN = "t" * 48
TEST_CHAR_ID = 2100000001
TEST_CHAR_NAME = "Testpilot Eins"
TEST_CHAR2_ID = 2100000002
TEST_CHAR2_NAME = "Testpilot Zwei"
FOREIGN_CHAR_ID = 2100000099
FOREIGN_CHAR_NAME = "Fremder Pilot"

BASE_ENV = {
    "MCP_API_TOKEN": TEST_TOKEN,
    "EVE_CLIENT_ID": "test-client-id",
    "EVE_CLIENT_SECRET": "test-client-secret",
    "PUBLIC_BASE_URL": "https://eve-mcp.example.com",
    "ALLOWED_CHARACTER_IDS": f"{TEST_CHAR_ID},{TEST_CHAR2_ID}",
    "ESI_USER_AGENT_CONTACT": "ops@example.com",
    "ESI_USER_AGENT_URL": "https://github.com/example/eve-mcp",
}


@pytest.fixture
def base_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, str]:
    env = dict(BASE_ENV)
    env["TOKEN_ENCRYPTION_KEY"] = Fernet.generate_key().decode()
    env["DATA_DIR"] = str(tmp_path)
    for key in list(Settings.model_fields):
        monkeypatch.delenv(key.upper(), raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return env


@pytest.fixture
def settings(base_env: dict[str, str]) -> Settings:
    return Settings(_env_file=None)  # type: ignore[call-arg]
