"""Konfiguration aus Umgebungsvariablen bzw. `.env` (SPEC §7)."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlparse

from cryptography.fernet import Fernet
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from eve_mcp import __version__

HubKey = Literal["jita", "dodixie", "amarr", "rens", "hek"]
MIN_API_TOKEN_LENGTH = 32


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
    )

    mcp_api_token: SecretStr
    eve_client_id: str
    eve_client_secret: SecretStr
    public_base_url: str
    eve_callback_url: str = ""
    allowed_character_ids: Annotated[list[int], NoDecode] = Field(default_factory=list)
    token_encryption_key: SecretStr
    esi_compatibility_date: str = "2026-11-19"
    esi_user_agent_contact: str
    esi_user_agent_url: str
    data_dir: Path = Path("/data")
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    default_hub: HubKey = "jita"

    esi_base_url: str = "https://esi.evetech.net"
    sde_base_url: str = "https://sde.evetech.net/tranquility/latest"
    sso_base_url: str = "https://login.eveonline.com"
    sde_refresh_hours: int = Field(default=6, ge=1)

    @field_validator("allowed_character_ids", mode="before")
    @classmethod
    def _split_ids(cls, value: object) -> object:
        if value is None:
            return []
        if isinstance(value, str):
            return [int(part) for part in value.replace(";", ",").split(",") if part.strip()]
        if isinstance(value, int):
            return [value]
        return value

    @field_validator("mcp_api_token")
    @classmethod
    def _token_length(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < MIN_API_TOKEN_LENGTH:
            raise ValueError(f"MCP_API_TOKEN muss mindestens {MIN_API_TOKEN_LENGTH} Zeichen lang sein")
        return value

    @field_validator("token_encryption_key")
    @classmethod
    def _fernet_key(cls, value: SecretStr) -> SecretStr:
        try:
            Fernet(value.get_secret_value().encode())
        except (ValueError, TypeError) as exc:
            raise ValueError("TOKEN_ENCRYPTION_KEY ist kein gültiger Fernet-Schlüssel") from exc
        return value

    @field_validator("esi_compatibility_date")
    @classmethod
    def _compat_date(cls, value: str) -> str:
        dt.date.fromisoformat(value)
        return value

    @field_validator("public_base_url", "esi_base_url", "sde_base_url", "sso_base_url")
    @classmethod
    def _strip_slash(cls, value: str) -> str:
        parsed = urlparse(value)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError(f"Ungültige URL: {value!r}")
        return value.rstrip("/")

    @model_validator(mode="after")
    def _default_callback(self) -> Settings:
        if not self.eve_callback_url:
            self.eve_callback_url = f"{self.public_base_url}/auth/callback"
        return self

    @property
    def public_host(self) -> str:
        return urlparse(self.public_base_url).netloc

    @property
    def user_agent(self) -> str:
        return f"eve-mcp/{__version__} ({self.esi_user_agent_contact}; {self.esi_user_agent_url})"

    @property
    def database_path(self) -> Path:
        return self.data_dir / "eve-mcp.sqlite3"

    def secret_values(self) -> list[str]:
        """Alle Werte, die niemals in Logs auftauchen dürfen."""
        return [
            self.mcp_api_token.get_secret_value(),
            self.eve_client_secret.get_secret_value(),
            self.token_encryption_key.get_secret_value(),
        ]


def load_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
