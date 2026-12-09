"""Code search & symbol tools."""

from typing import Annotated

from fastmcp import FastMCP
from pydantic import Field

from github_mcp.context import AppContext
from github_mcp.errors import tool_errors
from github_mcp.models import SearchResult, SymbolResult
from github_mcp.security import normalize_repo_path
from github_mcp.services import code as code_service
from github_mcp.tools import REMOTE_READ_ONLY, LocalPath, OptOwner, OptRepo, Owner, Ref, Repo
from github_mcp.tools._register import hybrid_tool


def register(mcp: FastMCP, ctx: AppContext) -> None:
    if ctx.github is not None:

        @mcp.tool(annotations=REMOTE_READ_ONLY, tags={"github", "code"})
        @tool_errors
        async def search_code(
            owner: Owner,
            repo: Repo,
            query: Annotated[
                str,
                Field(
                    description="Search terms. GitHub qualifiers like language:python, "
                    "extension:ts, filename:config are allowed; repo:/org:/user: "
                    "are not (scope comes from owner/repo)."
                ),
            ],
            path: Annotated[
                str | None, Field(description="Restrict to files under this directory.")
            ] = None,
            max_results: Annotated[int, Field(ge=1, le=100)] = 20,
        ) -> SearchResult:
            """Search code in a GitHub repository with GitHub code search.

            Returns matching file paths with highlighted text fragments and links. Limits:
            GitHub only indexes the default branch, gives no line numbers, and allows about 10
            searches per minute. Follow up with get_file_content to read exact lines, or run
            (where the server allows local access) search_local_code on a clone for exact,
            line-numbered, regex-capable search.
            """
            client, owner, repo = ctx.check_repo(owner, repo)
            clean_path = normalize_repo_path(path) or None
            return await code_service.search_code(
                client, owner, repo, query, clean_path, max_results
            )

    @hybrid_tool(mcp, ctx, tags={"code"})
    @tool_errors
    async def find_symbol_or_definition(
        symbol: Annotated[
            str,
            Field(
                description="Identifier to locate: function, class, type, method or constant, "
                "e.g. 'UserService', 'parse_config', 'Router.handle'."
            ),
        ],
        owner: OptOwner = None,
        repo: OptRepo = None,
        local_path: LocalPath = None,
        language: Annotated[
            str | None,
            Field(
                description="Optional language filter: python, javascript, typescript, go, "
                "rust, java, kotlin, csharp, ruby, php, c, cpp, swift."
            ),
        ] = None,
        ref: Ref = None,
        max_results: Annotated[int, Field(ge=1, le=50)] = 20,
    ) -> SymbolResult:
        """Find where a symbol is defined (GitHub repo via owner+repo, or local_path).

        Finds files that mention the name, then matches language-aware definition patterns
        (def/class/func/fn/interface/type/const…). Returns file, line number, kind and the
        signature line, with type definitions ranked first. Detection is regex based, so
        unusual formatting can be missed. For GitHub repos the candidate search covers the
        default branch only.
        """
        backend = ctx.resolve_target(owner, repo, local_path, ref)
        return await code_service.find_symbol(backend, symbol, language, max_results)
