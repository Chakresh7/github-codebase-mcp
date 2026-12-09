from __future__ import annotations

import asyncio
import contextlib
import json
import socket
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from fastmcp import Client

from github_mcp.config import Settings
from github_mcp.server import create_server

AUTH = "s3cret-token-for-tests-0123456789"


async def test_local_summary_resource(
    make_settings: Callable[..., Settings], sample_repo: Path
) -> None:
    server = create_server(make_settings(GITHUB_TOKEN="", LOCAL_ONLY=True))
    uri = f"local://{sample_repo.resolve().as_posix().lstrip('/')}/summary"
    async with Client(server) as c:
        data = json.loads((await c.read_resource(uri))[0].text)  # type: ignore[union-attr]
        assert data["dependencies"]["ecosystems"] == ["npm", "python"]
        assert data["structure"]["has_tests"] is True
        with pytest.raises(Exception, match=r"access_denied|invalid_input"):
            await c.read_resource("local://definitely/not/allowed/summary")


async def test_http_transport_requires_bearer(make_settings: Callable[..., Settings]) -> None:
    settings = make_settings(
        GITHUB_TOKEN="", LOCAL_ONLY=True, TRANSPORT="http", MCP_AUTH_TOKEN=AUTH
    )
    server = create_server(settings)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    task = asyncio.create_task(
        server.run_http_async(
            show_banner=False,
            host="127.0.0.1",
            port=port,
            path="/mcp",
            sockets=[sock],
            log_level="warning",
        )
    )
    url = f"http://127.0.0.1:{port}/mcp"
    try:
        async with httpx.AsyncClient() as raw:
            for _ in range(50):
                try:
                    resp = await raw.post(url, json={})
                    break
                except httpx.ConnectError:
                    await asyncio.sleep(0.1)
            assert resp.status_code == 401
            bad = await raw.post(url, json={}, headers={"Authorization": "Bearer wrong-token"})
            assert bad.status_code == 401
        async with Client(url, auth=AUTH) as client:
            names = {t.name for t in await client.list_tools()}
            assert "search_local_code" in names
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task


def test_platform_port_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PORT", "10000")
    assert Settings(_env_file=None, LOCAL_ONLY=True).http_port == 10000  # type: ignore[call-arg]
    monkeypatch.setenv("HTTP_PORT", "9000")
    assert Settings(_env_file=None, LOCAL_ONLY=True).http_port == 9000  # type: ignore[call-arg]


async def test_health_endpoint_is_public(make_settings: Callable[..., Settings]) -> None:
    settings = make_settings(
        GITHUB_TOKEN="", LOCAL_ONLY=True, TRANSPORT="http", MCP_AUTH_TOKEN=AUTH
    )
    app = create_server(settings).http_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/health")
    assert resp.status_code == 200 and resp.json()["status"] == "ok"
