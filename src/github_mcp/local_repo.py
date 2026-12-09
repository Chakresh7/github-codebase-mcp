"""Local filesystem + git operations for cloned repositories.

Every path reaching this module has already been resolved by
:class:`~github_mcp.security.LocalPathJail`. No shell is ever used: ripgrep and
git are invoked with argument lists only, and user input is placed after ``--``
or passed via ``-e``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import pathspec

from github_mcp.backends.base import MAX_TREE_ENTRIES, TreeEntry
from github_mcp.errors import InvalidInputError, LocalRepoError
from github_mcp.models import BlameAuthor, CommitRef, SearchMatch
from github_mcp.textutil import decode_text, is_binary

logger = logging.getLogger("github_mcp.local")

DEFAULT_IGNORED_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        ".venv",
        "venv",
        "env",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        ".nox",
        "dist",
        "build",
        "target",
        ".next",
        ".nuxt",
        ".gradle",
        ".idea",
        ".terraform",
        "coverage",
        ".cache",
        "bower_components",
        ".eggs",
    }
)
MAX_SEARCH_FILE_BYTES = 1_000_000
MAX_LINE_CHARS = 2_000


# --------------------------------------------------------------------------- walking
def load_ignore_spec(root: Path) -> pathspec.PathSpec[Any] | None:
    patterns: list[str] = []
    for candidate in (root / ".gitignore", root / ".git" / "info" / "exclude"):
        try:
            if candidate.is_file():
                patterns.extend(
                    candidate.read_text(encoding="utf-8", errors="replace").splitlines()
                )
        except OSError:
            continue
    if not patterns:
        return None
    return pathspec.GitIgnoreSpec.from_lines(patterns)


def walk_tree(root: Path, max_entries: int = MAX_TREE_ENTRIES) -> tuple[list[TreeEntry], bool]:
    """List files/dirs under ``root`` honoring .gitignore; never follows symlinks out."""
    spec = load_ignore_spec(root)
    entries: list[TreeEntry] = []
    truncated = False
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(dirpath)
        rel_dir = current.relative_to(root).as_posix()
        rel_dir = "" if rel_dir == "." else rel_dir
        kept_dirs = []
        for d in sorted(dirnames):
            rel = f"{rel_dir}/{d}" if rel_dir else d
            if d in DEFAULT_IGNORED_DIRS or (spec and spec.match_file(rel + "/")):
                continue
            if (current / d).is_symlink():
                continue
            kept_dirs.append(d)
            entries.append(TreeEntry(path=rel, type="dir"))
        dirnames[:] = kept_dirs
        for f in sorted(filenames):
            rel = f"{rel_dir}/{f}" if rel_dir else f
            if spec and spec.match_file(rel):
                continue
            full = current / f
            try:
                if full.is_symlink():
                    target = full.resolve()
                    if not target.is_relative_to(root):
                        continue
                size = full.stat().st_size
            except OSError:
                continue
            entries.append(TreeEntry(path=rel, type="file", size=size))
        if len(entries) >= max_entries:
            truncated = True
            break
    return entries[:max_entries], truncated


def read_file_bytes(path: Path, max_bytes: int) -> tuple[bytes, int]:
    size = path.stat().st_size
    with path.open("rb") as fh:
        return fh.read(max_bytes), size


def read_text_file(path: Path, max_bytes: int) -> str | None:
    try:
        data, size = read_file_bytes(path, max_bytes)
    except OSError:
        return None
    if size > max_bytes or is_binary(data):
        return None
    return decode_text(data)


# --------------------------------------------------------------------------- search
@dataclass
class LocalSearchOutcome:
    matches: list[SearchMatch]
    backend: str
    truncated: bool
    notes: list[str] = field(default_factory=list)


def ripgrep_path() -> str | None:
    return shutil.which("rg")


def _snippet(lines: list[str], line_no: int, context: int) -> str:
    lo = max(1, line_no - context)
    hi = min(len(lines), line_no + context)
    out = []
    for n in range(lo, hi + 1):
        text = lines[n - 1]
        if len(text) > 300:
            text = text[:300] + " …"
        marker = ">" if n == line_no else " "
        out.append(f"{marker}{n}: {text}")
    return "\n".join(out)


def compile_query(query: str, *, regex: bool, case_sensitive: bool) -> re.Pattern[str]:
    if not query:
        raise InvalidInputError("Search query must not be empty.")
    if len(query) > 500:
        raise InvalidInputError("Search query is too long (max 500 characters).")
    flags = 0 if case_sensitive else re.IGNORECASE
    try:
        return re.compile(query if regex else re.escape(query), flags)
    except re.error as exc:
        raise InvalidInputError(
            f"Invalid regular expression: {exc}",
            suggestion="Fix the pattern or pass regex=false for a literal search.",
        ) from exc


def _python_search(
    root: Path,
    search_dir: Path,
    pattern: re.Pattern[str],
    glob: str | None,
    max_results: int,
    context: int,
    deadline: float,
) -> LocalSearchOutcome:
    entries, tree_truncated = walk_tree(search_dir)
    glob_spec = pathspec.GitIgnoreSpec.from_lines([glob]) if glob else None
    matches: list[SearchMatch] = []
    notes: list[str] = []
    truncated = tree_truncated
    prefix = search_dir.relative_to(root).as_posix()
    prefix = "" if prefix == "." else prefix
    for entry in entries:
        if entry.type != "file" or (entry.size or 0) > MAX_SEARCH_FILE_BYTES:
            continue
        if glob_spec and not glob_spec.match_file(entry.path):
            continue
        if time.monotonic() > deadline:
            truncated = True
            notes.append("Search time budget exhausted; results are partial.")
            break
        text = read_text_file(search_dir / entry.path, MAX_SEARCH_FILE_BYTES)
        if text is None:
            continue
        lines = text.splitlines()
        rel = f"{prefix}/{entry.path}" if prefix else entry.path
        for idx, line in enumerate(lines, start=1):
            if len(line) > MAX_LINE_CHARS:
                continue
            if pattern.search(line):
                matches.append(
                    SearchMatch(path=rel, line_number=idx, snippet=_snippet(lines, idx, context))
                )
                if len(matches) >= max_results:
                    return LocalSearchOutcome(matches, "python", True, notes)
    return LocalSearchOutcome(matches, "python", truncated, notes)


async def _ripgrep_search(
    rg: str,
    root: Path,
    search_dir: Path,
    query: str,
    *,
    regex: bool,
    case_sensitive: bool,
    glob: str | None,
    max_results: int,
    context: int,
    timeout: float,
) -> LocalSearchOutcome:
    args = [
        rg,
        "--json",
        "--max-count",
        "50",
        "--max-filesize",
        "1M",
        "--max-columns",
        str(MAX_LINE_CHARS),
        "--no-config",
    ]
    if not regex:
        args.append("--fixed-strings")
    if not case_sensitive:
        args.append("--ignore-case")
    if glob:
        args += ["--glob", glob]
    args += ["-e", query, "--", str(search_dir)]
    proc = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    notes: list[str] = []
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise InvalidInputError(
            "Local search timed out.", suggestion="Narrow the search with path or glob."
        ) from None
    if proc.returncode not in (0, 1):  # 1 = no matches
        raise LocalRepoError(f"ripgrep failed: {stderr.decode(errors='replace')[:300]}")
    hits: list[tuple[str, int]] = []
    truncated = False
    for raw in stdout.splitlines():
        try:
            event = json.loads(raw)
        except ValueError:
            continue
        if event.get("type") != "match":
            continue
        data = event["data"]
        path_text = data.get("path", {}).get("text")
        if not path_text:
            continue
        hits.append((path_text, int(data["line_number"])))
        if len(hits) >= max_results:
            truncated = True
            break
    matches: list[SearchMatch] = []
    file_cache: dict[str, list[str]] = {}
    for path_text, line_no in hits:
        full = Path(path_text)
        rel = full.resolve().relative_to(root).as_posix() if full.is_absolute() else path_text
        if path_text not in file_cache:
            file_cache[path_text] = (read_text_file(full, MAX_SEARCH_FILE_BYTES) or "").splitlines()
        lines = file_cache[path_text]
        snippet = _snippet(lines, line_no, context) if lines else ""
        matches.append(SearchMatch(path=rel, line_number=line_no, snippet=snippet))
    return LocalSearchOutcome(matches, "ripgrep", truncated, notes)


async def search_files(
    root: Path,
    search_dir: Path,
    query: str,
    *,
    regex: bool = False,
    case_sensitive: bool = False,
    glob: str | None = None,
    max_results: int = 30,
    context: int = 2,
    timeout: float = 15.0,
) -> LocalSearchOutcome:
    pattern = compile_query(query, regex=regex, case_sensitive=case_sensitive)
    if glob is not None and (len(glob) > 200 or ".." in glob):
        raise InvalidInputError(
            "Invalid glob.", suggestion="Use a pattern like '*.py' or 'src/**/*.ts'."
        )
    rg = ripgrep_path()
    if rg:
        try:
            return await _ripgrep_search(
                rg,
                root,
                search_dir,
                query,
                regex=regex,
                case_sensitive=case_sensitive,
                glob=glob,
                max_results=max_results,
                context=context,
                timeout=timeout,
            )
        except LocalRepoError as exc:
            logger.warning("ripgrep failed, falling back to python search: %s", exc)
    deadline = time.monotonic() + timeout
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(
                _python_search, root, search_dir, pattern, glob, max_results, context, deadline
            ),
            timeout=timeout + 5,
        )
    except TimeoutError:
        raise InvalidInputError(
            "Local search timed out (the pattern may be too expensive).",
            suggestion="Use a simpler pattern, regex=false, or narrow with path/glob.",
        ) from None


# --------------------------------------------------------------------------- git
def _sanitize_remote(url: str) -> str:
    """Strip credentials from remote URLs (https://user:token@host/...)."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    if parts.scheme in ("http", "https") and ("@" in parts.netloc):
        host = parts.netloc.rsplit("@", 1)[1]
        return urlunsplit((parts.scheme, host, parts.path, parts.query, parts.fragment))
    return url


def _commit_ref(commit: object) -> CommitRef:
    c = commit
    return CommitRef(
        sha=c.hexsha[:12],  # type: ignore[attr-defined]
        author=getattr(c.author, "name", None),  # type: ignore[attr-defined]
        date=c.committed_datetime.isoformat(),  # type: ignore[attr-defined]
        message=(c.summary if isinstance(c.summary, str) else c.summary.decode(errors="replace")),  # type: ignore[attr-defined]
    )


@dataclass
class GitInfo:
    is_git: bool
    branch: str | None = None
    head: CommitRef | None = None
    remotes: dict[str, str] = field(default_factory=dict)
    dirty: bool | None = None
    recent: list[CommitRef] = field(default_factory=list)


def open_repo(root: Path, jail_roots: list[Path]) -> object | None:
    """Open the git repo containing ``root`` if its work tree is inside the jail."""
    try:
        import git
    except ImportError:  # pragma: no cover - git binary missing
        return None
    try:
        repo = git.Repo(root, search_parent_directories=True)
    except (git.InvalidGitRepositoryError, git.NoSuchPathError, git.GitCommandError):
        return None
    except Exception:  # git executable missing etc.
        logger.info("git unavailable for %s", root, exc_info=True)
        return None
    work = repo.working_tree_dir
    if work is None:
        return None
    work_path = Path(work).resolve()
    if not any(work_path == r or work_path.is_relative_to(r) for r in jail_roots):
        return None
    return repo


def git_info(root: Path, jail_roots: list[Path], recent: int = 10) -> GitInfo:
    repo = open_repo(root, jail_roots)
    if repo is None:
        return GitInfo(is_git=False)
    r = repo
    info = GitInfo(is_git=True)
    try:
        info.branch = None if r.head.is_detached else r.active_branch.name  # type: ignore[attr-defined]
    except Exception:
        info.branch = None
    try:
        head = r.head.commit  # type: ignore[attr-defined]
        info.head = _commit_ref(head)
        info.recent = [_commit_ref(c) for c in r.iter_commits("HEAD", max_count=recent)]  # type: ignore[attr-defined]
    except Exception:
        logger.debug("no HEAD commit in %s (empty repository?)", root)
    try:
        info.remotes = {rem.name: _sanitize_remote(next(iter(rem.urls), "")) for rem in r.remotes}  # type: ignore[attr-defined]
    except Exception:
        info.remotes = {}
    try:
        info.dirty = bool(r.is_dirty(untracked_files=False))  # type: ignore[attr-defined]
    except Exception:
        info.dirty = None
    return info


def file_history(
    root: Path,
    jail_roots: list[Path],
    file_path: Path,
    ref: str | None,
    max_commits: int,
    include_blame: bool,
) -> tuple[list[CommitRef], list[BlameAuthor] | None]:
    repo = open_repo(root, jail_roots)
    if repo is None:
        raise LocalRepoError(
            f"{root} is not inside a git repository (or git is unavailable).",
            suggestion="Clone the repository with git, or use the GitHub tools.",
        )
    r = repo
    work = Path(r.working_tree_dir).resolve()  # type: ignore[attr-defined]
    rel = file_path.relative_to(work).as_posix()
    rev = ref or "HEAD"
    try:
        commits = [_commit_ref(c) for c in r.iter_commits(rev, paths=rel, max_count=max_commits)]  # type: ignore[attr-defined]
    except Exception as exc:
        raise LocalRepoError(f"git log failed for {rel}@{rev}: {exc}") from exc
    blame: list[BlameAuthor] | None = None
    if include_blame and file_path.is_file():
        try:
            counts: Counter[str] = Counter()
            for commit, lines in r.blame(rev, rel):  # type: ignore[attr-defined]
                counts[getattr(commit.author, "name", None) or "unknown"] += len(lines)
            total = sum(counts.values()) or 1
            blame = [
                BlameAuthor(author=a, lines=n, percent=round(100 * n / total, 1))
                for a, n in counts.most_common(15)
            ]
        except Exception as exc:
            logger.info("blame failed for %s: %s", rel, exc)
            blame = None
    return commits, blame
