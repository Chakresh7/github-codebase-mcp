"""Pull request listing, detail and deterministic summarization."""

from __future__ import annotations

import posixpath
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any, Literal

from github_mcp.errors import NotFoundError
from github_mcp.github_client import GitHubClient
from github_mcp.models import (
    ChangedFile,
    CheckSummary,
    DirectoryChange,
    LinkedItem,
    PullRequestBrief,
    PullRequestDetail,
    PullRequestList,
    PullRequestSummary,
    ReviewState,
)
from github_mcp.services.issues import (
    comment_info,
    days_between,
    extract_links,
    login,
    merge_links,
    pick_key_comments,
)
from github_mcp.textutil import excerpt

PRS_HINT = "'Pull requests: Read'"
DEP_MANIFESTS = {
    "package.json",
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "requirements.txt",
    "pyproject.toml",
    "poetry.lock",
    "uv.lock",
    "Pipfile",
    "Pipfile.lock",
    "go.mod",
    "go.sum",
    "Cargo.toml",
    "Cargo.lock",
    "Gemfile",
    "Gemfile.lock",
    "pom.xml",
    "build.gradle",
    "composer.json",
}


def pr_brief(item: dict[str, Any]) -> PullRequestBrief:
    return PullRequestBrief(
        number=item["number"],
        title=item.get("title", ""),
        state="merged" if item.get("merged_at") else item.get("state", ""),
        draft=bool(item.get("draft")),
        author=login(item.get("user")),
        base=(item.get("base") or {}).get("ref"),
        head=(item.get("head") or {}).get("ref"),
        labels=[lbl["name"] for lbl in item.get("labels", []) if isinstance(lbl, dict)],
        created_at=item.get("created_at"),
        updated_at=item.get("updated_at"),
        merged_at=item.get("merged_at"),
        url=item.get("html_url"),
    )


async def list_pull_requests(
    client: GitHubClient,
    owner: str,
    repo: str,
    state: str,
    base: str | None,
    sort: str,
    limit: int,
) -> PullRequestList:
    raw = await client.paginate(
        f"/repos/{owner}/{repo}/pulls",
        params={"state": state, "base": base, "sort": sort, "direction": "desc"},
        limit=limit,
        owner=owner,
        repo=repo,
        what=f"pull requests of {owner}/{repo}",
        permission_hint=PRS_HINT,
    )
    items = [pr_brief(p) for p in raw][:limit]
    return PullRequestList(repo=f"{owner}/{repo}", state=state, count=len(items), items=items)


async def get_pull_request(
    client: GitHubClient, owner: str, repo: str, number: int, max_files: int
) -> PullRequestDetail:
    kw: dict[str, Any] = {"owner": owner, "repo": repo, "permission_hint": PRS_HINT}
    pr = await client.get(
        f"/repos/{owner}/{repo}/pulls/{number}", what=f"pull request #{number}", **kw
    )
    files_raw: list[dict[str, Any]] = []
    if max_files > 0:
        files_raw = await client.paginate(
            f"/repos/{owner}/{repo}/pulls/{number}/files",
            limit=max_files,
            what=f"files of pull request #{number}",
            **kw,
        )
    body, body_truncated = excerpt(pr.get("body"), 4000)
    changed = int(pr.get("changed_files", len(files_raw)))
    return PullRequestDetail(
        repo=f"{owner}/{repo}",
        number=number,
        title=pr.get("title", ""),
        state="merged" if pr.get("merged") else pr.get("state", ""),
        draft=bool(pr.get("draft")),
        merged=bool(pr.get("merged")),
        mergeable_state=pr.get("mergeable_state"),
        author=login(pr.get("user")),
        base=(pr.get("base") or {}).get("ref", ""),
        head=(pr.get("head") or {}).get("ref", ""),
        labels=[lbl["name"] for lbl in pr.get("labels", []) if isinstance(lbl, dict)],
        requested_reviewers=[r["login"] for r in pr.get("requested_reviewers", []) or []],
        created_at=pr.get("created_at"),
        updated_at=pr.get("updated_at"),
        merged_at=pr.get("merged_at"),
        url=pr.get("html_url"),
        body=body,
        body_truncated=body_truncated,
        commits=pr.get("commits", 0),
        additions=pr.get("additions", 0),
        deletions=pr.get("deletions", 0),
        changed_files=changed,
        files=[
            ChangedFile(
                path=f.get("filename", ""),
                status=f.get("status", ""),
                additions=f.get("additions", 0),
                deletions=f.get("deletions", 0),
            )
            for f in files_raw
        ],
        files_truncated=changed > len(files_raw),
    )


# --------------------------------------------------------------------------- summary
PR_SUMMARY_QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      number title state isDraft body url createdAt updatedAt mergedAt
      author { login }
      baseRefName headRefName
      additions deletions changedFiles
      commits(last: 1) {
        totalCount
        nodes { commit { statusCheckRollup {
          state
          contexts(first: 100) { nodes {
            __typename
            ... on CheckRun { name status conclusion }
            ... on StatusContext { context state }
          } }
        } } }
      }
      mergeable reviewDecision
      reviews(last: 50) { nodes { author { login } state submittedAt } }
      files(first: 100) { nodes { path additions deletions changeType } }
      closingIssuesReferences(first: 10) { nodes { number title state } }
      comments(last: 50) {
        totalCount
        nodes { author { login } authorAssociation body createdAt reactions { totalCount } }
      }
    }
  }
}
"""

_FAILING_CONCLUSIONS = {"FAILURE", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE"}


def size_class(lines_changed: int) -> Literal["XS", "S", "M", "L", "XL"]:
    if lines_changed < 10:
        return "XS"
    if lines_changed < 100:
        return "S"
    if lines_changed < 500:
        return "M"
    if lines_changed < 1000:
        return "L"
    return "XL"


def summarize_checks(commits: dict[str, Any]) -> CheckSummary:
    nodes = commits.get("nodes") or []
    if not nodes:
        return CheckSummary()
    rollup = ((nodes[-1].get("commit") or {}).get("statusCheckRollup")) or {}
    if not rollup:
        return CheckSummary(overall=None)
    contexts = (rollup.get("contexts") or {}).get("nodes", [])
    failing: list[str] = []
    pending: list[str] = []
    for ctx in contexts:
        if ctx.get("__typename") == "CheckRun":
            name = ctx.get("name", "check")
            if ctx.get("status") != "COMPLETED":
                pending.append(name)
            elif ctx.get("conclusion") in _FAILING_CONCLUSIONS:
                failing.append(name)
        else:
            name = ctx.get("context", "status")
            state = ctx.get("state")
            if state in ("FAILURE", "ERROR"):
                failing.append(name)
            elif state in ("PENDING", "EXPECTED"):
                pending.append(name)
    return CheckSummary(
        overall=(rollup.get("state") or "").lower() or None,
        total=len(contexts),
        failing=failing,
        pending=pending,
    )


def latest_reviews(nodes: list[dict[str, Any]]) -> list[ReviewState]:
    latest: dict[str, ReviewState] = {}
    for review in nodes:
        who = login(review.get("author")) or "ghost"
        state = review.get("state", "")
        current = latest.get(who)
        # A plain comment should not mask an earlier approval/change request.
        if current and state == "COMMENTED" and current.state != "COMMENTED":
            continue
        latest[who] = ReviewState(reviewer=who, state=state, submitted_at=review.get("submittedAt"))
    return list(latest.values())


def group_by_directory(files: list[ChangedFile], depth: int = 2) -> list[DirectoryChange]:
    groups: dict[str, list[ChangedFile]] = defaultdict(list)
    for f in files:
        directory = posixpath.dirname(f.path)
        parts = directory.split("/") if directory else []
        key = "/".join(parts[:depth]) or "(root)"
        groups[key].append(f)
    out = [
        DirectoryChange(
            directory=k,
            files=len(v),
            additions=sum(f.additions for f in v),
            deletions=sum(f.deletions for f in v),
        )
        for k, v in groups.items()
    ]
    out.sort(key=lambda d: d.additions + d.deletions, reverse=True)
    return out


def _is_test_path(path: str) -> bool:
    p = path.lower()
    name = posixpath.basename(p)
    return (
        "/test" in f"/{p}"
        or "__tests__" in p
        or name.startswith("test_")
        or name.endswith(
            (
                "_test.go",
                "_test.py",
                ".test.ts",
                ".test.js",
                ".spec.ts",
                ".spec.js",
                ".test.tsx",
                ".spec.tsx",
                "test.java",
                "tests.cs",
            )
        )
    )


def pr_signals(
    pr: dict[str, Any], files: list[ChangedFile], checks: CheckSummary, since_update: int
) -> list[str]:
    signals: list[str] = []
    paths = [f.path for f in files]
    if pr.get("isDraft"):
        signals.append("draft")
    if not (pr.get("body") or "").strip():
        signals.append("no_description")
    if (pr.get("additions", 0) + pr.get("deletions", 0)) >= 1000 or pr.get("changedFiles", 0) > 50:
        signals.append("large_change")
    if any(
        p.startswith(".github/workflows/") or p in (".gitlab-ci.yml", "Jenkinsfile") for p in paths
    ):
        signals.append("touches_ci")
    if any(posixpath.basename(p) in DEP_MANIFESTS for p in paths):
        signals.append("touches_dependencies")
    tests = [p for p in paths if _is_test_path(p)]
    code = [p for p in paths if not _is_test_path(p) and not p.endswith((".md", ".txt", ".rst"))]
    if tests:
        signals.append("includes_tests")
    elif code:
        signals.append("no_test_changes")
    if paths and all(p.endswith((".md", ".rst", ".txt")) or p.startswith("docs/") for p in paths):
        signals.append("docs_only")
    if checks.failing:
        signals.append("failing_checks")
    if pr.get("mergeable") == "CONFLICTING":
        signals.append("merge_conflict")
    if (pr.get("state") or "") == "OPEN" and since_update >= 30:
        signals.append("stale")
    return signals


def summarize_pr_data(
    repo_slug: str, pr: dict[str, Any], now: datetime | None = None
) -> PullRequestSummary:
    now = now or datetime.now(UTC)
    number = pr["number"]
    files = [
        ChangedFile(
            path=n.get("path", ""),
            status=(n.get("changeType") or "").lower(),
            additions=n.get("additions", 0),
            deletions=n.get("deletions", 0),
        )
        for n in (pr.get("files") or {}).get("nodes", [])
    ]
    checks = summarize_checks(pr.get("commits") or {})
    comment_nodes = (pr.get("comments") or {}).get("nodes", [])
    comments = [
        comment_info(
            login(c.get("author")),
            c.get("authorAssociation"),
            c.get("createdAt"),
            (c.get("reactions") or {}).get("totalCount", 0),
            c.get("body"),
        )
        for c in comment_nodes
    ]
    closing = [
        LinkedItem(
            number=n["number"],
            kind="issue",
            title=n.get("title"),
            state=(n.get("state") or "").lower() or None,
            relation="closes",
        )
        for n in (pr.get("closingIssuesReferences") or {}).get("nodes", [])
    ]
    body = pr.get("body") or ""
    text_links = [link for link in extract_links([body], number) if link.relation == "closes"]
    state = (pr.get("state") or "").lower()
    body_excerpt, _ = excerpt(body, 800)
    since_update = days_between(pr.get("updatedAt"), now)
    return PullRequestSummary(
        repo=repo_slug,
        number=number,
        title=pr.get("title", ""),
        state=state,
        draft=bool(pr.get("isDraft")),
        url=pr.get("url"),
        author=login(pr.get("author")),
        base=pr.get("baseRefName", ""),
        head=pr.get("headRefName", ""),
        size_class=size_class(pr.get("additions", 0) + pr.get("deletions", 0)),
        additions=pr.get("additions", 0),
        deletions=pr.get("deletions", 0),
        changed_files=pr.get("changedFiles", len(files)),
        commits=(pr.get("commits") or {}).get("totalCount", 0),
        changes_by_directory=group_by_directory(files)[:15],
        top_files=sorted(files, key=lambda f: f.additions + f.deletions, reverse=True)[:10],
        review_decision=(pr.get("reviewDecision") or "").lower() or None,
        reviews=latest_reviews((pr.get("reviews") or {}).get("nodes", [])),
        checks=checks,
        mergeable=(pr.get("mergeable") or "").lower() or None,
        closes_issues=merge_links(closing, text_links),
        body_excerpt=body_excerpt,
        key_comments=pick_key_comments(comments),
        age_days=days_between(pr.get("createdAt"), now),
        signals=pr_signals(pr, files, checks, since_update),
    )


async def summarize_pull_request(
    client: GitHubClient, owner: str, repo: str, number: int
) -> PullRequestSummary:
    data = await client.graphql(
        PR_SUMMARY_QUERY,
        {"owner": owner, "name": repo, "number": number},
        owner=owner,
        repo=repo,
        what=f"pull request #{number} in {owner}/{repo}",
    )
    pr = (data.get("repository") or {}).get("pullRequest")
    if not pr:
        raise NotFoundError(
            f"Pull request #{number} was not found in {owner}/{repo}.",
            suggestion="Check the number; use summarize_issue for issues.",
        )
    return summarize_pr_data(f"{owner}/{repo}", pr)
