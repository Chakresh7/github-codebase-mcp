"""Repository-level tools: overview, directory listing, file content."""

from typing import Annotated

from fastmcp import FastMCP
from pydantic import Field

from github_mcp.context import AppContext
from github_mcp.errors import tool_errors
from github_mcp.models import FileContent, RepoContents, RepoOverview
from github_mcp.security import normalize_repo_path, validate_ref
from github_mcp.services import repo as repo_service
from github_mcp.tools import REMOTE_READ_ONLY, Owner, Ref, Repo


def register(mcp: FastMCP, ctx: AppContext) -> None:
    @mcp.tool(annotations=REMOTE_READ_ONLY, tags={"github", "repo"})
    @tool_errors
    async def get_repo_overview(owner: Owner, repo: Repo) -> RepoOverview:
        """Get a one-call overview of a GitHub repository.

        Returns description, default branch, primary language and language mix (% of bytes),
        topics, stars/forks/watchers, open issue and open PR counts (issues exclude PRs),
        license, size, visibility, archived/fork flags, creation and last push time, and the
        latest release.

        Use this first when you start working with an unfamiliar repository, before browsing
        files. For layout/architecture use get_repo_structure_summary instead.
        """
        client, owner, repo = ctx.check_repo(owner, repo)
        return await repo_service.get_repo_overview(client, owner, repo)

    @mcp.tool(annotations=REMOTE_READ_ONLY, tags={"github", "repo"})
    @tool_errors
    async def list_repo_contents(
        owner: Owner,
        repo: Repo,
        path: Annotated[
            str, Field(description="Directory path relative to the repo root; '' for the root.")
        ] = "",
        ref: Ref = None,
        limit: Annotated[int, Field(ge=1, le=1000, description="Max entries returned.")] = 300,
    ) -> RepoContents:
        """List the files and folders in one directory of a GitHub repository (not recursive).

        Directories are listed first, each entry with its type and size in bytes. Use it to
        browse step by step; for a whole-repo outline use get_repo_structure_summary, and to
        read a file use get_file_content.
        """
        client, owner, repo = ctx.check_repo(owner, repo)
        return await repo_service.list_repo_contents(
            client, owner, repo, normalize_repo_path(path), validate_ref(ref), limit
        )

    @mcp.tool(annotations=REMOTE_READ_ONLY, tags={"github", "repo"})
    @tool_errors
    async def get_file_content(
        owner: Owner,
        repo: Repo,
        path: Annotated[
            str, Field(description="File path relative to the repo root, e.g. 'src/app.py'.")
        ],
        ref: Ref = None,
        start_line: Annotated[int, Field(ge=1, description="First line to return (1-based).")] = 1,
        max_lines: Annotated[
            int, Field(ge=1, le=2000, description="Max lines to return (capped by server config).")
        ] = 300,
        include_last_commit: Annotated[
            bool,
            Field(description="Also fetch the last commit touching this file (1 extra API call)."),
        ] = False,
    ) -> FileContent:
        """Read a file from a GitHub repository, in line windows for large files.

        Returns the content plus metadata: language, size, total_lines, the returned
        start/end lines, and `next_start_line` when more remains. To page through a large
        file, call again with start_line=next_start_line. Binary files return is_binary=true
        and no content. Optionally includes the last commit (author, date, message).
        """
        client, owner, repo = ctx.check_repo(owner, repo)
        clean = normalize_repo_path(path)
        if not clean:
            from github_mcp.errors import InvalidInputError

            raise InvalidInputError("A file path is required.", suggestion="e.g. 'README.md'")
        return await repo_service.get_file_content(
            client,
            owner,
            repo,
            clean,
            validate_ref(ref),
            start_line,
            min(max_lines, ctx.settings.max_file_lines),
            ctx.settings.max_file_bytes,
            include_last_commit,
        )
