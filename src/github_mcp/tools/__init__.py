"""MCP tool registration. Every tool is read-only."""

from typing import Annotated

from mcp.types import ToolAnnotations
from pydantic import Field

REMOTE_READ_ONLY = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True
)
LOCAL_READ_ONLY = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)

Owner = Annotated[
    str, Field(description="Repository owner (user or organization), e.g. 'octocat'.")
]
Repo = Annotated[str, Field(description="Repository name without owner, e.g. 'hello-world'.")]
OptOwner = Annotated[
    str | None, Field(description="GitHub owner. Use with repo; omit when using local_path.")
]
OptRepo = Annotated[
    str | None, Field(description="GitHub repository name. Use with owner; omit for local_path.")
]
LocalPath = Annotated[
    str | None,
    Field(
        description="Path to a local clone inside the server's allowed directories "
        "(absolute, or relative to the first allowed root). Omit for GitHub."
    ),
]
Ref = Annotated[
    str | None,
    Field(description="Branch, tag or commit SHA. Omit (or 'HEAD') for the default branch."),
]

__all__ = [
    "LOCAL_READ_ONLY",
    "REMOTE_READ_ONLY",
    "LocalPath",
    "OptOwner",
    "OptRepo",
    "Owner",
    "Ref",
    "Repo",
]
