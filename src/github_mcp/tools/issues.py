"""Issue tools."""

from typing import Annotated, Literal

from fastmcp import FastMCP
from pydantic import Field

from github_mcp.context import AppContext
from github_mcp.errors import InvalidInputError, tool_errors
from github_mcp.models import IssueDetail, IssueList, IssueSummary
from github_mcp.services import issues as issue_service
from github_mcp.tools import REMOTE_READ_ONLY, Owner, Repo

IssueNumber = Annotated[int, Field(ge=1, description="Issue number, e.g. 42.")]


def register(mcp: FastMCP, ctx: AppContext) -> None:
    @mcp.tool(annotations=REMOTE_READ_ONLY, tags={"github", "issues"})
    @tool_errors
    async def list_issues(
        owner: Owner,
        repo: Repo,
        state: Literal["open", "closed", "all"] = "open",
        labels: Annotated[
            list[str] | None,
            Field(
                description="Only issues that have ALL of these labels, e.g. ['bug'].",
                max_length=10,
            ),
        ] = None,
        sort: Literal["created", "updated", "comments"] = "updated",
        limit: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> IssueList:
        """List issues in a GitHub repository (pull requests are excluded).

        Each item has its number, title, state, author, labels, assignees, comment count,
        timestamps and URL, newest first by the chosen sort. Use get_issue for the full thread
        or summarize_issue for a triage-ready digest.
        """
        client, owner, repo = ctx.check_repo(owner, repo)
        for label in labels or []:
            if not label.strip() or len(label) > 100 or "," in label:
                raise InvalidInputError(f"Invalid label {label!r}.")
        return await issue_service.list_issues(client, owner, repo, state, labels, sort, limit)

    @mcp.tool(annotations=REMOTE_READ_ONLY, tags={"github", "issues"})
    @tool_errors
    async def get_issue(
        owner: Owner,
        repo: Repo,
        number: IssueNumber,
        max_comments: Annotated[int, Field(ge=0, le=100)] = 30,
    ) -> IssueDetail:
        """Get one issue with its body and the first comments (long bodies are truncated).

        Use it when you need the actual discussion text. For a compact, ranked digest
        (key comments, linked PRs, staleness, signals) use summarize_issue.
        """
        client, owner, repo = ctx.check_repo(owner, repo)
        return await issue_service.get_issue(client, owner, repo, number, max_comments)

    @mcp.tool(annotations=REMOTE_READ_ONLY, tags={"github", "issues"})
    @tool_errors
    async def summarize_issue(owner: Owner, repo: Repo, number: IssueNumber) -> IssueSummary:
        """Summarize an issue for triage in one GraphQL call.

        Returns a body excerpt, labels and assignees, participants, age and days since the
        last update, a stale flag (open with no update for 90+ days), whether a maintainer
        replied, key comments (most reacted plus the latest maintainer replies), linked
        issues/PRs (cross-references and 'fixes #N'), and heuristic signals such as
        has_repro_or_code, stack_trace, question, feature_request and contributor_friendly.
        Built deterministically from issue data, with no LLM inside the server.
        """
        client, owner, repo = ctx.check_repo(owner, repo)
        return await issue_service.summarize_issue(client, owner, repo, number)
