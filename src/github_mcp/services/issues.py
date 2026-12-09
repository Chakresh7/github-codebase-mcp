"""Issue listing, detail and deterministic summarization."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from github_mcp.errors import NotFoundError
from github_mcp.github_client import GitHubClient
from github_mcp.models import (
    CommentInfo,
    IssueBrief,
    IssueDetail,
    IssueList,
    IssueSummary,
    LinkedItem,
)
from github_mcp.textutil import excerpt

ISSUES_HINT = "'Issues: Read'"
MAINTAINER_ASSOCIATIONS = {"OWNER", "MEMBER", "COLLABORATOR"}
STALE_DAYS = 90

_CLOSES_RE = re.compile(
    r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s+#(\d+)\b", re.IGNORECASE
)
_MENTION_RE = re.compile(r"(?<![\w/&])#(\d+)\b")


# --------------------------------------------------------------------------- shared helpers
def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def days_between(start: str | None, now: datetime) -> int:
    dt = parse_time(start)
    return max(0, (now - dt).days) if dt else 0


def login(node: dict[str, Any] | None) -> str | None:
    return (node or {}).get("login")


def comment_info(
    author: str | None,
    association: str | None,
    created_at: str | None,
    reactions: int,
    body: str | None,
    limit: int = 400,
) -> CommentInfo:
    text, truncated = excerpt(body, limit)
    return CommentInfo(
        author=author,
        author_association=association,
        created_at=created_at,
        reactions=reactions,
        body=text,
        truncated=truncated,
    )


def pick_key_comments(comments: list[CommentInfo], limit: int = 5) -> list[CommentInfo]:
    """Top comments by reactions plus the latest maintainer replies, in chronological order."""
    if not comments:
        return []
    by_reactions = sorted(comments, key=lambda c: c.reactions, reverse=True)[:3]
    maintainers = [c for c in comments if c.author_association in MAINTAINER_ASSOCIATIONS][-2:]
    chosen: list[CommentInfo] = []
    for c in [*by_reactions, *maintainers, comments[-1]]:
        if c not in chosen:
            chosen.append(c)
    chosen.sort(key=lambda c: c.created_at or "")
    return chosen[:limit]


def extract_links(texts: list[str], self_number: int) -> list[LinkedItem]:
    closes: dict[int, LinkedItem] = {}
    mentions: dict[int, LinkedItem] = {}
    for text in texts:
        if not text:
            continue
        for m in _CLOSES_RE.finditer(text):
            n = int(m.group(1))
            if n != self_number:
                closes[n] = LinkedItem(number=n, relation="closes")
        for m in _MENTION_RE.finditer(text):
            n = int(m.group(1))
            if n != self_number and n not in closes:
                mentions[n] = LinkedItem(number=n, relation="mentions")
    return list(closes.values()) + [v for k, v in mentions.items() if k not in closes]


def text_signals(title: str, body: str, labels: list[str]) -> list[str]:
    signals: list[str] = []
    lower = (body or "").lower()
    label_text = " ".join(labels).lower()
    if "```" in (body or "") or "steps to reproduce" in lower or "to reproduce" in lower:
        signals.append("has_repro_or_code")
    if re.search(
        r"traceback \(most recent call last\)|exception|panic:|\bat [\w.$]+\([\w.]+:\d+\)", lower
    ):
        signals.append("stack_trace")
    if re.search(r"\bv?\d+\.\d+(\.\d+)?\b", body or "") and "version" in lower:
        signals.append("version_info")
    if title.strip().endswith("?") or "question" in label_text:
        signals.append("question")
    if "bug" in label_text:
        signals.append("labeled_bug")
    if "feature" in label_text or "enhancement" in label_text:
        signals.append("feature_request")
    if "good first issue" in label_text or "help wanted" in label_text:
        signals.append("contributor_friendly")
    if not (body or "").strip():
        signals.append("empty_description")
    return signals


# --------------------------------------------------------------------------- list / get
def issue_brief(item: dict[str, Any]) -> IssueBrief:
    return IssueBrief(
        number=item["number"],
        title=item.get("title", ""),
        state=item.get("state", ""),
        author=login(item.get("user")),
        labels=[lbl["name"] for lbl in item.get("labels", []) if isinstance(lbl, dict)],
        assignees=[a["login"] for a in item.get("assignees", []) or []],
        comments=item.get("comments", 0),
        created_at=item.get("created_at"),
        updated_at=item.get("updated_at"),
        url=item.get("html_url"),
    )


async def list_issues(
    client: GitHubClient,
    owner: str,
    repo: str,
    state: str,
    labels: list[str] | None,
    sort: str,
    limit: int,
) -> IssueList:
    params: dict[str, Any] = {"state": state, "sort": sort, "direction": "desc"}
    if labels:
        params["labels"] = ",".join(labels)
    raw = await client.paginate(
        f"/repos/{owner}/{repo}/issues",
        params=params,
        limit=min(300, limit * 3),
        owner=owner,
        repo=repo,
        what=f"issues of {owner}/{repo}",
        permission_hint=ISSUES_HINT,
    )
    items = [issue_brief(i) for i in raw if "pull_request" not in i][:limit]
    return IssueList(repo=f"{owner}/{repo}", state=state, count=len(items), items=items)


async def get_issue(
    client: GitHubClient, owner: str, repo: str, number: int, max_comments: int
) -> IssueDetail:
    kw: dict[str, Any] = {"owner": owner, "repo": repo, "permission_hint": ISSUES_HINT}
    item = await client.get(
        f"/repos/{owner}/{repo}/issues/{number}", what=f"issue #{number} in {owner}/{repo}", **kw
    )
    if "pull_request" in item:
        raise NotFoundError(
            f"#{number} in {owner}/{repo} is a pull request, not an issue.",
            suggestion="Use get_pull_request for pull requests.",
        )
    comments_raw: list[dict[str, Any]] = []
    if item.get("comments") and max_comments > 0:
        comments_raw = await client.paginate(
            f"/repos/{owner}/{repo}/issues/{number}/comments",
            limit=max_comments,
            what=f"comments on #{number}",
            **kw,
        )
    body, body_truncated = excerpt(item.get("body"), 4000)
    return IssueDetail(
        repo=f"{owner}/{repo}",
        number=number,
        title=item.get("title", ""),
        state=item.get("state", ""),
        state_reason=item.get("state_reason"),
        author=login(item.get("user")),
        labels=[lbl["name"] for lbl in item.get("labels", []) if isinstance(lbl, dict)],
        assignees=[a["login"] for a in item.get("assignees", []) or []],
        milestone=(item.get("milestone") or {}).get("title"),
        created_at=item.get("created_at"),
        updated_at=item.get("updated_at"),
        closed_at=item.get("closed_at"),
        url=item.get("html_url"),
        body=body,
        body_truncated=body_truncated,
        comment_count=item.get("comments", 0),
        comments=[
            comment_info(
                login(c.get("user")),
                c.get("author_association"),
                c.get("created_at"),
                (c.get("reactions") or {}).get("total_count", 0),
                c.get("body"),
                limit=1200,
            )
            for c in comments_raw
        ],
    )


# --------------------------------------------------------------------------- summary
ISSUE_SUMMARY_QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    issue(number: $number) {
      number title state stateReason body url createdAt updatedAt closedAt
      author { login } authorAssociation
      labels(first: 20) { nodes { name } }
      assignees(first: 10) { nodes { login } }
      reactions { totalCount }
      comments(first: 100) {
        totalCount
        nodes { author { login } authorAssociation body createdAt reactions { totalCount } }
      }
      timelineItems(first: 50, itemTypes: [CROSS_REFERENCED_EVENT, CONNECTED_EVENT]) {
        nodes {
          __typename
          ... on CrossReferencedEvent {
            source {
              __typename
              ... on Issue { number title state }
              ... on PullRequest { number title state }
            }
          }
          ... on ConnectedEvent {
            subject {
              __typename
              ... on Issue { number title state }
              ... on PullRequest { number title state }
            }
          }
        }
      }
    }
  }
}
"""


def _timeline_links(nodes: list[dict[str, Any]], self_number: int) -> list[LinkedItem]:
    out: list[LinkedItem] = []
    for node in nodes or []:
        ref = node.get("source") or node.get("subject") or {}
        if not ref.get("number") or ref["number"] == self_number:
            continue
        kind = {"Issue": "issue", "PullRequest": "pull_request"}.get(
            ref.get("__typename", ""), "unknown"
        )
        relation = "closes" if node.get("__typename") == "ConnectedEvent" else "cross_reference"
        out.append(
            LinkedItem(
                number=ref["number"],
                kind=kind,  # type: ignore[arg-type]
                title=ref.get("title"),
                state=(ref.get("state") or "").lower() or None,
                relation=relation,
            )
        )
    return out


def merge_links(primary: list[LinkedItem], secondary: list[LinkedItem]) -> list[LinkedItem]:
    seen: dict[int, LinkedItem] = {}
    for item in primary + secondary:
        if item.number not in seen:
            seen[item.number] = item
        elif seen[item.number].kind == "unknown" and item.kind != "unknown":
            seen[item.number] = item.model_copy(update={"relation": seen[item.number].relation})
    return list(seen.values())[:25]


def summarize_issue_data(
    repo_slug: str, issue: dict[str, Any], now: datetime | None = None
) -> IssueSummary:
    now = now or datetime.now(UTC)
    number = issue["number"]
    labels = [n["name"] for n in (issue.get("labels") or {}).get("nodes", [])]
    comment_nodes = (issue.get("comments") or {}).get("nodes", [])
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
    author = login(issue.get("author"))
    participants: list[str] = []
    for name in [author, *[c.author for c in comments]]:
        if name and name not in participants:
            participants.append(name)
    body = issue.get("body") or ""
    texts = [body, *[c.get("body") or "" for c in comment_nodes]]
    links = merge_links(
        _timeline_links((issue.get("timelineItems") or {}).get("nodes", []), number),
        extract_links(texts, number),
    )
    state = (issue.get("state") or "").lower()
    since_update = days_between(issue.get("updatedAt"), now)
    body_excerpt, _ = excerpt(body, 800)
    return IssueSummary(
        repo=repo_slug,
        number=number,
        title=issue.get("title", ""),
        state=state
        + (
            f" ({issue['stateReason'].lower()})"
            if issue.get("stateReason") and state == "closed"
            else ""
        ),
        url=issue.get("url"),
        author=author,
        labels=labels,
        assignees=[a["login"] for a in (issue.get("assignees") or {}).get("nodes", [])],
        age_days=days_between(issue.get("createdAt"), now),
        days_since_update=since_update,
        is_stale=state == "open" and since_update >= STALE_DAYS,
        participants=participants,
        comment_count=(issue.get("comments") or {}).get("totalCount", len(comments)),
        reactions=(issue.get("reactions") or {}).get("totalCount", 0),
        body_excerpt=body_excerpt,
        key_comments=pick_key_comments(comments),
        maintainer_responded=any(
            c.author_association in MAINTAINER_ASSOCIATIONS and c.author != author for c in comments
        ),
        linked=links,
        signals=text_signals(issue.get("title", ""), body, labels),
    )


async def summarize_issue(client: GitHubClient, owner: str, repo: str, number: int) -> IssueSummary:
    data = await client.graphql(
        ISSUE_SUMMARY_QUERY,
        {"owner": owner, "name": repo, "number": number},
        owner=owner,
        repo=repo,
        what=f"issue #{number} in {owner}/{repo}",
    )
    issue = (data.get("repository") or {}).get("issue")
    if not issue:
        raise NotFoundError(
            f"Issue #{number} was not found in {owner}/{repo} (it may be a pull request).",
            suggestion="Use summarize_pull_request for pull requests, or check the number.",
        )
    return summarize_issue_data(f"{owner}/{repo}", issue)
