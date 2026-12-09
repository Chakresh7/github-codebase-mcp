"""The backend abstraction that lets analysis services run on GitHub or local repos."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

MAX_TREE_ENTRIES = 20_000


@dataclass(frozen=True)
class TreeEntry:
    path: str  # POSIX, relative to repo root
    type: Literal["file", "dir"]
    size: int | None = None


class RepoBackend(Protocol):
    """Read-only view of a repository."""

    @property
    def source(self) -> str:
        """Human label: 'owner/repo@ref' or the local root path."""
        ...

    async def list_tree(self) -> tuple[list[TreeEntry], bool]:
        """Every file and directory (capped at MAX_TREE_ENTRIES); returns (entries, truncated)."""
        ...

    async def read_text(self, path: str, max_bytes: int = 1_000_000) -> str | None:
        """Text of a file, or None when missing, binary or too large."""
        ...

    async def candidate_files(self, symbol: str, extensions: set[str], limit: int) -> list[str]:
        """Paths likely to mention ``symbol`` (used for definition lookup)."""
        ...
