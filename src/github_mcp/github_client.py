"""Async GitHub REST + GraphQL client.

Features: per-request auth from a :class:`TokenProvider`, retries with
exponential backoff and jitter, primary/secondary rate-limit handling, a TTL
cache with ETag revalidation (304 responses don't count against the rate
limit), capped pagination, and mapping of HTTP failures to agent-readable
errors.
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx

from github_mcp.auth import TokenProvider
from github_mcp.cache import TTLCache
from github_mcp.errors import (
    AuthenticationError,
    GitHubMCPError,
    InvalidInputError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
    UpstreamError,
)

logger = logging.getLogger("github_mcp.github")

_NEXT_LINK_RE = re.compile(r'<([^>]+)>;\s*rel="next"')


@dataclass
class RateLimitInfo:
    limit: int | None = None
    remaining: int | None = None
    reset_at: datetime | None = None
    used: int | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "limit": self.limit,
            "remaining": self.remaining,
            "reset_at": self.reset_at.isoformat() if self.reset_at else None,
            "used": self.used,
        }


@dataclass
class GitHubResponse:
    status: int
    data: Any
    headers: dict[str, str] = field(default_factory=dict)
    from_cache: bool = False


def _reset_time(headers: httpx.Headers) -> datetime | None:
    raw = headers.get("x-ratelimit-reset")
    if raw and raw.isdigit():
        return datetime.fromtimestamp(int(raw), tz=UTC)
    return None


def _error_message(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return resp.text[:300]
    if isinstance(body, dict):
        msg = str(body.get("message", ""))
        errors = body.get("errors")
        if errors:
            msg += f" ({errors})"[:300]
        return msg
    return str(body)[:300]


class GitHubClient:
    def __init__(
        self,
        *,
        api_url: str,
        graphql_url: str,
        token_provider: TokenProvider,
        http: httpx.AsyncClient,
        cache_ttl: float = 300,
        cache_max_entries: int = 2048,
        max_retries: int = 3,
        max_retry_wait: float = 15.0,
    ) -> None:
        self.api_url = api_url.rstrip("/")
        self.graphql_url = graphql_url
        self.tokens = token_provider
        self.http = http
        self.cache: TTLCache[Any] = TTLCache(ttl=cache_ttl, max_entries=cache_max_entries)
        self.max_retries = max_retries
        self.max_retry_wait = max_retry_wait
        self.rate_limits: dict[str, RateLimitInfo] = {}
        self._sleep = asyncio.sleep

    # ------------------------------------------------------------------ helpers
    def _record_rate_limit(self, resp: httpx.Response, scope: str = "") -> None:
        h = resp.headers
        if "x-ratelimit-remaining" not in h:
            return
        resource = h.get("x-ratelimit-resource", "core")
        if scope:
            resource = f"{scope}:{resource}"
        try:
            self.rate_limits[resource] = RateLimitInfo(
                limit=int(h.get("x-ratelimit-limit", "0")),
                remaining=int(h["x-ratelimit-remaining"]),
                reset_at=_reset_time(h),
                used=int(h.get("x-ratelimit-used", "0")),
            )
        except ValueError:
            return
        info = self.rate_limits[resource]
        if info.remaining is not None and info.limit and info.remaining < max(10, info.limit // 20):
            logger.warning(
                "GitHub %s rate limit low: %s/%s remaining (resets %s)",
                resource,
                info.remaining,
                info.limit,
                info.reset_at,
            )

    def _backoff(self, attempt: int) -> float:
        return float(min(self.max_retry_wait, (2**attempt) * 0.5 + random.uniform(0, 0.5)))  # noqa: S311

    def _map_error(
        self, resp: httpx.Response, *, what: str, permission_hint: str | None
    ) -> GitHubMCPError:
        status = resp.status_code
        message = _error_message(resp)
        if status == 401:
            return AuthenticationError(
                f"GitHub rejected the credentials while fetching {what}: {message}", status=401
            )
        if status in (403, 429):
            if resp.headers.get("x-ratelimit-remaining") == "0":
                return RateLimitError(
                    f"GitHub API rate limit exhausted while fetching {what}.",
                    reset_at=_reset_time(resp.headers),
                    status=status,
                )
            if "rate limit" in message.lower() or "retry-after" in resp.headers:
                return RateLimitError(
                    f"GitHub secondary rate limit hit while fetching {what}: {message}",
                    status=status,
                )
            hint = permission_hint or "the required read permission"
            return PermissionDeniedError(
                f"The token cannot access {what}: {message}",
                suggestion=f"Grant the token {hint} for this repository (fine-grained PAT: "
                "Repository access + permissions; GitHub App: install it on the repo).",
                status=status,
            )
        if status == 404:
            return NotFoundError(
                f"{what} was not found, or the token has no access to it.",
                suggestion="Check owner/repo/path/number spelling and the ref. Private resources "
                "return 404 when the token lacks access.",
                status=404,
            )
        if status == 422:
            return InvalidInputError(
                f"GitHub rejected the request for {what}: {message}",
                suggestion="Adjust the query or parameters.",
                status=422,
            )
        if status == 409:
            return InvalidInputError(
                f"{what}: {message}",
                suggestion="The repository may be empty or the ref may not exist.",
                status=409,
            )
        return UpstreamError(f"GitHub error while fetching {what}: {message}", status=status)

    @staticmethod
    def _cached_response(value: Any) -> GitHubResponse:
        data, link = value
        headers = {"link": link} if link else {}
        return GitHubResponse(status=200, data=data, headers=headers, from_cache=True)

    # ------------------------------------------------------------------ core request
    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        owner: str | None = None,
        repo: str | None = None,
        accept: str | None = None,
        use_cache: bool = True,
        what: str | None = None,
        permission_hint: str | None = None,
        url: str | None = None,
    ) -> GitHubResponse:
        full_url = url or (path if path.startswith("http") else f"{self.api_url}{path}")
        clean_params = {k: v for k, v in (params or {}).items() if v is not None}
        cacheable = use_cache and method == "GET"
        # The cache is partitioned by caller identity so that, in multi-user mode, one
        # user's (possibly private) responses are never served to another user.
        scope = self.tokens.cache_scope()
        key = (
            scope,
            full_url,
            tuple(sorted((k, str(v)) for k, v in clean_params.items())),
            accept,
        )
        entry = self.cache.get_entry(key) if cacheable else None
        if entry is not None and entry.fresh(self.cache.now()):
            self.cache.hits += 1
            return self._cached_response(entry.value)

        headers = {
            "Accept": accept or "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "github-codebase-mcp",
            "Authorization": await self.tokens.authorization(owner, repo),
        }
        if entry is not None and entry.etag:
            headers["If-None-Match"] = entry.etag

        label = what or path
        attempt = 0
        while True:
            try:
                resp = await self.http.request(
                    method, full_url, params=clean_params or None, json=json, headers=headers
                )
            except httpx.TimeoutException as exc:
                if attempt < self.max_retries:
                    await self._sleep(self._backoff(attempt))
                    attempt += 1
                    continue
                raise UpstreamError(
                    f"Timed out talking to GitHub while fetching {label}.",
                    suggestion="Retry shortly; GitHub may be slow.",
                ) from exc
            except httpx.TransportError as exc:
                if attempt < self.max_retries:
                    await self._sleep(self._backoff(attempt))
                    attempt += 1
                    continue
                raise UpstreamError(
                    f"Network error talking to GitHub while fetching {label}: {exc}",
                    suggestion="Check network connectivity and GITHUB_API_URL.",
                ) from exc

            self._record_rate_limit(resp, scope)

            if resp.status_code == 304 and entry is not None:
                self.cache.touch(key)
                return self._cached_response(entry.value)

            retry_after = resp.headers.get("retry-after")
            is_secondary = resp.status_code in (403, 429) and (
                retry_after is not None or "secondary rate limit" in resp.text.lower()
            )
            if (resp.status_code >= 500 or is_secondary) and attempt < self.max_retries:
                wait = self._backoff(attempt)
                if retry_after and retry_after.isdigit():
                    wait = float(retry_after)
                if wait <= self.max_retry_wait:
                    logger.info(
                        "retrying %s %s after %.1fs (HTTP %s)", method, path, wait, resp.status_code
                    )
                    await self._sleep(wait)
                    attempt += 1
                    continue

            if resp.status_code >= 400:
                raise self._map_error(resp, what=label, permission_hint=permission_hint)

            data: Any
            if resp.status_code == 204 or not resp.content:
                data = None
            elif "json" in resp.headers.get("content-type", ""):
                data = resp.json()
            else:
                data = resp.text
            if cacheable:
                self.cache.set(
                    key, (data, resp.headers.get("link", "")), etag=resp.headers.get("etag")
                )
            return GitHubResponse(status=resp.status_code, data=data, headers=dict(resp.headers))

    async def get(self, path: str, **kwargs: Any) -> Any:
        return (await self.request("GET", path, **kwargs)).data

    async def paginate(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        limit: int = 100,
        item_key: str | None = None,
        **kwargs: Any,
    ) -> list[Any]:
        """Follow ``Link: rel=next`` until ``limit`` items are collected."""
        params = dict(params or {})
        params.setdefault("per_page", min(100, max(1, limit)))
        items: list[Any] = []
        url: str | None = None
        while len(items) < limit:
            if url is None:
                resp = await self.request("GET", path, params=params, **kwargs)
            else:
                resp = await self.request("GET", path, url=url, **kwargs)
            page = resp.data
            if item_key and isinstance(page, dict):
                page = page.get(item_key, [])
            if not isinstance(page, list) or not page:
                break
            items.extend(page)
            match = _NEXT_LINK_RE.search(resp.headers.get("link", ""))
            if not match:
                break
            url = match.group(1)
        return items[:limit]

    async def graphql(
        self,
        query: str,
        variables: dict[str, Any],
        *,
        owner: str | None = None,
        repo: str | None = None,
        what: str = "GraphQL query",
        use_cache: bool = True,
    ) -> dict[str, Any]:
        key = (
            self.tokens.cache_scope(),
            "graphql",
            query,
            tuple(sorted((k, str(v)) for k, v in variables.items())),
        )
        if use_cache:
            cached = self.cache.get(key)
            if cached is not None:
                return dict(cached)
        resp = await self.request(
            "POST",
            "/graphql",
            url=self.graphql_url,
            json={"query": query, "variables": variables},
            owner=owner,
            repo=repo,
            use_cache=False,
            what=what,
        )
        body = resp.data if isinstance(resp.data, dict) else {}
        errors = body.get("errors") or []
        if errors:
            first = errors[0]
            etype = first.get("type", "")
            msg = first.get("message", "GraphQL error")
            if etype == "NOT_FOUND":
                raise NotFoundError(
                    f"{what}: {msg}",
                    suggestion="Check owner/repo/number; private resources need token access.",
                )
            if etype == "RATE_LIMITED":
                raise RateLimitError(f"GraphQL rate limit exceeded for {what}.")
            if etype in ("FORBIDDEN", "INSUFFICIENT_SCOPES"):
                raise PermissionDeniedError(
                    f"{what}: {msg}",
                    suggestion="Grant the token read access to issues/pull requests/contents.",
                )
            if body.get("data") is None:
                raise UpstreamError(f"{what}: {msg}")
            logger.info("GraphQL partial errors for %s: %s", what, msg)
        data = body.get("data") or {}
        if use_cache:
            self.cache.set(key, data)
        return dict(data)

    def rate_limit_snapshot(self) -> dict[str, Any]:
        return {name: info.as_dict() for name, info in self.rate_limits.items()}
