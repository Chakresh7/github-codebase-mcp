"""Hosted multi-user mode (AUTH_MODE=github_oauth)."""

from __future__ import annotations

import asyncio
import contextlib
import socket
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import fastmcp
import httpx
import pytest
import respx
from fastmcp import Client
from fastmcp.server.auth.auth import AccessToken

from github_mcp.config import ConfigurationError, Settings
from github_mcp.errors import RateLimitError
from github_mcp.server import create_server
from github_mcp.throttle import UserThrottle
from tests.integration.test_server import GITHUB_TOOLS, HYBRID_TOOLS, graphql_router

OAUTH = {
    "AUTH_MODE": "github_oauth",
    "TRANSPORT": "http",
    "GITHUB_TOKEN": "",
    "GITHUB_OAUTH_CLIENT_ID": "Ov23liTESTCLIENT",
    "GITHUB_OAUTH_CLIENT_SECRET": "test-client-secret-0123456789",
    "PUBLIC_BASE_URL": "https://mcp.example.com",
    "OAUTH_JWT_SIGNING_KEY": "jwt-signing-key-for-tests-0123456789",
    "ALLOWED_REPOS": "",
}


@pytest.fixture(autouse=True)
def _fastmcp_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # OAuth proxy state (client registrations, encrypted upstream tokens) goes here.
    monkeypatch.setattr(fastmcp.settings, "home", tmp_path / "fastmcp-home")


class FakeUsers:
    """Stands in for the signed-in user FastMCP's OAuth layer puts on each request."""

    def __init__(self) -> None:
        self.current: AccessToken | None = None

    def login(self, user_id: str, token: str) -> None:
        self.current = AccessToken(
            token=token,
            client_id=user_id,
            scopes=["read:user"],
            expires_at=None,
            subject=user_id,
            claims={"login": f"user{user_id}"},
        )

    def logout(self) -> None:
        self.current = None


@pytest.fixture
def users(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeUsers]:
    fake = FakeUsers()
    monkeypatch.setattr("fastmcp.server.dependencies.get_access_token", lambda: fake.current)
    yield fake


def oauth_settings(make_settings: Callable[..., Settings], **extra: Any) -> Settings:
    return make_settings(**{**OAUTH, **extra})


# ----------------------------------------------------------------------------- config
def test_multi_user_config_rules(make_settings: Callable[..., Settings]) -> None:
    s = oauth_settings(make_settings)
    assert s.multi_user and not s.repo_allowlist_enforced and not s.local_paths_enabled
    assert s.github_oauth_scopes == ["read:user"]
    with pytest.raises(ConfigurationError, match="GITHUB_OAUTH_CLIENT_ID"):
        create_server(oauth_settings(make_settings, GITHUB_OAUTH_CLIENT_ID=""))
    with pytest.raises(ConfigurationError, match="TRANSPORT=http"):
        create_server(oauth_settings(make_settings, TRANSPORT="stdio"))
    with pytest.raises(ConfigurationError, match="shared operator credential"):
        create_server(oauth_settings(make_settings, GITHUB_TOKEN="ghp_" + "x" * 36))
    restricted = oauth_settings(make_settings, ALLOWED_REPOS="octo/*")
    assert restricted.repo_allowlist_enforced  # operator can still restrict


# ----------------------------------------------------------------------------- tools
async def test_hosted_server_hides_local_capabilities(
    make_settings: Callable[..., Settings],
) -> None:
    server = create_server(oauth_settings(make_settings))
    async with Client(server) as c:
        tools = {t.name: t for t in await c.list_tools()}
        assert set(tools) == GITHUB_TOOLS | HYBRID_TOOLS  # no local tools
        for name in HYBRID_TOOLS:
            assert "local_path" not in tools[name].input_schema["properties"]
            assert "or local_path)" not in (tools[name].description or "")
        assert "index_local_repo" not in str(c.instructions or "")
        templates = {t.uri_template for t in await c.list_resource_templates()}
        assert not any(t.startswith("local://") for t in templates)
        bad = await c.call_tool(
            "analyze_dependencies", {"local_path": "/etc"}, raise_on_error=False
        )
        assert bad.is_error


async def test_requires_signed_in_user(
    make_settings: Callable[..., Settings], users: FakeUsers, gh: respx.MockRouter
) -> None:
    async with Client(create_server(oauth_settings(make_settings))) as c:
        result = await c.call_tool(
            "get_repo_overview", {"owner": "octo", "repo": "hello"}, raise_on_error=False
        )
        assert result.is_error
        assert "[authentication_failed]" in result.content[0].text  # type: ignore[union-attr]
    assert not gh.calls


async def test_each_user_uses_own_token_and_cache_is_isolated(
    make_settings: Callable[..., Settings], users: FakeUsers, gh: respx.MockRouter
) -> None:
    route = gh.post("/graphql").mock(side_effect=graphql_router)
    args = {"owner": "octo", "repo": "hello"}
    async with Client(create_server(oauth_settings(make_settings))) as c:
        users.login("1", "gho_alice_token")
        await c.call_tool("get_repo_overview", args)
        users.login("2", "gho_bob_token")
        await c.call_tool("get_repo_overview", args)
        users.login("1", "gho_alice_token")
        await c.call_tool("get_repo_overview", args)  # Alice's own cache entry
    auth_headers = [call.request.headers["authorization"] for call in route.calls]
    assert auth_headers == ["Bearer gho_alice_token", "Bearer gho_bob_token"]


async def test_any_repo_allowed_but_operator_can_restrict(
    make_settings: Callable[..., Settings], users: FakeUsers, gh: respx.MockRouter
) -> None:
    gh.post("/graphql").mock(side_effect=graphql_router)
    users.login("1", "gho_alice_token")
    async with Client(create_server(oauth_settings(make_settings))) as c:
        ok = await c.call_tool("get_repo_overview", {"owner": "someone", "repo": "anything"})
        assert not ok.is_error
    restricted = create_server(oauth_settings(make_settings, ALLOWED_REPOS="octo/*"))
    async with Client(restricted) as c:
        denied = await c.call_tool(
            "get_repo_overview", {"owner": "someone", "repo": "anything"}, raise_on_error=False
        )
        assert "[access_denied]" in denied.content[0].text  # type: ignore[union-attr]


async def test_per_user_throttle(
    make_settings: Callable[..., Settings], users: FakeUsers, gh: respx.MockRouter
) -> None:
    gh.post("/graphql").mock(side_effect=graphql_router)
    args = {"owner": "octo", "repo": "hello"}
    server = create_server(oauth_settings(make_settings, PER_USER_REQUESTS_PER_MINUTE=2))
    async with Client(server) as c:
        users.login("1", "gho_alice_token")
        await c.call_tool("get_repo_overview", args)
        await c.call_tool("get_repo_overview", args)
        third = await c.call_tool("get_repo_overview", args, raise_on_error=False)
        assert "[rate_limited]" in third.content[0].text  # type: ignore[union-attr]
        users.login("2", "gho_bob_token")
        assert not (await c.call_tool("get_repo_overview", args)).is_error


def test_throttle_window() -> None:
    now = [0.0]
    throttle = UserThrottle(2, window=60, clock=lambda: now[0])
    throttle.check("a")
    throttle.check("a")
    with pytest.raises(RateLimitError):
        throttle.check("a")
    throttle.check("b")
    now[0] = 61
    throttle.check("a")  # window slid
    UserThrottle(0).check("anyone")  # disabled


# ----------------------------------------------------------------------------- real HTTP
async def test_http_oauth_discovery_and_rejection(make_settings: Callable[..., Settings]) -> None:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    server = create_server(oauth_settings(make_settings, PUBLIC_BASE_URL=base))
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
    try:
        async with httpx.AsyncClient() as http:
            for _ in range(50):
                try:
                    resp = await http.post(f"{base}/mcp", json={})
                    break
                except httpx.ConnectError:
                    await asyncio.sleep(0.1)
            assert resp.status_code == 401
            assert "resource_metadata" in resp.headers.get("www-authenticate", "")
            meta = (await http.get(f"{base}/.well-known/oauth-authorization-server")).json()
            assert meta["authorization_endpoint"].startswith(base)
            assert "registration_endpoint" in meta  # dynamic client registration for connectors
            forged = await http.post(
                f"{base}/mcp", json={}, headers={"Authorization": "Bearer gho_stolen_or_fake"}
            )
            assert forged.status_code == 401  # raw GitHub tokens are not accepted directly
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task
