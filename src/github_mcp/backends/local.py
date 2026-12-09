"""Local cloned-repository backend."""

from __future__ import annotations

import asyncio
import posixpath
from pathlib import Path

from github_mcp.backends.base import TreeEntry
from github_mcp.local_repo import read_text_file, search_files, walk_tree
from github_mcp.security import LocalPathJail, normalize_repo_path


class LocalBackend:
    def __init__(self, root: Path, jail: LocalPathJail, search_timeout: float = 15.0) -> None:
        self.root = root
        self.jail = jail
        self.search_timeout = search_timeout
        self._tree: tuple[list[TreeEntry], bool] | None = None

    @property
    def source(self) -> str:
        return str(self.root)

    def invalidate(self) -> None:
        """Forget the cached tree so the next call re-walks the filesystem."""
        self._tree = None

    async def list_tree(self) -> tuple[list[TreeEntry], bool]:
        if self._tree is None:
            self._tree = await asyncio.to_thread(walk_tree, self.root)
        return self._tree

    async def read_text(self, path: str, max_bytes: int = 1_000_000) -> str | None:
        rel = normalize_repo_path(path)
        target = self.root / rel
        try:
            resolved = target.resolve(strict=True)
        except OSError:
            return None
        if not resolved.is_relative_to(self.root) or not resolved.is_file():
            return None
        return await asyncio.to_thread(read_text_file, resolved, max_bytes)

    async def candidate_files(self, symbol: str, extensions: set[str], limit: int) -> list[str]:
        outcome = await search_files(
            self.root,
            self.root,
            symbol,
            regex=False,
            case_sensitive=True,
            max_results=max(limit * 5, 50),
            context=0,
            timeout=self.search_timeout,
        )
        seen: list[str] = []
        for m in outcome.matches:
            ext = posixpath.splitext(m.path)[1].lower()
            if extensions and ext not in extensions:
                continue
            if m.path not in seen:
                seen.append(m.path)
            if len(seen) >= limit:
                break
        return seen
