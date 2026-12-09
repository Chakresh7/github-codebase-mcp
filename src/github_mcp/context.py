"""Shared application state handed to every tool, resource and prompt module."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import httpx

from github_mcp.auth import (
    AppTokenProvider,
    OAuthUserTokenProvider,
    PatTokenProvider,
    TokenProvider,
)
from github_mcp.backends.base import RepoBackend
from github_mcp.backends.github import GitHubBackend
from github_mcp.backends.local import LocalBackend
from github_mcp.cache import TTLCache
from github_mcp.config import Settings
from github_mcp.errors import AccessDeniedError, InvalidInputError
from github_mcp.github_client import GitHubClient
from github_mcp.security import LocalPathJail, RepoAuthorizer, validate_ref
from github_mcp.throttle import UserThrottle


@dataclass
class AppContext:
    settings: Settings
    authz: RepoAuthorizer
    jail: LocalPathJail
    http: httpx.AsyncClient | None = None
    tokens: TokenProvider | None = None
    github: GitHubClient | None = None
    local_cache: TTLCache[object] = field(default_factory=lambda: TTLCache(ttl=120, max_entries=64))
    throttle: UserThrottle | None = None

    @property
    def local_enabled(self) -> bool:
        return self.jail.enabled

    def current_user(self) -> str:
        """Stable identity for per-user limits ('operator' in single-user mode)."""
        if isinstance(self.tokens, OAuthUserTokenProvider):
            return self.tokens.user_id()
        return "operator"

    def enforce_throttle(self) -> None:
        if self.throttle is not None:
            self.throttle.check(self.current_user())

    # ------------------------------------------------------------------ github
    def require_github(self) -> GitHubClient:
        if self.github is None:
            raise AccessDeniedError(
                "GitHub API access is disabled (LOCAL_ONLY mode).",
                suggestion="Use the local tools (index_local_repo, search_local_code, "
                "read_local_file) or pass local_path where supported.",
            )
        return self.github

    def check_repo(self, owner: str, repo: str) -> tuple[GitHubClient, str, str]:
        client = self.require_github()
        owner, repo = self.authz.check(owner, repo)
        self.enforce_throttle()
        return client, owner, repo

    # ------------------------------------------------------------------ targets
    def local_backend(self, local_path: str) -> LocalBackend:
        root = self.jail.resolve(local_path, must_be_dir=True)
        key = ("backend", str(root))
        cached = self.local_cache.get(key)
        if isinstance(cached, LocalBackend):
            return cached
        backend = LocalBackend(root, self.jail, self.settings.local_search_timeout_seconds)
        self.local_cache.set(key, backend)
        return backend

    def resolve_target(
        self,
        owner: str | None,
        repo: str | None,
        local_path: str | None,
        ref: str | None = None,
    ) -> RepoBackend:
        """Pick a GitHub or local backend from mutually exclusive arguments."""
        has_remote = bool(owner or repo)
        if has_remote and local_path:
            raise InvalidInputError(
                "Pass either owner+repo (GitHub) or local_path (local clone), not both."
            )
        if local_path:
            return self.local_backend(local_path)
        if not owner or not repo:
            raise InvalidInputError(
                "Specify a target: owner and repo for a GitHub repository, or local_path for "
                "a local clone."
            )
        client, owner, repo = self.check_repo(owner, repo)
        return GitHubBackend(client, owner, repo, validate_ref(ref))

    async def aclose(self) -> None:
        if self.http is not None:
            await self.http.aclose()


def build_context(
    settings: Settings, transport: httpx.AsyncBaseTransport | None = None
) -> AppContext:
    authz = RepoAuthorizer(settings.allowed_repos, settings.repo_allowlist_enforced)
    jail = LocalPathJail(
        settings.local_path_allowlist if settings.local_paths_enabled else [],
        enabled=settings.local_paths_enabled,
    )
    throttle = (
        UserThrottle(settings.per_user_requests_per_minute)
        if settings.multi_user and settings.per_user_requests_per_minute > 0
        else None
    )
    ctx = AppContext(settings=settings, authz=authz, jail=jail, throttle=throttle)
    if settings.local_only:
        return ctx
    http = httpx.AsyncClient(
        timeout=httpx.Timeout(settings.http_timeout_seconds, connect=10.0),
        follow_redirects=True,
        transport=transport,
        limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
    )
    tokens: TokenProvider
    if settings.multi_user:
        tokens = OAuthUserTokenProvider()
    elif settings.uses_github_app:
        tokens = AppTokenProvider(
            app_id=str(settings.github_app_id),
            private_key_pem=settings.load_app_private_key(),
            http=http,
            api_url=settings.github_api_url,
            installation_id=settings.github_app_installation_id,
        )
    else:
        assert settings.github_token is not None
        tokens = PatTokenProvider(
            settings.github_token.get_secret_value(), http, settings.github_api_url
        )
    ctx.http = http
    ctx.tokens = tokens
    ctx.github = GitHubClient(
        api_url=settings.github_api_url,
        graphql_url=settings.github_graphql_url or settings.github_api_url + "/graphql",
        token_provider=tokens,
        http=http,
        cache_ttl=settings.cache_ttl_seconds,
        cache_max_entries=settings.cache_max_entries,
        max_retries=settings.max_retries,
        max_retry_wait=settings.max_retry_wait_seconds,
    )
    return ctx


def jail_roots(ctx: AppContext) -> list[Path]:
    return list(ctx.jail.roots)
