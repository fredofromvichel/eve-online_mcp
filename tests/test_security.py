from __future__ import annotations

import pytest

from eve_mcp.hubs import HUBS
from eve_mcp.security import display_security, security_class


@pytest.mark.parametrize(
    ("raw", "shown"),
    [(0.945913, 0.9), (0.45, 0.5), (0.04, 0.1), (0.0, 0.0), (-0.123, -0.1), (1.0, 1.0), (0.05, 0.1)],
)
def test_display_security(raw: float, shown: float) -> None:
    assert display_security(raw) == shown


@pytest.mark.parametrize(
    ("raw", "klass"),
    [
        (0.45, "highsec"),
        (0.5, "highsec"),
        (0.44, "lowsec"),
        (0.04, "lowsec"),
        (0.0, "nullsec"),
        (-0.1, "nullsec"),
    ],
)
def test_security_class(raw: float, klass: str) -> None:
    assert security_class(raw) == klass


def test_hubs() -> None:
    assert set(HUBS) == {"jita", "amarr", "dodixie", "rens", "hek"}
    jita = HUBS["jita"]
    assert (jita.station_id, jita.system_id, jita.region_id) == (60003760, 30000142, 10000002)
    assert (HUBS["amarr"].station_id, HUBS["amarr"].region_id) == (60008494, 10000043)
    assert (HUBS["dodixie"].station_id, HUBS["dodixie"].system_id) == (60011866, 30002659)
    assert (HUBS["rens"].station_id, HUBS["rens"].region_id) == (60004588, 10000030)
    assert (HUBS["hek"].station_id, HUBS["hek"].system_id) == (60005686, 30002053)
