"""Input validation and authorization policy.

* ``validate_*`` functions reject malformed owner/repo/ref/path values.
* :class:`RepoAuthorizer` enforces the ``ALLOWED_REPOS`` allowlist.
* :class:`LocalPathJail` confines filesystem access to ``LOCAL_PATH_ALLOWLIST``
  roots, resolving symlinks so that links cannot escape the jail.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterable
from pathlib import Path, PurePosixPath

from github_mcp.errors import AccessDeniedError, InvalidInputError

_OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_REPO_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_REF_FORBIDDEN = re.compile(r"(\.\.|[\s~^:?*\[\\]|@\{|//|\.lock$|^/|/$|^-)")


def validate_owner(owner: str) -> str:
    owner = (owner or "").strip()
    if not _OWNER_RE.match(owner):
        raise InvalidInputError(
            f"Invalid GitHub owner {owner!r}.",
            suggestion="Owners are 1-39 characters: letters, digits and single hyphens "
            "(e.g. 'octocat').",
        )
    return owner


def validate_repo(repo: str) -> str:
    repo = (repo or "").strip()
    if repo.endswith(".git"):
        repo = repo[:-4]
    if not _REPO_RE.match(repo) or repo in {".", ".."}:
        raise InvalidInputError(
            f"Invalid repository name {repo!r}.",
            suggestion="Repository names use letters, digits, '.', '-' and '_' "
            "(e.g. 'hello-world').",
        )
    return repo


def validate_ref(ref: str | None) -> str | None:
    """Validate a branch/tag/sha. ``None``/``""``/``HEAD`` mean the default branch."""
    if ref is None:
        return None
    ref = ref.strip()
    if ref in {"", "HEAD"}:
        return None
    if len(ref) > 255 or _CONTROL_RE.search(ref) or _REF_FORBIDDEN.search(ref):
        raise InvalidInputError(
            f"Invalid git ref {ref!r}.",
            suggestion="Pass a branch name, tag or commit SHA such as 'main', 'v1.2.0' "
            "or 'a1b2c3d'; omit it for the default branch.",
        )
    return ref


def normalize_repo_path(path: str | None) -> str:
    """Normalize a path *inside* a repository to a clean relative POSIX path.

    Rejects absolute paths, drive letters and any ``..`` segment.
    """
    if path is None:
        return ""
    raw = path.strip().replace("\\", "/")
    if _CONTROL_RE.search(raw):
        raise InvalidInputError("Path contains control characters.")
    if raw.startswith("/") and raw.strip("/") == "":
        return ""
    if raw.startswith(("/", "~")) or re.match(r"^[A-Za-z]:", raw):
        raise InvalidInputError(
            f"Path {path!r} must be relative to the repository root.",
            suggestion="Use a path like 'src/app.py' (no leading '/', drive letter or '~').",
        )
    parts = PurePosixPath(raw).parts
    if any(part == ".." for part in parts):
        raise InvalidInputError(
            f"Path {path!r} contains '..'. Path traversal is not allowed.",
            suggestion="Use a path relative to the repository root without '..' segments.",
        )
    cleaned = posixpath.normpath(raw) if raw else ""
    return "" if cleaned in {".", ""} else cleaned.strip("/")


def parse_repo_slug(value: str) -> tuple[str, str]:
    if value.count("/") != 1:
        raise InvalidInputError(f"Expected 'owner/repo', got {value!r}.")
    owner, repo = value.split("/")
    return validate_owner(owner), validate_repo(repo)


class RepoAuthorizer:
    """Enforces the repository allowlist.

    Entries are ``owner/repo`` (exact) or ``owner/*`` (every repo of that owner).
    Matching is case-insensitive, as GitHub names are.
    """

    def __init__(self, allowed: Iterable[str], enforce: bool = True) -> None:
        self.enforce = enforce
        self._exact: set[str] = set()
        self._owners: set[str] = set()
        for entry in allowed:
            entry = entry.strip().lower()
            if not entry:
                continue
            if entry.count("/") != 1:
                raise ValueError(
                    f"Invalid ALLOWED_REPOS entry {entry!r}: use owner/repo or owner/*"
                )
            owner, repo = entry.split("/")
            validate_owner(owner)
            if repo == "*":
                self._owners.add(owner)
            else:
                if "*" in repo:
                    raise ValueError(
                        f"Invalid ALLOWED_REPOS entry {entry!r}: only a bare '*' wildcard is "
                        "supported for the repo part."
                    )
                validate_repo(repo)
                self._exact.add(f"{owner}/{repo}")

    @property
    def entries(self) -> list[str]:
        return sorted(self._exact | {f"{o}/*" for o in self._owners})

    def is_allowed(self, owner: str, repo: str) -> bool:
        if not self.enforce:
            return True
        owner_l, repo_l = owner.lower(), repo.lower()
        return owner_l in self._owners or f"{owner_l}/{repo_l}" in self._exact

    def check(self, owner: str, repo: str) -> tuple[str, str]:
        """Validate and authorize ``owner/repo``; returns the cleaned pair."""
        owner = validate_owner(owner)
        repo = validate_repo(repo)
        if self.is_allowed(owner, repo):
            return owner, repo
        if not self._exact and not self._owners:
            raise AccessDeniedError(
                f"Repository {owner}/{repo} is not allowed: the repository allowlist is empty, "
                "so all GitHub repositories are denied.",
                suggestion="Ask the server operator to set ALLOWED_REPOS (e.g. "
                f"'{owner}/{repo}' or '{owner}/*'), or set ENFORCE_REPO_ALLOWLIST=false.",
            )
        raise AccessDeniedError(
            f"Repository {owner}/{repo} is not in this server's allowlist.",
            suggestion=f"Allowed repositories: {', '.join(self.entries)}. Ask the operator to "
            "add it to ALLOWED_REPOS if access is needed.",
        )


class LocalPathJail:
    """Confines local filesystem access to allowlisted root directories."""

    def __init__(self, roots: Iterable[str], enabled: bool = True) -> None:
        self.enabled = enabled
        self.roots: list[Path] = []
        for root in roots:
            p = Path(root).expanduser()
            try:
                self.roots.append(p.resolve(strict=True))
            except (OSError, RuntimeError):
                # A missing root is not fatal; it just can't be used.
                continue

    def _deny(self, message: str) -> AccessDeniedError:
        if not self.enabled:
            return AccessDeniedError(
                "Local filesystem access is disabled on this server.",
                suggestion="Use the GitHub tools instead, or ask the operator to set "
                "ALLOW_LOCAL_PATHS=true and LOCAL_PATH_ALLOWLIST.",
            )
        if not self.roots:
            return AccessDeniedError(
                f"{message} No local directories are allowlisted.",
                suggestion="Ask the operator to set LOCAL_PATH_ALLOWLIST to the directories "
                "that hold your cloned repositories.",
            )
        return AccessDeniedError(
            message,
            suggestion="Allowed roots: " + ", ".join(str(r) for r in self.roots),
        )

    def resolve(self, path: str, *, must_be_dir: bool | None = None) -> Path:
        """Resolve ``path`` (absolute, or relative to the first root) inside the jail."""
        if not self.enabled or not self.roots:
            raise self._deny("Local path access denied.")
        if not path or _CONTROL_RE.search(path):
            raise InvalidInputError(
                "A non-empty local path without control characters is required."
            )
        candidate = Path(path).expanduser()
        if not candidate.is_absolute():
            candidate = self.roots[0] / candidate
        try:
            resolved = candidate.resolve(strict=True)
        except FileNotFoundError as exc:
            raise InvalidInputError(
                f"Local path {path!r} does not exist.",
                suggestion=f"Check the path; relative paths are resolved against {self.roots[0]}.",
            ) from exc
        except (OSError, RuntimeError) as exc:
            raise InvalidInputError(f"Local path {path!r} cannot be resolved: {exc}") from exc
        if not any(resolved == root or resolved.is_relative_to(root) for root in self.roots):
            raise self._deny(f"Local path {path!r} is outside the allowed directories.")
        if must_be_dir is True and not resolved.is_dir():
            raise InvalidInputError(f"Local path {path!r} is not a directory.")
        if must_be_dir is False and not resolved.is_file():
            raise InvalidInputError(f"Local path {path!r} is not a regular file.")
        return resolved

    def resolve_within(self, root: Path, relative: str | None) -> Path:
        """Resolve a repo-relative path under an already-jailed ``root``."""
        rel = normalize_repo_path(relative)
        target = (root / rel) if rel else root
        try:
            resolved = target.resolve(strict=True)
        except FileNotFoundError as exc:
            raise InvalidInputError(
                f"Path {relative!r} does not exist in {root}.",
                suggestion="Use list/search tools to find the correct path.",
            ) from exc
        if not (resolved == root or resolved.is_relative_to(root)):
            raise self._deny(f"Path {relative!r} resolves outside the repository (symlink?).")
        if not any(resolved == r or resolved.is_relative_to(r) for r in self.roots):
            raise self._deny(f"Path {relative!r} resolves outside the allowed directories.")
        return resolved
