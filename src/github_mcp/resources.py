"""MCP resources: lightweight, cacheable, read-only context documents (JSON)."""

import os
import re
from collections.abc import Awaitable, Callable

from fastmcp import FastMCP
from fastmcp.exceptions import ResourceError
from fastmcp.resources import ResourceSecurity
from pydantic import BaseModel

from github_mcp.context import AppContext
from github_mcp.errors import GitHubMCPError
from github_mcp.security import normalize_repo_path
from github_mcp.services import repo as repo_service
from github_mcp.services.deps import analyze_dependencies
from github_mcp.services.structure import summarize_structure


def uri_path_to_local(path: str) -> str:
    """Turn the path part of ``local://...`` into a filesystem path.

    URI parsing can mangle Windows drive letters (``C:/x`` arrives as ``/C/x`` or ``C/x``),
    so both forms are accepted. POSIX paths get their leading slash back.
    """
    p = path.replace("\\", "/").lstrip("/")
    if os.name == "nt":
        m = re.match(r"^([A-Za-z])(?::|/|$)/?(.*)$", p)
        if m:
            return f"{m.group(1)}:/{m.group(2)}"
    return "/" + p


async def _render(make: Callable[[], Awaitable[BaseModel]]) -> str:
    try:
        model = await make()
    except GitHubMCPError as exc:
        raise ResourceError(exc.render()) from exc
    return model.model_dump_json(indent=2, exclude_none=True)


def register(mcp: FastMCP, ctx: AppContext) -> None:
    if ctx.github is not None:

        @mcp.resource(
            "repo://{owner}/{repo}/overview",
            name="repo_overview",
            description="Repository overview (same data as get_repo_overview).",
            mime_type="application/json",
        )
        async def repo_overview(owner: str, repo: str) -> str:
            async def make() -> BaseModel:
                client, o, r = ctx.check_repo(owner, repo)
                return await repo_service.get_repo_overview(client, o, r)

            return await _render(make)

        @mcp.resource(
            "repo://{owner}/{repo}/tree",
            name="repo_tree_root",
            description="Root directory listing of a repository.",
            mime_type="application/json",
        )
        async def repo_tree_root(owner: str, repo: str) -> str:
            async def make() -> BaseModel:
                client, o, r = ctx.check_repo(owner, repo)
                return await repo_service.list_repo_contents(client, o, r, "", None, 1000)

            return await _render(make)

        @mcp.resource(
            "repo://{owner}/{repo}/tree/{path*}",
            name="repo_tree",
            description="Directory listing at a path (default branch).",
            mime_type="application/json",
        )
        async def repo_tree(owner: str, repo: str, path: str) -> str:
            async def make() -> BaseModel:
                client, o, r = ctx.check_repo(owner, repo)
                return await repo_service.list_repo_contents(
                    client, o, r, normalize_repo_path(path), None, 1000
                )

            return await _render(make)

        @mcp.resource(
            "repo://{owner}/{repo}/file/{path*}",
            name="repo_file",
            description="File content (first window of lines, default branch) with metadata.",
            mime_type="application/json",
        )
        async def repo_file(owner: str, repo: str, path: str) -> str:
            async def make() -> BaseModel:
                client, o, r = ctx.check_repo(owner, repo)
                return await repo_service.get_file_content(
                    client,
                    o,
                    r,
                    normalize_repo_path(path),
                    None,
                    1,
                    ctx.settings.max_file_lines,
                    ctx.settings.max_file_bytes,
                    False,
                )

            return await _render(make)

    if ctx.local_enabled:

        @mcp.resource(
            "local://{path*}/summary",
            name="local_repo_summary",
            description="Structure + dependency summary of a local clone inside the allowed "
            "roots, e.g. local:///home/me/src/project/summary.",
            mime_type="application/json",
            # Absolute paths are expected here; LocalPathJail does the confinement.
            security=ResourceSecurity(reject_absolute_paths=False),
        )
        async def local_summary(path: str) -> str:
            async def make() -> BaseModel:
                backend = ctx.local_backend(uri_path_to_local(path))
                structure = await summarize_structure(backend, max_depth=2)
                deps = await analyze_dependencies(backend)
                return _LocalSummary(
                    structure=structure.model_dump(),
                    dependencies={
                        "ecosystems": deps.ecosystems,
                        "total": deps.total_dependencies,
                        "risk_counts": deps.risk_counts,
                    },
                )

            return await _render(make)


class _LocalSummary(BaseModel):
    structure: dict[str, object]
    dependencies: dict[str, object]
