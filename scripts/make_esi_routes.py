"""Erzeugt src/eve_mcp/data/esi_routes.json aus der ESI-OpenAPI-Beschreibung (Dev-Werkzeug).

Aufruf: uv run python scripts/make_esi_routes.py [pfad/zu/openapi.json]
Ohne Argument wird die Beschreibung für das konfigurierte Compatibility-Date geladen.
Enthält nur lesende GET-Routen samt benötigtem Scope (oder null für öffentliche Routen).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx

COMPATIBILITY_DATE = "2026-11-19"
TARGET = Path(__file__).resolve().parents[1] / "src" / "eve_mcp" / "data" / "esi_routes.json"


def load(argv: list[str]) -> dict[str, object]:
    if len(argv) > 1:
        data: dict[str, object] = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
        return data
    response = httpx.get(
        "https://esi.evetech.net/meta/openapi.json",
        params={"compatibility_date": COMPATIBILITY_DATE},
        headers={"X-Compatibility-Date": COMPATIBILITY_DATE},
        timeout=30,
    )
    response.raise_for_status()
    result: dict[str, object] = response.json()
    return result


def main() -> None:
    spec = load(sys.argv)
    routes = []
    paths = spec.get("paths", {})
    if not isinstance(paths, dict):
        raise SystemExit("OpenAPI-Spec ohne paths")
    for path, operations in sorted(paths.items()):
        operation = operations.get("get")
        if not isinstance(operation, dict):
            continue
        scopes = sorted({s for sec in operation.get("security") or [] for v in sec.values() for s in v})
        routes.append(
            {
                "path": path,
                "scope": scopes[0] if scopes else None,
                "summary": str(operation.get("summary") or "").strip(),
                "paged": any(
                    p.get("name") == "page" for p in operation.get("parameters", []) if isinstance(p, dict)
                ),
            }
        )
    payload = {"compatibility_date": COMPATIBILITY_DATE, "routes": routes}
    TARGET.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"{len(routes)} GET-Routen nach {TARGET} geschrieben")


if __name__ == "__main__":
    main()
