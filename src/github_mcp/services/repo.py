"""Repository overview, directory listing and file reading."""

from __future__ import annotations

from typing import Any

from github_mcp.backends.github import CONTENTS_HINT, GitHubBackend, contents_path
from github_mcp.errors import NotFoundError
from github_mcp.github_client import GitHubClient
from github_mcp.models import (
    CommitRef,
    ContentEntry,
    FileContent,
    ReleaseInfo,
    RepoContents,
    RepoOverview,
)
from github_mcp.textutil import decode_text, detect_language, is_binary, window_lines

OVERVIEW_QUERY = """
query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) {
    nameWithOwner description url homepageUrl
    defaultBranchRef { name }
    primaryLanguage { name }
    languages(first: 10, orderBy: {field: SIZE, direction: DESC}) {
      totalSize edges { size node { name } }
    }
    repositoryTopics(first: 20) { nodes { topic { name } } }
    stargazerCount forkCount
    watchers { totalCount }
    issues(states: OPEN) { totalCount }
    pullRequests(states: OPEN) { totalCount }
    licenseInfo { spdxId name }
    diskUsage visibility isArchived isFork createdAt pushedAt
    latestRelease { tagName name publishedAt }
  }
}
"""


def overview_from_graphql(repo: dict[str, Any]) -> RepoOverview:
    langs = repo.get("languages") or {}
    total = langs.get("totalSize") or 0
    languages = {
        e["node"]["name"]: round(100 * e["size"] / total, 1)
        for e in langs.get("edges", [])
        if total
    }
    lic = repo.get("licenseInfo") or {}
    release = repo.get("latestRelease")
    return RepoOverview(
        full_name=repo["nameWithOwner"],
        description=repo.get("description"),
        url=repo["url"],
        homepage=repo.get("homepageUrl") or None,
        default_branch=(repo.get("defaultBranchRef") or {}).get("name", ""),
        primary_language=(repo.get("primaryLanguage") or {}).get("name"),
        languages=languages,
        topics=[n["topic"]["name"] for n in (repo.get("repositoryTopics") or {}).get("nodes", [])],
        stars=repo.get("stargazerCount", 0),
        forks=repo.get("forkCount", 0),
        watchers=(repo.get("watchers") or {}).get("totalCount", 0),
        open_issues=(repo.get("issues") or {}).get("totalCount", 0),
        open_pull_requests=(repo.get("pullRequests") or {}).get("totalCount", 0),
        license=lic.get("spdxId")
        if lic.get("spdxId") not in (None, "NOASSERTION")
        else lic.get("name"),
        size_kb=repo.get("diskUsage") or 0,
        visibility=(repo.get("visibility") or "").lower() or None,
        archived=bool(repo.get("isArchived")),
        is_fork=bool(repo.get("isFork")),
        created_at=repo.get("createdAt"),
        pushed_at=repo.get("pushedAt"),
        latest_release=ReleaseInfo(
            tag=release["tagName"],
            name=release.get("name"),
            published_at=release.get("publishedAt"),
        )
        if release
        else None,
    )


async def get_repo_overview(client: GitHubClient, owner: str, repo: str) -> RepoOverview:
    data = await client.graphql(
        OVERVIEW_QUERY,
        {"owner": owner, "name": repo},
        owner=owner,
        repo=repo,
        what=f"repository {owner}/{repo}",
    )
    node = data.get("repository")
    if not node:
        raise NotFoundError(
            f"Repository {owner}/{repo} was not found, or the token has no access to it.",
            suggestion="Check the spelling; private repos need the token to be granted access.",
        )
    return overview_from_graphql(node)


async def list_repo_contents(
    client: GitHubClient, owner: str, repo: str, path: str, ref: str | None, limit: int
) -> RepoContents:
    data = await client.get(
        contents_path(owner, repo, path),
        params={"ref": ref},
        owner=owner,
        repo=repo,
        what=f"'{path or '/'}' in {owner}/{repo}",
        permission_hint=CONTENTS_HINT,
    )
    items = data if isinstance(data, list) else [data]
    entries = []
    for item in items:
        kind = item.get("type", "file")
        if kind not in ("file", "dir", "symlink", "submodule"):
            kind = "file"
        entries.append(
            ContentEntry(
                name=item.get("name", ""),
                path=item.get("path", ""),
                type=kind,
                size=item.get("size") if kind == "file" else None,
            )
        )
    entries.sort(key=lambda e: (e.type != "dir", e.name.lower()))
    return RepoContents(
        repo=f"{owner}/{repo}",
        path=path,
        ref=ref,
        entries=entries[:limit],
        total_entries=len(entries),
        truncated=len(entries) > limit,
    )


def build_file_content(
    *,
    source: str,
    path: str,
    ref: str | None,
    data: bytes,
    size: int,
    start_line: int,
    max_lines: int,
    last_commit: CommitRef | None = None,
) -> FileContent:
    language = detect_language(path)
    if is_binary(data):
        return FileContent(
            source=source,
            path=path,
            ref=ref,
            language=language,
            size_bytes=size,
            total_lines=0,
            start_line=0,
            end_line=0,
            truncated=False,
            next_start_line=None,
            is_binary=True,
            content="",
            last_commit=last_commit,
        )
    text = decode_text(data)
    window = window_lines(text, start_line=start_line, max_lines=max_lines)
    return FileContent(
        source=source,
        path=path,
        ref=ref,
        language=language,
        size_bytes=size,
        total_lines=window.total_lines,
        start_line=window.start_line,
        end_line=window.end_line,
        truncated=window.truncated or len(data) < size,
        next_start_line=window.next_start_line,
        content=window.content,
        last_commit=last_commit,
    )


async def last_commit_for_path(
    client: GitHubClient, owner: str, repo: str, path: str, ref: str | None
) -> CommitRef | None:
    commits = await client.get(
        f"/repos/{owner}/{repo}/commits",
        params={"path": path, "sha": ref, "per_page": 1},
        owner=owner,
        repo=repo,
        what=f"history of '{path}'",
        permission_hint=CONTENTS_HINT,
    )
    if not commits:
        return None
    return commit_ref_from_rest(commits[0])


def commit_ref_from_rest(c: dict[str, Any]) -> CommitRef:
    commit = c.get("commit", {})
    author = commit.get("author") or {}
    login = (c.get("author") or {}).get("login")
    return CommitRef(
        sha=c.get("sha", "")[:12],
        author=login or author.get("name"),
        date=author.get("date") or (commit.get("committer") or {}).get("date"),
        message=(commit.get("message") or "").splitlines()[0] if commit.get("message") else "",
    )


async def get_file_content(
    client: GitHubClient,
    owner: str,
    repo: str,
    path: str,
    ref: str | None,
    start_line: int,
    max_lines: int,
    max_bytes: int,
    include_last_commit: bool,
) -> FileContent:
    backend = GitHubBackend(client, owner, repo, ref)
    meta = await backend.fetch_file(path)
    size = int(meta.get("size") or 0)
    if meta.get("type") != "file":
        raise NotFoundError(f"'{path}' is a {meta.get('type')}, not a file.")
    if size > max_bytes * 20:
        # Don't download huge blobs (generated files, datasets): report metadata only.
        return FileContent(
            source=f"{owner}/{repo}",
            path=path,
            ref=ref,
            language=detect_language(path),
            size_bytes=size,
            total_lines=0,
            start_line=0,
            end_line=0,
            truncated=True,
            next_start_line=None,
            content=f"[file too large to display: {size} bytes; use a local clone]",
        )
    data = await backend.read_bytes(path, meta)
    last = (
        await last_commit_for_path(client, owner, repo, path, ref) if include_last_commit else None
    )
    return build_file_content(
        source=f"{owner}/{repo}",
        path=path,
        ref=ref,
        data=data,
        size=size,
        start_line=start_line,
        max_lines=max_lines,
        last_commit=last,
    )
