"""MCP prompts: reusable workflows that tell the agent which tools to call and what to produce."""

from typing import Annotated

from fastmcp import FastMCP
from pydantic import Field

from github_mcp.context import AppContext


def _target(owner: str | None, repo: str | None, local_path: str | None) -> tuple[str, str]:
    if local_path:
        return f"the local clone at `{local_path}`", f'local_path="{local_path}"'
    if owner and repo:
        return f"`{owner}/{repo}`", f'owner="{owner}", repo="{repo}"'
    return "the repository", "owner=..., repo=... (or local_path=...)"


def register(mcp: FastMCP, ctx: AppContext) -> None:
    @mcp.prompt(tags={"issues"})
    def triage_issue(
        owner: str,
        repo: str,
        issue_number: Annotated[int, Field(description="Issue number to triage.")],
    ) -> str:
        """Structured triage of an issue: type, priority, suggested owner, related files."""
        return f"""Triage issue #{issue_number} in `{owner}/{repo}`.

Steps:
1. Call `summarize_issue(owner="{owner}", repo="{repo}", number={issue_number})`.
2. Pick 1-3 distinctive terms (error messages, function names, file names) from the summary
   and call `search_code` (or `find_symbol_or_definition`) to locate related files.
3. For the most relevant file, call `get_file_history(owner="{owner}", repo="{repo}",
   path=..., include_blame=true)` to see who knows that code.
4. If the summary links PRs, call `summarize_pull_request` on them.

Respond with exactly these sections:
- **Type**: bug | feature | question | docs | chore (with one-line justification)
- **Priority**: P0-P3, with reasoning (impact, users affected, workaround, reactions, staleness)
- **Status**: needs-info / ready / duplicate-candidate / already-fixed (cite evidence)
- **Related files**: paths with one line each on why
- **Suggested assignee**: based on blame/history, clearly marked as a suggestion
- **Next action**: the single most useful next step
Do not invent facts; say "unknown" when the data doesn't show it."""

    @mcp.prompt(tags={"pulls"})
    def pr_review_checklist(
        owner: str,
        repo: str,
        pr_number: Annotated[int, Field(description="Pull request number.")],
    ) -> str:
        """Generate a focused review checklist for a pull request based on what it changes."""
        return f"""Build a review checklist for PR #{pr_number} in `{owner}/{repo}`.

Steps:
1. Call `summarize_pull_request(owner="{owner}", repo="{repo}", number={pr_number})`.
2. Call `get_pull_request(...)` for the full file list if `changed_files` > the summary's top files.
3. Read the 2-3 riskiest changed files with `get_file_content(ref=<head branch>)`.
4. If `touches_dependencies` is flagged, run `analyze_dependencies(owner="{owner}", repo="{repo}",
   ref=<head branch>)`.

Output a Markdown checklist grouped by:
- **Correctness** (specific to the changed code paths)
- **Tests** (are changed behaviours covered? flag `no_test_changes`)
- **Security & safety** (input validation, secrets, permissions, injection)
- **Dependencies & CI** (only if touched)
- **Docs & compatibility** (public API, migrations, breaking changes)
- **Blockers** (failing checks, merge conflicts, unresolved change requests)
Each item must reference concrete files or lines. Keep it under 25 items."""

    @mcp.prompt(tags={"code"})
    def explain_codebase_area(
        target: Annotated[str, Field(description="A path (e.g. 'src/auth/') or a symbol name.")],
        owner: str | None = None,
        repo: str | None = None,
        local_path: str | None = None,
    ) -> str:
        """Explain a directory, file or symbol: purpose, key pieces, data flow, and gotchas."""
        where, args = _target(owner, repo, local_path)
        return f"""Explain `{target}` in {where} to a developer new to this code.

Steps:
1. If `{target}` looks like a path, call `get_repo_structure_summary({args})` and read the
   key files under it (`get_file_content` / `read_local_file`). If it looks like a symbol, call
   `find_symbol_or_definition(symbol="{target}", {args})` and read the definition with ~80
   lines of context.
2. Search for usages (`search_code` / `search_local_code`) to see how it is called.
3. Optionally call `get_file_history` on the main file to note recent changes.

Explain:
- **Purpose**: what problem it solves, in 2-3 sentences
- **Key components**: files/classes/functions and their responsibilities
- **Flow**: how data/control moves through it (entry points → outputs)
- **Dependencies**: what it relies on and what relies on it
- **Gotchas**: non-obvious behaviour, TODOs, recent churn
Cite file paths (and line numbers when known) for every claim."""

    @mcp.prompt(tags={"onboarding"})
    def onboarding_summary(
        owner: str | None = None,
        repo: str | None = None,
        local_path: str | None = None,
    ) -> str:
        """High-level 'what is this repo and how do I start contributing' guide."""
        where, args = _target(owner, repo, local_path)
        remote = bool(owner and repo)
        extra = (
            f"""3. Call `get_repo_overview(owner="{owner}", repo="{repo}")` and
   `list_issues(owner="{owner}", repo="{repo}", labels=["good first issue"], limit=10)`."""
            if remote
            else f'3. Call `index_local_repo(path="{local_path}")` for git info and recent commits.'
        )
        return f"""Write an onboarding guide for {where}.

Steps:
1. Call `get_repo_structure_summary({args})`.
2. Call `analyze_dependencies({args})`.
{extra}
4. Read README and CONTRIBUTING (and any setup docs) from the key files.

Produce:
- **What it is**: one paragraph
- **Tech stack**: languages, frameworks, key dependencies
- **Architecture map**: main directories and their roles, entry points
- **Getting started**: install / build / test / run commands found in the docs or manifests
  (say clearly when a command is inferred rather than documented)
- **How to contribute**: conventions, CI checks, where tests live
- **Good first tasks**: concrete suggestions (issues if available)"""
