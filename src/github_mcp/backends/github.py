"""GitHub API backend."""

from __future__ import annotations

import base64
import posixpath
from typing import Any
from urllib.parse import quote

from github_mcp.backends.base import MAX_TREE_ENTRIES, TreeEntry
from github_mcp.errors import NotFoundError
from github_mcp.github_client import GitHubClient
from github_mcp.textutil import decode_text, is_binary

CONTENTS_HINT = "'Contents: Read'"


def contents_path(owner: str, repo: str, path: str) -> str:
    return (
        f"/repos/{owner}/{repo}/contents/{quote(path)}"
        if path
        else (f"/repos/{owner}/{repo}/contents")
    )


class GitHubBackend:
    def __init__(self, client: GitHubClient, owner: str, repo: str, ref: str | None) -> None:
        self.client = client
        self.owner = owner
        self.repo = repo
        self.ref = ref

    @property
    def source(self) -> str:
        return f"{self.owner}/{self.repo}" + (f"@{self.ref}" if self.ref else "")

    def _kw(self) -> dict[str, Any]:
        return {"owner": self.owner, "repo": self.repo, "permission_hint": CONTENTS_HINT}

    async def list_tree(self) -> tuple[list[TreeEntry], bool]:
        ref = quote(self.ref or "HEAD", safe="")
        data = await self.client.get(
            f"/repos/{self.owner}/{self.repo}/git/trees/{ref}",
            params={"recursive": "1"},
            what=f"file tree of {self.source}",
            **self._kw(),
        )
        entries: list[TreeEntry] = []
        for item in data.get("tree", []):
            kind = item.get("type")
            if kind == "blob":
                entries.append(TreeEntry(path=item["path"], type="file", size=item.get("size")))
            elif kind == "tree":
                entries.append(TreeEntry(path=item["path"], type="dir"))
        truncated = bool(data.get("truncated")) or len(entries) > MAX_TREE_ENTRIES
        return entries[:MAX_TREE_ENTRIES], truncated

    async def fetch_file(self, path: str) -> dict[str, Any]:
        """Raw contents API response for a file (raises NotFoundError for dirs)."""
        data = await self.client.get(
            contents_path(self.owner, self.repo, path),
            params={"ref": self.ref},
            what=f"file '{path}' in {self.source}",
            **self._kw(),
        )
        if isinstance(data, list):
            raise NotFoundError(
                f"'{path}' is a directory in {self.source}.",
                suggestion="Use list_repo_contents to browse directories.",
            )
        if not isinstance(data, dict):
            raise NotFoundError(f"'{path}' is not a regular file in {self.source}.")
        return data

    async def read_bytes(self, path: str, meta: dict[str, Any] | None = None) -> bytes:
        meta = meta or await self.fetch_file(path)
        if meta.get("type") != "file":
            raise NotFoundError(f"'{path}' is a {meta.get('type')} in {self.source}, not a file.")
        content = meta.get("content")
        if content and meta.get("encoding") == "base64":
            return base64.b64decode(content)
        # Files of 1-100 MB come back without inline content; fetch raw.
        raw = await self.client.get(
            contents_path(self.owner, self.repo, path),
            params={"ref": self.ref},
            accept="application/vnd.github.raw+json",
            what=f"raw file '{path}' in {self.source}",
            **self._kw(),
        )
        return raw.encode("utf-8") if isinstance(raw, str) else bytes(raw or b"")

    async def read_text(self, path: str, max_bytes: int = 1_000_000) -> str | None:
        try:
            meta = await self.fetch_file(path)
        except NotFoundError:
            return None
        if (meta.get("size") or 0) > max_bytes:
            return None
        data = await self.read_bytes(path, meta)
        if is_binary(data):
            return None
        return decode_text(data)

    async def candidate_files(self, symbol: str, extensions: set[str], limit: int) -> list[str]:
        q = f'"{symbol}" repo:{self.owner}/{self.repo}'
        data = await self.client.get(
            "/search/code",
            params={"q": q, "per_page": 50},
            what=f"code search in {self.owner}/{self.repo}",
            owner=self.owner,
            repo=self.repo,
            permission_hint=CONTENTS_HINT,
        )
        paths: list[str] = []
        for item in data.get("items", []):
            path = item.get("path", "")
            if extensions and posixpath.splitext(path)[1].lower() not in extensions:
                continue
            if path not in paths:
                paths.append(path)
            if len(paths) >= limit:
                break
        return paths
