from __future__ import annotations

import logging
import time
from datetime import UTC, datetime, timedelta

import httpx
import jwt
import pytest
import respx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from github_mcp.auth import AppTokenProvider, PatTokenProvider, detect_token_kind
from github_mcp.errors import (
    AuthenticationError,
    InvalidInputError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
    UpstreamError,
)
from github_mcp.github_client import GitHubClient
from tests.conftest import API, TOKEN


def make_client(http: httpx.AsyncClient, **kw: object) -> GitHubClient:
    client = GitHubClient(
        api_url=API,
        graphql_url=f"{API}/graphql",
        token_provider=PatTokenProvider(TOKEN, http, API),
        http=http,
        max_retries=2,
        max_retry_wait=5,
        **kw,  # type: ignore[arg-type]
    )

    async def no_sleep(_: float) -> None:
        return None

    client._sleep = no_sleep  # type: ignore[assignment]
    return client


@pytest.fixture
async def http() -> httpx.AsyncClient:
    async with httpx.AsyncClient() as client:
        yield client  # type: ignore[misc]


# ----------------------------------------------------------------------------- tokens
@pytest.mark.parametrize(
    ("token", "kind"),
    [
        ("github_pat_abc", "fine_grained_pat"),
        ("ghp_abc", "classic_pat"),
        ("gho_abc", "oauth"),
        ("ghs_abc", "app_installation"),
        ("a" * 40, "classic_pat"),
        ("weird", "unknown"),
    ],
)
def test_detect_token_kind(token: str, kind: str) -> None:
    assert detect_token_kind(token) == kind


async def test_pat_validate_ok_and_warns_on_broad_scopes(
    gh: respx.MockRouter, http: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    gh.get("/rate_limit").respond(
        200,
        json={"resources": {"core": {"limit": 5000, "remaining": 4999}}},
        headers={"x-oauth-scopes": "repo, read:org"},
    )
    provider = PatTokenProvider("ghp_" + "x" * 36, http, API)
    with caplog.at_level(logging.WARNING, logger="github_mcp.auth"):
        info = await provider.validate()
    assert info["kind"] == "classic_pat"
    assert provider.scopes == ["repo", "read:org"]
    assert "broad scopes" in caplog.text
    assert "x" * 36 not in caplog.text


async def test_pat_validate_rejected(gh: respx.MockRouter, http: httpx.AsyncClient) -> None:
    gh.get("/rate_limit").respond(401, json={"message": "Bad credentials"})
    with pytest.raises(AuthenticationError):
        await PatTokenProvider(TOKEN, http, API).validate()


# ----------------------------------------------------------------------------- GitHub App
@pytest.fixture(scope="module")
def rsa_keys() -> tuple[str, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    public = (
        key.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    return private, public


async def test_app_jwt_is_valid(rsa_keys: tuple[str, str], http: httpx.AsyncClient) -> None:
    private, public = rsa_keys
    provider = AppTokenProvider("12345", private, http, API)
    claims = jwt.decode(provider.make_jwt(), public, algorithms=["RS256"])
    assert claims["iss"] == "12345"
    assert claims["exp"] - claims["iat"] <= 600


async def test_app_installation_token_cached_and_refreshed(
    rsa_keys: tuple[str, str], gh: respx.MockRouter, http: httpx.AsyncClient
) -> None:
    now = [time.time()]
    expires = datetime.now(UTC) + timedelta(hours=1)
    gh.get("/repos/octo/hello/installation").respond(200, json={"id": 99})
    mint = gh.post("/app/installations/99/access_tokens").respond(
        201, json={"token": "ghs_installtoken", "expires_at": expires.isoformat()}
    )
    provider = AppTokenProvider("1", rsa_keys[0], http, API, clock=lambda: now[0])
    assert await provider.authorization("octo", "hello") == "Bearer ghs_installtoken"
    assert await provider.authorization("octo", "hello") == "Bearer ghs_installtoken"
    assert mint.call_count == 1  # cached
    body = mint.calls[0].request.content
    assert b'"contents":"read"' in body.replace(b" ", b"")
    now[0] += 3600 - 60  # inside refresh margin
    await provider.authorization("octo", "hello")
    assert mint.call_count == 2


async def test_app_not_installed(
    rsa_keys: tuple[str, str], gh: respx.MockRouter, http: httpx.AsyncClient
) -> None:
    gh.get("/repos/octo/nope/installation").respond(404, json={"message": "Not Found"})
    provider = AppTokenProvider("1", rsa_keys[0], http, API)
    with pytest.raises(NotFoundError, match="not installed"):
        await provider.authorization("octo", "nope")


async def test_app_bad_key(http: httpx.AsyncClient) -> None:
    with pytest.raises(AuthenticationError):
        AppTokenProvider("1", "not a key", http, API).make_jwt()


# ----------------------------------------------------------------------------- client
async def test_get_success_records_rate_limit(
    gh: respx.MockRouter, http: httpx.AsyncClient
) -> None:
    gh.get("/repos/octo/hello").respond(
        200,
        json={"ok": True},
        headers={
            "x-ratelimit-remaining": "4000",
            "x-ratelimit-limit": "5000",
            "x-ratelimit-reset": "1900000000",
            "x-ratelimit-resource": "core",
        },
    )
    client = make_client(http)
    assert await client.get("/repos/octo/hello") == {"ok": True}
    assert client.rate_limits["core"].remaining == 4000
    assert gh.calls.last.request.headers["authorization"] == f"Bearer {TOKEN}"


async def test_cache_and_etag_revalidation(gh: respx.MockRouter, http: httpx.AsyncClient) -> None:
    route = gh.get("/repos/octo/hello")
    route.side_effect = [
        httpx.Response(200, json={"v": 1}, headers={"etag": '"abc"'}),
        httpx.Response(304),
    ]
    client = make_client(http, cache_ttl=60)
    assert await client.get("/repos/octo/hello") == {"v": 1}
    assert await client.get("/repos/octo/hello") == {"v": 1}
    assert route.call_count == 1  # fresh cache hit
    client.cache._data[next(iter(client.cache._data))].expires_at = 0  # force stale
    assert await client.get("/repos/octo/hello") == {"v": 1}
    assert route.call_count == 2
    assert route.calls.last.request.headers["if-none-match"] == '"abc"'


async def test_retries_on_5xx(gh: respx.MockRouter, http: httpx.AsyncClient) -> None:
    route = gh.get("/x")
    route.side_effect = [httpx.Response(502), httpx.Response(200, json=[1])]
    assert await make_client(http).get("/x") == [1]
    assert route.call_count == 2


async def test_gives_up_after_retries(gh: respx.MockRouter, http: httpx.AsyncClient) -> None:
    gh.get("/x").respond(503, json={"message": "unavailable"})
    with pytest.raises(UpstreamError):
        await make_client(http).get("/x")


async def test_network_error_is_retried_then_mapped(
    gh: respx.MockRouter, http: httpx.AsyncClient
) -> None:
    gh.get("/x").mock(side_effect=httpx.ConnectError("boom"))
    with pytest.raises(UpstreamError, match="Network error"):
        await make_client(http).get("/x")


async def test_primary_rate_limit(gh: respx.MockRouter, http: httpx.AsyncClient) -> None:
    gh.get("/x").respond(
        403,
        json={"message": "API rate limit exceeded"},
        headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1900000000"},
    )
    with pytest.raises(RateLimitError) as exc:
        await make_client(http).get("/x")
    assert exc.value.reset_at == datetime.fromtimestamp(1900000000, tz=UTC)
    assert "resets at" in exc.value.suggestion


async def test_secondary_rate_limit_retry_after(
    gh: respx.MockRouter, http: httpx.AsyncClient
) -> None:
    route = gh.get("/x")
    route.side_effect = [
        httpx.Response(429, headers={"retry-after": "1"}, json={"message": "secondary rate limit"}),
        httpx.Response(200, json={"ok": 1}),
    ]
    assert await make_client(http).get("/x") == {"ok": 1}


async def test_error_mapping(gh: respx.MockRouter, http: httpx.AsyncClient) -> None:
    client = make_client(http)
    gh.get("/a").respond(401, json={"message": "Bad credentials"})
    gh.get("/b").respond(403, json={"message": "Resource not accessible by personal access token"})
    gh.get("/c").respond(404, json={"message": "Not Found"})
    gh.get("/d").respond(422, json={"message": "Validation Failed"})
    with pytest.raises(AuthenticationError):
        await client.get("/a")
    with pytest.raises(PermissionDeniedError) as perm:
        await client.get("/b", permission_hint="'Issues: Read'")
    assert "'Issues: Read'" in perm.value.suggestion
    with pytest.raises(NotFoundError, match="no access"):
        await client.get("/c")
    with pytest.raises(InvalidInputError):
        await client.get("/d")


async def test_pagination_follows_link(gh: respx.MockRouter, http: httpx.AsyncClient) -> None:
    gh.get("/items", params={"page": "2"}).respond(200, json=[3, 4])
    gh.get("/items").respond(
        200, json=[1, 2], headers={"link": f'<{API}/items?page=2&per_page=2>; rel="next"'}
    )
    assert await make_client(http).paginate("/items", limit=3, params={"per_page": 2}) == [1, 2, 3]


async def test_graphql_errors(gh: respx.MockRouter, http: httpx.AsyncClient) -> None:
    client = make_client(http)
    route = gh.post("/graphql")
    route.side_effect = [
        httpx.Response(
            200,
            json={
                "data": {"repository": None},
                "errors": [{"type": "NOT_FOUND", "message": "no repo"}],
            },
        ),
        httpx.Response(200, json={"errors": [{"type": "RATE_LIMITED", "message": "slow"}]}),
        httpx.Response(200, json={"data": {"ok": True}}),
    ]
    with pytest.raises(NotFoundError):
        await client.graphql("q", {"a": 1})
    with pytest.raises(RateLimitError):
        await client.graphql("q", {"a": 2})
    assert await client.graphql("q", {"a": 3}) == {"ok": True}
    assert await client.graphql("q", {"a": 3}) == {"ok": True}  # cached
    assert route.call_count == 3
