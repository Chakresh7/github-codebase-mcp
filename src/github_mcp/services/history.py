"""File history and blame, for GitHub (REST + GraphQL blame) and local git clones."""

from __future__ import annotations

import asyncio
from collections import Counter
from pathlib import Path

from github_mcp.backends.github import CONTENTS_HINT
from github_mcp.errors import GitHubMCPError
from github_mcp.github_client import GitHubClient
from github_mcp.local_repo import file_history as local_file_history
from github_mcp.models import BlameAuthor, CommitRef, FileHistory
from github_mcp.services.repo import commit_ref_from_rest

BLAME_QUERY = """
query($owner: String!, $name: String!, $expr: String!, $path: String!) {
  repository(owner: $owner, name: $name) {
    object(expression: $expr) {
      ... on Commit {
        blame(path: $path) {
          ranges { startingLine endingLine commit { author { name user { login } } } }
        }
      }
    }
  }
}
"""


def _build(
    source: str,
    path: str,
    ref: str | None,
    commits: list[CommitRef],
    blame: list[BlameAuthor] | None,
    notes: list[str],
) -> FileHistory:
    contributors = Counter(c.author or "unknown" for c in commits)
    return FileHistory(
        source=source,
        path=path,
        ref=ref,
        commits=commits,
        total_commits_returned=len(commits),
        contributors=dict(contributors.most_common(15)),
        first_seen=commits[-1].date if commits else None,
        last_modified=commits[0].date if commits else None,
        blame=blame,
        notes=notes,
    )


def blame_from_ranges(ranges: list[dict[str, object]]) -> list[BlameAuthor]:
    counts: Counter[str] = Counter()
    for r in ranges:
        commit = r.get("commit") or {}
        author = (commit.get("author") or {}) if isinstance(commit, dict) else {}
        who = (author.get("user") or {}).get("login") or author.get("name") or "unknown"
        start = int(r.get("startingLine", 0))  # type: ignore[call-overload]
        end = int(r.get("endingLine", 0))  # type: ignore[call-overload]
        counts[who] += max(0, end - start + 1)
    total = sum(counts.values()) or 1
    return [
        BlameAuthor(author=a, lines=n, percent=round(100 * n / total, 1))
        for a, n in counts.most_common(15)
    ]


async def remote_file_history(
    client: GitHubClient,
    owner: str,
    repo: str,
    path: str,
    ref: str | None,
    max_commits: int,
    include_blame: bool,
) -> FileHistory:
    raw = await client.paginate(
        f"/repos/{owner}/{repo}/commits",
        params={"path": path, "sha": ref},
        limit=max_commits,
        owner=owner,
        repo=repo,
        what=f"history of '{path}' in {owner}/{repo}",
        permission_hint=CONTENTS_HINT,
    )
    commits = [commit_ref_from_rest(c) for c in raw]
    notes: list[str] = []
    if not commits:
        notes.append("No commits touch this path at this ref (check the path and ref).")
    blame = None
    if include_blame and commits:
        try:
            data = await client.graphql(
                BLAME_QUERY,
                {"owner": owner, "name": repo, "expr": ref or "HEAD", "path": path},
                owner=owner,
                repo=repo,
                what=f"blame of '{path}'",
            )
            obj = (data.get("repository") or {}).get("object") or {}
            ranges = (obj.get("blame") or {}).get("ranges") or []
            blame = blame_from_ranges(ranges) if ranges else None
        except GitHubMCPError as exc:
            notes.append(f"Blame unavailable: {exc.message}")
    return _build(f"{owner}/{repo}", path, ref, commits, blame, notes)


async def local_history(
    root: Path,
    jail_roots: list[Path],
    file_path: Path,
    rel_display: str,
    ref: str | None,
    max_commits: int,
    include_blame: bool,
) -> FileHistory:
    commits, blame = await asyncio.to_thread(
        local_file_history, root, jail_roots, file_path, ref, max_commits, include_blame
    )
    notes = [] if commits else ["No commits touch this path (untracked file or wrong ref?)."]
    return _build(str(root), rel_display, ref, commits, blame, notes)
