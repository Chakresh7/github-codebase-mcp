"""Agent-readable errors.

Every expected failure is raised as a :class:`GitHubMCPError` carrying a stable
``code``, a human message and a concrete ``suggestion``. The ``tool_errors``
decorator turns these into FastMCP ``ToolError`` so the agent sees the full text,
while unexpected exceptions are logged and masked.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, ParamSpec, TypeVar

from fastmcp.exceptions import ToolError

logger = logging.getLogger("github_mcp.errors")

P = ParamSpec("P")
R = TypeVar("R")


class GitHubMCPError(Exception):
    code = "error"
    default_suggestion = ""

    def __init__(
        self,
        message: str,
        *,
        suggestion: str | None = None,
        status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.suggestion = suggestion if suggestion is not None else self.default_suggestion
        self.status = status

    def render(self) -> str:
        parts = [f"[{self.code}]"]
        if self.status is not None:
            parts.append(f"(HTTP {self.status})")
        parts.append(self.message)
        text = " ".join(parts)
        if self.suggestion:
            text += f" Suggestion: {self.suggestion}"
        return text

    def __str__(self) -> str:
        return self.render()


class InvalidInputError(GitHubMCPError):
    code = "invalid_input"


class AccessDeniedError(GitHubMCPError):
    """The server's own authorization policy (allowlists) rejected the request."""

    code = "access_denied"


class AuthenticationError(GitHubMCPError):
    code = "authentication_failed"
    default_suggestion = (
        "Check that GITHUB_TOKEN (or the GitHub App credentials) is set, not expired and not "
        "revoked, then restart the server."
    )


class PermissionDeniedError(GitHubMCPError):
    code = "insufficient_permissions"


class NotFoundError(GitHubMCPError):
    code = "not_found"


class RateLimitError(GitHubMCPError):
    code = "rate_limited"

    def __init__(
        self,
        message: str,
        *,
        reset_at: datetime | None = None,
        suggestion: str | None = None,
        status: int | None = None,
    ) -> None:
        self.reset_at = reset_at
        if suggestion is None:
            if reset_at is not None:
                wait = max(0, int((reset_at - datetime.now(UTC)).total_seconds()))
                suggestion = (
                    f"Rate limit resets at {reset_at.isoformat()} (in ~{wait}s). Wait, use local "
                    "repository tools (search_local_code) meanwhile, or use an authenticated token."
                )
            else:
                suggestion = "Wait a minute before retrying, and reduce request volume."
        super().__init__(message, suggestion=suggestion, status=status)


class UpstreamError(GitHubMCPError):
    code = "upstream_error"
    default_suggestion = "GitHub returned an unexpected error; retry shortly."


class LocalRepoError(GitHubMCPError):
    code = "local_repo_error"


def tool_errors(fn: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
    """Convert domain errors into agent-readable ``ToolError``; log and mask the rest."""

    @functools.wraps(fn)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return await fn(*args, **kwargs)
        except GitHubMCPError as exc:
            logger.info("tool %s failed: %s", fn.__name__, exc.code)
            raise ToolError(exc.render()) from exc
        except ToolError:
            raise
        except Exception as exc:
            logger.exception("unexpected error in tool %s", fn.__name__)
            raise ToolError(
                "[internal_error] An unexpected server error occurred. "
                "Suggestion: retry; if it persists check the server logs."
            ) from exc

    return wrapper


def error_details(exc: GitHubMCPError) -> dict[str, Any]:
    return {
        "code": exc.code,
        "message": exc.message,
        "suggestion": exc.suggestion,
        "status": exc.status,
    }
