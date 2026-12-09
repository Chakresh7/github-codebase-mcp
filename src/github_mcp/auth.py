"""GitHub authentication providers.

* :class:`PatTokenProvider` - fine-grained or classic personal access tokens.
* :class:`AppTokenProvider` - GitHub App: signs a JWT and mints short-lived,
  read-only installation tokens, refreshing them before they expire.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

import httpx
import jwt

from github_mcp.errors import AuthenticationError, NotFoundError, PermissionDeniedError

logger = logging.getLogger("github_mcp.auth")

TokenKind = Literal["fine_grained_pat", "classic_pat", "oauth", "app_installation", "unknown"]

# Scopes on a classic PAT that grant more than this read-only server needs.
_BROAD_CLASSIC_SCOPES = {
    "repo",
    "public_repo",
    "workflow",
    "write:packages",
    "delete_repo",
    "admin:org",
    "admin:repo_hook",
    "admin:org_hook",
    "admin:public_key",
    "admin:gpg_key",
    "write:org",
    "write:discussion",
    "gist",
    "user",
}

# Permissions requested for installation tokens: read-only, least privilege.
APP_TOKEN_PERMISSIONS = {
    "contents": "read",
    "issues": "read",
    "pull_requests": "read",
    "metadata": "read",
}


def detect_token_kind(token: str) -> TokenKind:
    if token.startswith("github_pat_"):
        return "fine_grained_pat"
    if token.startswith("ghp_"):
        return "classic_pat"
    if token.startswith(("gho_", "ghu_")):
        return "oauth"
    if token.startswith("ghs_"):
        return "app_installation"
    # Very old classic tokens were 40 hex characters with no prefix.
    if len(token) == 40 and all(c in "0123456789abcdef" for c in token.lower()):
        return "classic_pat"
    return "unknown"


def _common_headers() -> dict[str, str]:
    return {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "github-codebase-mcp",
    }


class TokenProvider(Protocol):
    kind: str

    async def authorization(self, owner: str | None = None, repo: str | None = None) -> str:
        """Return the value for the ``Authorization`` header."""
        ...

    async def validate(self) -> dict[str, Any]:
        """Check the credentials work. Raises :class:`AuthenticationError` if not."""
        ...

    def describe(self) -> dict[str, Any]: ...

    def cache_scope(self) -> str:
        """Identity that cached GitHub responses are partitioned by ('' = shared)."""
        ...


class PatTokenProvider:
    def __init__(self, token: str, http: httpx.AsyncClient, api_url: str) -> None:
        if not token:
            raise ValueError("empty token")
        self._token = token
        self._http = http
        self._api_url = api_url
        self.kind: str = detect_token_kind(token)
        self.scopes: list[str] | None = None

    async def authorization(self, owner: str | None = None, repo: str | None = None) -> str:
        return f"Bearer {self._token}"

    async def validate(self) -> dict[str, Any]:
        headers = {**_common_headers(), "Authorization": f"Bearer {self._token}"}
        resp = await self._http.get(f"{self._api_url}/rate_limit", headers=headers)
        if resp.status_code == 401:
            raise AuthenticationError(
                "GITHUB_TOKEN was rejected by GitHub (invalid, expired or revoked).", status=401
            )
        resp.raise_for_status()
        scopes_header = resp.headers.get("x-oauth-scopes")
        if scopes_header is not None:
            self.scopes = [s.strip() for s in scopes_header.split(",") if s.strip()]
            broad = sorted(set(self.scopes) & _BROAD_CLASSIC_SCOPES)
            if broad:
                logger.warning(
                    "Token has broad scopes %s; this server only needs read access. Prefer a "
                    "fine-grained PAT with Contents/Issues/Pull requests/Metadata: Read.",
                    broad,
                )
        if self.kind == "classic_pat":
            logger.warning(
                "Classic PAT detected; fine-grained PATs are recommended for production."
            )
        core = resp.json().get("resources", {}).get("core", {})
        info = {"kind": self.kind, "scopes": self.scopes, "rate_limit": core}
        logger.info(
            "GitHub token OK (kind=%s, core rate limit %s/%s)",
            self.kind,
            core.get("remaining"),
            core.get("limit"),
        )
        return info

    def describe(self) -> dict[str, Any]:
        return {"method": "personal_access_token", "kind": self.kind, "scopes": self.scopes}

    def cache_scope(self) -> str:
        return ""


@dataclass
class _InstallationToken:
    token: str
    expires_at: float  # epoch seconds


class AppTokenProvider:
    """GitHub App authentication with cached, auto-refreshed installation tokens."""

    kind = "app_installation"
    REFRESH_MARGIN_SECONDS = 300

    def __init__(
        self,
        app_id: str,
        private_key_pem: str,
        http: httpx.AsyncClient,
        api_url: str,
        installation_id: int | None = None,
        clock: Any = time.time,
    ) -> None:
        self.app_id = app_id
        self._private_key = private_key_pem
        self._http = http
        self._api_url = api_url
        self._fixed_installation_id = installation_id
        self._clock = clock
        self._tokens: dict[int, _InstallationToken] = {}
        self._repo_installations: dict[str, int] = {}
        self._lock = asyncio.Lock()
        self.app_slug: str | None = None

    def make_jwt(self) -> str:
        now = int(self._clock())
        payload = {"iat": now - 60, "exp": now + 540, "iss": self.app_id}
        try:
            return jwt.encode(payload, self._private_key, algorithm="RS256")
        except Exception as exc:  # malformed key
            raise AuthenticationError(
                "Could not sign a GitHub App JWT; GITHUB_APP_PRIVATE_KEY looks invalid.",
                suggestion="Provide the PEM private key downloaded from the GitHub App settings.",
            ) from exc

    def _jwt_headers(self) -> dict[str, str]:
        return {**_common_headers(), "Authorization": f"Bearer {self.make_jwt()}"}

    async def _resolve_installation(self, owner: str | None, repo: str | None) -> int:
        if self._fixed_installation_id is not None:
            return self._fixed_installation_id
        if not owner or not repo:
            raise AuthenticationError(
                "GitHub App auth needs a repository to pick an installation.",
                suggestion="Set GITHUB_APP_INSTALLATION_ID to use a single installation.",
            )
        key = f"{owner}/{repo}".lower()
        if key in self._repo_installations:
            return self._repo_installations[key]
        resp = await self._http.get(
            f"{self._api_url}/repos/{owner}/{repo}/installation", headers=self._jwt_headers()
        )
        if resp.status_code == 404:
            raise NotFoundError(
                f"The GitHub App is not installed on {owner}/{repo}.",
                suggestion="Install the GitHub App on this repository (or its owner).",
                status=404,
            )
        if resp.status_code == 401:
            raise AuthenticationError("GitHub rejected the GitHub App JWT.", status=401)
        resp.raise_for_status()
        inst_id = int(resp.json()["id"])
        self._repo_installations[key] = inst_id
        return inst_id

    async def _mint(self, installation_id: int) -> _InstallationToken:
        resp = await self._http.post(
            f"{self._api_url}/app/installations/{installation_id}/access_tokens",
            headers=self._jwt_headers(),
            json={"permissions": APP_TOKEN_PERMISSIONS},
        )
        if resp.status_code == 401:
            raise AuthenticationError("GitHub rejected the GitHub App JWT.", status=401)
        if resp.status_code == 422:
            # The app lacks one of the requested permissions; fall back to its defaults.
            resp = await self._http.post(
                f"{self._api_url}/app/installations/{installation_id}/access_tokens",
                headers=self._jwt_headers(),
            )
        if resp.status_code == 404:
            raise NotFoundError(
                f"GitHub App installation {installation_id} not found.",
                suggestion="Check GITHUB_APP_INSTALLATION_ID.",
                status=404,
            )
        if resp.status_code == 403:
            raise PermissionDeniedError("GitHub refused to mint an installation token.", status=403)
        resp.raise_for_status()
        data = resp.json()
        expires = datetime.fromisoformat(data["expires_at"].replace("Z", "+00:00"))
        token = _InstallationToken(token=data["token"], expires_at=expires.timestamp())
        logger.info(
            "Minted GitHub App installation token (installation=%s, expires %s)",
            installation_id,
            expires.astimezone(UTC).isoformat(),
        )
        return token

    async def authorization(self, owner: str | None = None, repo: str | None = None) -> str:
        async with self._lock:
            inst = await self._resolve_installation(owner, repo)
            cached = self._tokens.get(inst)
            if cached is None or cached.expires_at - self._clock() < self.REFRESH_MARGIN_SECONDS:
                cached = await self._mint(inst)
                self._tokens[inst] = cached
            return f"Bearer {cached.token}"

    async def validate(self) -> dict[str, Any]:
        resp = await self._http.get(f"{self._api_url}/app", headers=self._jwt_headers())
        if resp.status_code == 401:
            raise AuthenticationError(
                "GitHub rejected the GitHub App credentials (check GITHUB_APP_ID and the key).",
                status=401,
            )
        resp.raise_for_status()
        data = resp.json()
        self.app_slug = data.get("slug")
        logger.info("GitHub App credentials OK (app=%s)", self.app_slug)
        if self._fixed_installation_id is not None:
            await self.authorization()
        return {"kind": self.kind, "app": self.app_slug}

    def cache_scope(self) -> str:
        # Installations are chosen per repository and URLs include owner/repo.
        return ""

    def describe(self) -> dict[str, Any]:
        return {
            "method": "github_app",
            "app_id": self.app_id,
            "app_slug": self.app_slug,
            "installation_id": self._fixed_installation_id,
        }


class OAuthUserTokenProvider:
    """Multi-user mode: act with the GitHub token of the user making the current MCP request.

    FastMCP's GitHub OAuth proxy validates the client's session and exposes the user's
    upstream GitHub token on the request context. Nothing is shared between users: every
    API call carries the caller's own token, so each user sees exactly what *they* can see.
    """

    kind = "github_oauth_user"

    @staticmethod
    def _current() -> Any:
        from fastmcp.server.dependencies import get_access_token

        token = get_access_token()
        if token is None or not token.token:
            raise AuthenticationError(
                "No signed-in GitHub user on this request.",
                suggestion="Reconnect the connector and complete the GitHub sign-in.",
            )
        return token

    async def authorization(self, owner: str | None = None, repo: str | None = None) -> str:
        return f"Bearer {self._current().token}"

    def user_id(self) -> str:
        token = self._current()
        return str(token.subject or token.client_id or "")

    def user_login(self) -> str | None:
        claims = getattr(self._current(), "claims", None) or {}
        login = claims.get("login")
        return str(login) if login else None

    def cache_scope(self) -> str:
        # Partition caches per user: one user's private data must never reach another.
        return f"user:{self.user_id()}"

    async def validate(self) -> dict[str, Any]:
        return {"kind": self.kind}

    def describe(self) -> dict[str, Any]:
        return {"method": "github_oauth", "per_user_tokens": True}
