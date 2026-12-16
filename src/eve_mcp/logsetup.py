"""Logging ohne Secrets und mit gekürzten IP-Adressen (SPEC §6)."""

from __future__ import annotations

import ipaddress
import logging
import re
from collections.abc import Iterable

from eve_mcp.config import Settings

REDACTED = "[REDACTED]"
_BEARER_RE = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]+")
_MIN_SECRET_LENGTH = 6


def anonymize_ip(ip: str | None) -> str:
    """IPv4: letztes Oktett auf 0. IPv6: auf /48-Präfix gekürzt."""
    if not ip:
        return "unknown"
    try:
        addr = ipaddress.ip_address(ip.strip())
    except ValueError:
        return "unknown"
    if isinstance(addr, ipaddress.IPv4Address):
        return str(ipaddress.ip_network(f"{addr}/24", strict=False).network_address)
    if addr.ipv4_mapped is not None:
        return anonymize_ip(str(addr.ipv4_mapped))
    return str(ipaddress.ip_network(f"{addr}/48", strict=False).network_address)


class RedactingFilter(logging.Filter):
    """Ersetzt bekannte Secrets und Bearer-/Basic-Credentials in Logzeilen."""

    def __init__(self, secrets: Iterable[str]) -> None:
        super().__init__()
        self._secrets = sorted(
            {s for s in secrets if s and len(s) >= _MIN_SECRET_LENGTH}, key=len, reverse=True
        )

    def _clean(self, text: str) -> str:
        for secret in self._secrets:
            text = text.replace(secret, REDACTED)
        return _BEARER_RE.sub(lambda m: f"{m.group(1)} {REDACTED}", text)

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        cleaned = self._clean(message)
        if record.exc_info:
            formatted = logging.Formatter().formatException(record.exc_info)
            cleaned = f"{cleaned}\n{self._clean(formatted)}"
            record.exc_info = None
            record.exc_text = None
        record.msg = cleaned
        record.args = None
        return True


def setup_logging(settings: Settings) -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.addFilter(RedactingFilter(settings.secret_values()))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(settings.log_level)
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    logging.getLogger("uvicorn.access").disabled = True
