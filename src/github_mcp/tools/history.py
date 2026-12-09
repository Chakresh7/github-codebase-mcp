"""Git history / blame tool."""

from typing import Annotated

from fastmcp import FastMCP
from pydantic import Field

from github_mcp.context import AppContext
from github_mcp.errors import InvalidInputError, tool_errors
from github_mcp.models import FileHistory
from github_mcp.security import normalize_repo_path, validate_ref
from github_mcp.services.history import local_history, remote_file_history
from github_mcp.tools import LocalPath, OptOwner, OptRepo, Ref
from github_mcp.tools._register import hybrid_tool


def register(mcp: FastMCP, ctx: AppContext) -> None:
    @hybrid_tool(mcp, ctx, tags={"history"})
    @tool_errors
    async def get_file_history(
        path: Annotated[
            str, Field(description="File (or directory) path relative to the repository root.")
        ],
        owner: OptOwner = None,
        repo: OptRepo = None,
        local_path: LocalPath = None,
        ref: Ref = None,
        max_commits: Annotated[int, Field(ge=1, le=100)] = 20,
        include_blame: Annotated[
            bool, Field(description="Also compute line ownership by author (files only).")
        ] = False,
    ) -> FileHistory:
        """Show the git history of a file (GitHub repo via owner+repo, or local_path).

        Returns recent commits touching the path (sha, author, date, message), contributor
        counts, first seen / last modified dates in the returned window and, with
        include_blame, the share of current lines owned by each author (git blame).
        Use it to find who knows a piece of code, why it changed recently, or how active it is.
        """
        clean = normalize_repo_path(path)
        if not clean:
            raise InvalidInputError("A path is required.", suggestion="e.g. 'src/server.py'")
        clean_ref = validate_ref(ref)
        if local_path:
            if owner or repo:
                raise InvalidInputError("Pass either owner+repo or local_path, not both.")
            root = ctx.jail.resolve(local_path, must_be_dir=True)
            target = ctx.jail.resolve_within(root, clean)
            return await local_history(
                root, list(ctx.jail.roots), target, clean, clean_ref, max_commits, include_blame
            )
        if not owner or not repo:
            raise InvalidInputError("Specify owner and repo (GitHub) or local_path (local clone).")
        client, owner, repo = ctx.check_repo(owner, repo)
        return await remote_file_history(
            client, owner, repo, clean, clean_ref, max_commits, include_blame
        )
