from __future__ import annotations

import logging

import pytest

from eve_mcp.logsetup import RedactingFilter, anonymize_ip


def test_anonymize_ipv4() -> None:
    assert anonymize_ip("203.0.113.57") == "203.0.113.0"


def test_anonymize_ipv6() -> None:
    assert anonymize_ip("2001:db8:abcd:12:1::5") == "2001:db8:abcd::"


@pytest.mark.parametrize("value", [None, "", "x", "999.1.1.1"])
def test_anonymize_invalid(value: str | None) -> None:
    assert anonymize_ip(value) == "unknown"


def test_redacting_filter_masks_secrets_and_bearer() -> None:
    record = logging.LogRecord(
        name="t",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="secret=%s header=%s",
        args=("geheim123", "Authorization: Bearer abc.def"),
        exc_info=None,
    )
    assert RedactingFilter(["geheim123"]).filter(record) is True
    text = record.getMessage()
    assert "geheim123" not in text
    assert "abc.def" not in text
    assert "[REDACTED]" in text


def test_redacting_filter_ignores_empty_secrets() -> None:
    record = logging.LogRecord("t", logging.INFO, __file__, 1, "hallo", None, None)
    RedactingFilter(["", "x" * 0]).filter(record)
    assert record.getMessage() == "hallo"
