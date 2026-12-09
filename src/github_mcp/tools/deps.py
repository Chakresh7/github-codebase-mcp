"""Dependency and structure tools (work on GitHub repos and local clones)."""

from typing import Annotated

from fastmcp import FastMCP
from pydantic import Field

from github_mcp.context import AppContext
from github_mcp.errors import tool_errors
from github_mcp.models import DependencyReport, StructureSummary
from github_mcp.services.deps import analyze_dependencies as analyze
from github_mcp.services.structure import summarize_structure
from github_mcp.tools import LocalPath, OptOwner, OptRepo, Ref
from github_mcp.tools._register import hybrid_tool


def register(mcp: FastMCP, ctx: AppContext) -> None:
    @hybrid_tool(mcp, ctx, tags={"dependencies"})
    @tool_errors
    async def analyze_dependencies(
        owner: OptOwner = None,
        repo: OptRepo = None,
        local_path: LocalPath = None,
        ref: Ref = None,
    ) -> DependencyReport:
        """Analyze dependency manifests (GitHub repo via owner+repo, or local_path).

        Finds and parses package.json, pyproject.toml (PEP 621, Poetry, dependency groups),
        requirements*.txt, go.mod and Cargo.toml anywhere in the repo, skipping vendored
        folders. Each dependency is listed with its version spec, its kind
        (runtime/dev/optional/build) and risk flags: unpinned, unbounded_range,
        vcs_or_url_source, local_path, pre_1_0, pseudo_version. Each manifest also gets a
        no_lockfile flag when it has no lockfile, and packages with different version specs
        across manifests are reported as conflicts. The risk checks are offline rules: no
        registry or advisory lookups.
        """
        backend = ctx.resolve_target(owner, repo, local_path, ref)
        return await analyze(backend)

    @hybrid_tool(mcp, ctx, tags={"structure"})
    @tool_errors
    async def get_repo_structure_summary(
        owner: OptOwner = None,
        repo: OptRepo = None,
        local_path: LocalPath = None,
        ref: Ref = None,
        max_depth: Annotated[
            int, Field(ge=1, le=6, description="Depth of the directory outline.")
        ] = 3,
    ) -> StructureSummary:
        """Give a high-level architecture view (GitHub repo via owner+repo, or local_path).

        Returns file and directory totals, a language breakdown by file count, top-level
        directories with file counts and guessed roles (source, tests, docs, CI, infra…), a
        directory-only outline down to max_depth, likely entry points, key files (README,
        LICENSE, CONTRIBUTING, manifests), test locations, CI configs, container/deploy
        files and docs. Ideal for orienting yourself in a new codebase.
        """
        backend = ctx.resolve_target(owner, repo, local_path, ref)
        return await summarize_structure(backend, max_depth)
