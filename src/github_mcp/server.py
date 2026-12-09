"""FastMCP entry point: builds the server, wires modules, validates auth, picks transport."""

from __future__ import annotations

import hmac
import ipaddress
import logging
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastmcp import FastMCP
from fastmcp.server.auth import TokenVerifier
from fastmcp.server.auth.auth import AccessToken
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from github_mcp import prompts, resources
from github_mcp.config import ConfigurationError, Settings, check_startup_requirements
from github_mcp.context import AppContext, build_context
from github_mcp.errors import GitHubMCPError
from github_mcp.logging_setup import configure_logging
from github_mcp.tools import code, deps, history, issues, local, prs, repo

logger = logging.getLogger("github_mcp.server")

INSTRUCTIONS = """\
Read-only context about GitHub repositories and local clones.

Start with get_repo_overview / get_repo_structure_summary (GitHub) or index_local_repo
(local clone). Browse with list_repo_contents, read with get_file_content / read_local_file
(page large files with start_line=next_start_line), search with search_code (GitHub, default
branch, no line numbers) or search_local_code (exact, line-numbered, regex). Locate
definitions with find_symbol_or_definition. For issues and PRs, use the summarize_* tools for
compact digests and the get_* tools for full text. analyze_dependencies,
get_repo_structure_summary, find_symbol_or_definition and get_file_history accept either
owner+repo or local_path. Errors carry a code and a suggestion; follow the suggestion.
Access is limited to the operator's repository and directory allowlists.
"""

HOSTED_INSTRUCTIONS = """\
Read-only context about GitHub repositories, acting as the signed-in GitHub user (you see
exactly what that user can see on GitHub).

Start with get_repo_overview and get_repo_structure_summary. Browse with list_repo_contents
and read with get_file_content (page large files with start_line=next_start_line). Search
with search_code (default branch, no line numbers) and locate definitions with
find_symbol_or_definition. For issues and PRs, use the summarize_* tools for compact
digests and the get_* tools for full text; use analyze_dependencies for dependency risk and
get_file_history for history and blame. Errors carry a code and a suggestion; follow the
suggestion. Calls are rate limited per user, so prefer fewer, targeted calls.
"""


class StaticBearerVerifier(TokenVerifier):
    """Accepts exactly one shared bearer token (constant-time comparison)."""

    def __init__(self, token: str) -> None:
        super().__init__()
        self._token = token.encode()

    async def verify_token(self, token: str) -> AccessToken | None:
        if token and hmac.compare_digest(token.encode(), self._token):
            return AccessToken(
                token="[redacted]",  # noqa: S106 - placeholder; the real token is not kept
                client_id="mcp-client",
                scopes=[],
                expires_at=None,
            )
        return None


def _writable(directory: Path) -> bool:
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe = directory / ".write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def _ensure_writable_home() -> None:
    """OAuth state lives under FASTMCP_HOME. If it isn't writable (e.g. a root-owned volume),
    fall back to a temp dir so the service still starts, and say so loudly."""
    import tempfile

    import fastmcp

    home = Path(fastmcp.settings.home)
    if _writable(home):
        return
    fallback = Path(tempfile.gettempdir()) / "fastmcp-home"
    if not _writable(fallback):
        raise ConfigurationError(
            f"Neither FASTMCP_HOME={home} nor {fallback} is writable; OAuth state can't be stored."
        )
    logger.warning(
        "FASTMCP_HOME=%s is not writable; using %s instead. Sign-ins will NOT survive restarts. "
        "Make the volume writable by uid 10001 or point FASTMCP_HOME at a writable path.",
        home,
        fallback,
    )
    fastmcp.settings.home = fallback


def build_github_oauth(settings: Settings) -> Any:
    """GitHub sign-in for hosted multi-user deployments.

    FastMCP's OAuth proxy speaks MCP OAuth (dynamic client registration, PKCE) to clients
    such as claude.ai custom connectors, and GitHub OAuth upstream. Clients only ever hold
    FastMCP-issued tokens; users' GitHub tokens stay encrypted server-side and are handed to
    tools per request (see OAuthUserTokenProvider).
    """
    from fastmcp.server.auth.providers.github import GitHubProvider

    _ensure_writable_home()

    assert settings.github_oauth_client_id and settings.github_oauth_client_secret
    assert settings.public_base_url
    kwargs: dict[str, Any] = {
        "client_id": settings.github_oauth_client_id,
        "client_secret": settings.github_oauth_client_secret.get_secret_value(),
        "base_url": settings.public_base_url.rstrip("/"),
        "required_scopes": settings.github_oauth_scopes,
        # Re-verifying the GitHub token on every MCP message is wasteful; cache 5 min.
        "cache_ttl_seconds": 300,
    }
    if settings.oauth_jwt_signing_key is not None:
        kwargs["jwt_signing_key"] = settings.oauth_jwt_signing_key.get_secret_value()
    if settings.oauth_allowed_redirect_uris:
        kwargs["allowed_client_redirect_uris"] = settings.oauth_allowed_redirect_uris
    return GitHubProvider(**kwargs)


def _make_lifespan(ctx: AppContext) -> Any:
    @asynccontextmanager
    async def lifespan(server: FastMCP[Any]) -> AsyncIterator[dict[str, Any]]:
        if ctx.tokens is not None and ctx.settings.validate_token_on_startup:
            try:
                await ctx.tokens.validate()
            except GitHubMCPError as exc:
                logger.error("GitHub authentication check failed: %s", exc.render())
                raise
            except httpx.HTTPError as exc:
                logger.error("Could not reach GitHub to validate credentials: %s", exc)
                raise
        try:
            yield {"app": ctx}
        finally:
            await ctx.aclose()

    return lifespan


def create_server(
    settings: Settings | None = None,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    ctx: AppContext | None = None,
) -> FastMCP[Any]:
    """Build a fully wired server. ``transport`` lets tests inject a mock HTTP transport."""
    settings = settings or Settings()
    check_startup_requirements(settings)
    ctx = ctx or build_context(settings, transport=transport)

    auth: Any = None
    if settings.multi_user:
        auth = build_github_oauth(settings)
    elif settings.transport == "http" and settings.mcp_auth_token is not None:
        auth = StaticBearerVerifier(settings.mcp_auth_token.get_secret_value())

    mcp: FastMCP[Any] = FastMCP(
        name="github-codebase-mcp",
        instructions=HOSTED_INSTRUCTIONS if settings.multi_user else INSTRUCTIONS,
        version="0.1.0",
        auth=auth,
        lifespan=_make_lifespan(ctx),
        mask_error_details=True,
    )
    if ctx.github is not None:
        repo.register(mcp, ctx)
        issues.register(mcp, ctx)
        prs.register(mcp, ctx)
    code.register(mcp, ctx)
    deps.register(mcp, ctx)
    history.register(mcp, ctx)
    if ctx.local_enabled:
        local.register(mcp, ctx)
    resources.register(mcp, ctx)
    prompts.register(mcp, ctx)

    @mcp.custom_route("/health", methods=["GET"], include_in_schema=False)
    async def health(request: Request) -> Response:
        """Unauthenticated liveness probe for load balancers / PaaS health checks."""
        return JSONResponse({"status": "ok", "mode": settings.auth_mode})

    mcp.app_context = ctx  # type: ignore[attr-defined]
    _log_startup(ctx)
    return mcp


def _log_startup(ctx: AppContext) -> None:
    s = ctx.settings
    if s.multi_user:
        logger.info(
            "Mode: MULTI-USER (GitHub OAuth). Public URL %s; users act with their own GitHub "
            "tokens; scopes=%s; local filesystem tools disabled; limit %s calls/min/user.",
            s.public_base_url,
            ",".join(s.github_oauth_scopes),
            s.per_user_requests_per_minute or "unlimited",
        )
        if s.public_base_url and not s.public_base_url.startswith("https://"):
            logger.warning("PUBLIC_BASE_URL is not https: OAuth tokens would travel in clear text.")
        if s.oauth_jwt_signing_key is None:
            logger.warning(
                "OAUTH_JWT_SIGNING_KEY not set: session tokens are derived from the client "
                "secret. Set a dedicated random key in production."
            )
    elif s.local_only:
        logger.info("Mode: LOCAL_ONLY (GitHub tools disabled)")
    elif ctx.tokens is not None:
        logger.info("GitHub auth: %s", ctx.tokens.describe())
    if ctx.authz.enforce:
        if ctx.authz.entries:
            logger.info("Repository allowlist: %s", ", ".join(ctx.authz.entries))
        elif not s.local_only:
            logger.warning(
                "ALLOWED_REPOS is empty and ENFORCE_REPO_ALLOWLIST=true: every GitHub repository "
                "will be denied. Set ALLOWED_REPOS (e.g. 'owner/repo,owner/*')."
            )
    elif s.multi_user:
        logger.info("No repository allowlist: each user can reach what their GitHub token can.")
    else:
        logger.warning(
            "Repository allowlist enforcement is DISABLED; any repo the token can "
            "read is accessible."
        )
    if ctx.local_enabled:
        if ctx.jail.roots:
            logger.info("Local roots: %s", ", ".join(map(str, ctx.jail.roots)))
        else:
            logger.warning(
                "ALLOW_LOCAL_PATHS=true but LOCAL_PATH_ALLOWLIST has no existing "
                "directories: local tools will deny every path."
            )


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def main() -> None:
    try:
        settings = Settings()
    except Exception as exc:
        configure_logging("INFO")
        logger.error("Invalid configuration: %s", exc)
        sys.exit(2)
    secrets = [
        s.get_secret_value()
        for s in (
            settings.github_token,
            settings.mcp_auth_token,
            settings.github_oauth_client_secret,
            settings.oauth_jwt_signing_key,
        )
        if s is not None
    ]
    configure_logging(settings.log_level, secrets)
    try:
        server = create_server(settings)
    except (ConfigurationError, ValueError) as exc:
        logger.error("Refusing to start: %s", exc)
        sys.exit(2)

    if settings.transport == "http":
        if not _is_loopback(settings.http_host):
            logger.warning(
                "Binding to non-loopback host %s: make sure TLS terminates in front of this "
                "server and MCP_AUTH_TOKEN is strong.",
                settings.http_host,
            )
        server.run(
            transport="http",
            host=settings.http_host,
            port=settings.http_port,
            path=settings.http_path,
            show_banner=False,
        )
    else:
        server.run(transport="stdio", show_banner=False)


if __name__ == "__main__":
    main()
