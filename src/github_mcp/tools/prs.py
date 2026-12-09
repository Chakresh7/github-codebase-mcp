"""Pull request tools."""

from typing import Annotated, Literal

from fastmcp import FastMCP
from pydantic import Field

from github_mcp.context import AppContext
from github_mcp.errors import tool_errors
from github_mcp.models import PullRequestDetail, PullRequestList, PullRequestSummary
from github_mcp.security import validate_ref
from github_mcp.services import prs as pr_service
from github_mcp.tools import REMOTE_READ_ONLY, Owner, Repo

PRNumber = Annotated[int, Field(ge=1, description="Pull request number, e.g. 128.")]


def register(mcp: FastMCP, ctx: AppContext) -> None:
    @mcp.tool(annotations=REMOTE_READ_ONLY, tags={"github", "pulls"})
    @tool_errors
    async def list_pull_requests(
        owner: Owner,
        repo: Repo,
        state: Literal["open", "closed", "all"] = "open",
        base: Annotated[
            str | None, Field(description="Only PRs targeting this base branch.")
        ] = None,
        sort: Literal["created", "updated", "popularity", "long-running"] = "updated",
        limit: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> PullRequestList:
        """List pull requests in a GitHub repository.

        Each item has its number, title, state (open/closed/merged), draft flag, author,
        base/head branches, labels and timestamps.
        """
        client, owner, repo = ctx.check_repo(owner, repo)
        return await pr_service.list_pull_requests(
            client, owner, repo, state, validate_ref(base), sort, limit
        )

    @mcp.tool(annotations=REMOTE_READ_ONLY, tags={"github", "pulls"})
    @tool_errors
    async def get_pull_request(
        owner: Owner,
        repo: Repo,
        number: PRNumber,
        max_files: Annotated[int, Field(ge=0, le=300)] = 100,
    ) -> PullRequestDetail:
        """Get one pull request: description, merge state, branches, totals and the changed files.

        Each changed file comes with its status and line counts. Use summarize_pull_request
        for a review-oriented digest (size class, directory breakdown, reviews, CI checks,
        risk signals).
        """
        client, owner, repo = ctx.check_repo(owner, repo)
        return await pr_service.get_pull_request(client, owner, repo, number, max_files)

    @mcp.tool(annotations=REMOTE_READ_ONLY, tags={"github", "pulls"})
    @tool_errors
    async def summarize_pull_request(
        owner: Owner, repo: Repo, number: PRNumber
    ) -> PullRequestSummary:
        """Summarize a pull request for review in one GraphQL call.

        Returns a size class (XS-XL), changes grouped by directory, the largest files, the
        latest review state per reviewer and the overall review decision, CI checks
        (overall/failing/pending), mergeability, the issues it closes, key comments, and
        signals: draft, no_description, large_change, touches_ci, touches_dependencies,
        includes_tests / no_test_changes, docs_only, failing_checks, merge_conflict, stale.
        """
        client, owner, repo = ctx.check_repo(owner, repo)
        return await pr_service.summarize_pull_request(client, owner, repo, number)
