"""Local cloned-repository tools (no GitHub API calls, no rate limits)."""

import asyncio
from typing import Annotated

from fastmcp import FastMCP
from pydantic import Field

from github_mcp.context import AppContext
from github_mcp.errors import InvalidInputError, tool_errors
from github_mcp.local_repo import git_info, read_file_bytes, ripgrep_path, search_files
from github_mcp.models import FileContent, LocalRepoIndex, SearchResult
from github_mcp.services.deps import analyze_dependencies
from github_mcp.services.repo import build_file_content
from github_mcp.services.structure import summarize_structure
from github_mcp.tools import LOCAL_READ_ONLY

RepoPath = Annotated[
    str,
    Field(
        description="Local repository directory inside the allowed roots (absolute, or "
        "relative to the first allowed root)."
    ),
]


def register(mcp: FastMCP, ctx: AppContext) -> None:
    @mcp.tool(annotations=LOCAL_READ_ONLY, tags={"local"})
    @tool_errors
    async def index_local_repo(path: RepoPath) -> LocalRepoIndex:
        """Index a local clone and return an orientation summary.

        Covers git info (current branch, HEAD commit, remotes with credentials stripped,
        dirty flag, recent commits), a structure summary (languages, top-level dirs, entry
        points, tests, CI, docs) and the dependency ecosystems. The tree is cached briefly so
        follow-up local calls are fast. Use it as the first call on a cloned repository; it
        costs no GitHub API quota.
        """
        backend = ctx.local_backend(path)
        backend.invalidate()  # re-index on explicit request
        structure = await summarize_structure(backend, max_depth=3)
        deps = await analyze_dependencies(backend)
        info = await asyncio.to_thread(git_info, backend.root, list(ctx.jail.roots))
        return LocalRepoIndex(
            root=str(backend.root),
            is_git_repo=info.is_git,
            branch=info.branch,
            head=info.head,
            remotes=info.remotes,
            dirty=info.dirty,
            recent_commits=info.recent,
            structure=structure,
            dependency_ecosystems=deps.ecosystems,
            dependency_count=deps.total_dependencies,
            search_backend="ripgrep" if ripgrep_path() else "python",
        )

    @mcp.tool(annotations=LOCAL_READ_ONLY, tags={"local", "code"})
    @tool_errors
    async def search_local_code(
        path: RepoPath,
        query: Annotated[str, Field(description="Text to find (literal by default).")],
        regex: Annotated[bool, Field(description="Treat query as a regular expression.")] = False,
        case_sensitive: bool = False,
        sub_path: Annotated[
            str | None, Field(description="Limit to this sub-directory, relative to path.")
        ] = None,
        glob: Annotated[
            str | None,
            Field(description="Only files matching this glob, e.g. '*.py' or 'src/**/*.ts'."),
        ] = None,
        max_results: Annotated[int, Field(ge=1, le=200)] = 30,
        context_lines: Annotated[int, Field(ge=0, le=10)] = 2,
    ) -> SearchResult:
        """Search a local clone and get exact line numbers with surrounding context.

        Uses ripgrep when installed, otherwise a built-in search; both honor .gitignore and
        skip binary, vendored and very large files. Each match carries its path, line number
        and a snippet in which '>' marks the matching line. Works on any branch you have
        checked out, with no API rate limits.
        """
        backend = ctx.local_backend(path)
        search_dir = ctx.jail.resolve_within(backend.root, sub_path) if sub_path else backend.root
        if not search_dir.is_dir():
            raise InvalidInputError(f"sub_path {sub_path!r} is not a directory.")
        outcome = await search_files(
            backend.root,
            search_dir,
            query,
            regex=regex,
            case_sensitive=case_sensitive,
            glob=glob,
            max_results=max_results,
            context=context_lines,
            timeout=ctx.settings.local_search_timeout_seconds,
        )
        return SearchResult(
            source=str(backend.root),
            query=query,
            backend=outcome.backend,
            total_count=len(outcome.matches),
            matches=outcome.matches,
            truncated=outcome.truncated,
            notes=outcome.notes,
        )

    @mcp.tool(annotations=LOCAL_READ_ONLY, tags={"local"})
    @tool_errors
    async def read_local_file(
        path: Annotated[
            str,
            Field(
                description="File path inside the allowed roots (absolute, or relative to the "
                "first allowed root)."
            ),
        ],
        start_line: Annotated[int, Field(ge=1)] = 1,
        max_lines: Annotated[int, Field(ge=1, le=2000)] = 300,
    ) -> FileContent:
        """Read a file from a local clone in line windows (same format as get_file_content).

        Returns language, size, total_lines and `next_start_line` for paging through large
        files. Binary files return is_binary=true and no content. Access is limited to the
        server's allowed directories, and symlinks that point outside them are refused.
        """
        target = ctx.jail.resolve(path, must_be_dir=False)
        limit = ctx.settings.max_file_bytes * 5
        data, size = await asyncio.to_thread(read_file_bytes, target, limit)
        roots = [r for r in ctx.jail.roots if target.is_relative_to(r)]
        root = max(roots, key=lambda r: len(r.parts)) if roots else target.parent
        return build_file_content(
            source=str(root),
            path=target.relative_to(root).as_posix(),
            ref=None,
            data=data,
            size=size,
            start_line=start_line,
            max_lines=min(max_lines, ctx.settings.max_file_lines),
        )
