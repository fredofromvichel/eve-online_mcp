from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import Any

import pytest
from starlette.testclient import TestClient

from eve_mcp.app import create_app
from eve_mcp.config import Settings
from eve_mcp.services import build_services
from tests.conftest import TEST_TOKEN

BASE_URL = "https://eve-mcp.example.com"
MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    "MCP-Protocol-Version": "2025-06-18",
}


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    services = build_services(settings)
    app = create_app(settings, services, background_tasks=False)
    with TestClient(app, base_url=BASE_URL) as test_client:
        yield test_client


def rpc(client: TestClient, method: str, params: dict[str, Any], *, token: str | None = TEST_TOKEN) -> Any:
    headers = dict(MCP_HEADERS)
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    return client.post(
        "/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    )


INIT = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}


def test_mcp_without_bearer_401(client: TestClient) -> None:
    response = rpc(client, "initialize", INIT, token=None)
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"].startswith("Bearer")


def test_mcp_with_wrong_bearer_401(client: TestClient) -> None:
    response = rpc(client, "initialize", INIT, token="x" * 48)
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"].startswith("Bearer")


def test_mcp_subpath_also_protected(client: TestClient) -> None:
    assert client.post("/mcp/", headers=MCP_HEADERS, json={}).status_code == 401


def test_basic_auth_scheme_rejected(client: TestClient) -> None:
    headers = {**MCP_HEADERS, "Authorization": f"Basic {TEST_TOKEN}"}
    assert client.post("/mcp", headers=headers, json={}).status_code == 401


def test_mcp_initialize_and_list_tools_with_bearer(client: TestClient) -> None:
    init = rpc(client, "initialize", INIT)
    assert init.status_code == 200
    assert init.json()["result"]["serverInfo"]["name"] == "eve-mcp"
    listed = rpc(client, "tools/list", {})
    assert listed.status_code == 200
    assert "tools" in listed.json()["result"]


def test_foreign_host_rejected(client: TestClient) -> None:
    headers = {**MCP_HEADERS, "Authorization": f"Bearer {TEST_TOKEN}", "Host": "evil.example.net"}
    response = client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert response.status_code in (400, 421)


def test_healthz_no_auth_no_details(client: TestClient) -> None:
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_unknown_path_404(client: TestClient) -> None:
    assert client.get("/irgendwas").status_code == 404


def test_logs_contain_no_token_and_no_full_ip(client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    client.get("/healthz", headers={"X-Real-IP": "203.0.113.57"})
    rpc(client, "initialize", INIT)
    client.post("/mcp", headers={**MCP_HEADERS, "X-Forwarded-For": "198.51.100.23, 10.0.0.1"}, json={})
    text = caplog.text
    assert "203.0.113.0" in text
    assert "198.51.100.0" in text
    assert "203.0.113.57" not in text
    assert "198.51.100.23" not in text
    assert TEST_TOKEN not in text
