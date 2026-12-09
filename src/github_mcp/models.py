"""Pydantic models returned by tools. They define the structured output schema agents see."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class Model(BaseModel):
    model_config = {"extra": "forbid"}


# --------------------------------------------------------------------------- repo
class ReleaseInfo(Model):
    tag: str
    name: str | None = None
    published_at: str | None = None


class RepoOverview(Model):
    full_name: str
    description: str | None = None
    url: str
    homepage: str | None = None
    default_branch: str
    primary_language: str | None = None
    languages: dict[str, float] = Field(
        default_factory=dict, description="Language -> percentage of code bytes."
    )
    topics: list[str] = Field(default_factory=list)
    stars: int = 0
    forks: int = 0
    watchers: int = 0
    open_issues: int = Field(0, description="Open issues, excluding pull requests.")
    open_pull_requests: int = 0
    license: str | None = None
    size_kb: int = 0
    visibility: str | None = None
    archived: bool = False
    is_fork: bool = False
    created_at: str | None = None
    pushed_at: str | None = None
    latest_release: ReleaseInfo | None = None


class ContentEntry(Model):
    name: str
    path: str
    type: Literal["file", "dir", "symlink", "submodule"]
    size: int | None = None


class RepoContents(Model):
    repo: str
    path: str
    ref: str | None = None
    entries: list[ContentEntry]
    total_entries: int
    truncated: bool = False


class CommitRef(Model):
    sha: str
    author: str | None = None
    date: str | None = None
    message: str = ""


class FileContent(Model):
    source: str = Field(description="'owner/repo' or a local repository root.")
    path: str
    ref: str | None = None
    language: str | None = None
    size_bytes: int
    total_lines: int
    start_line: int
    end_line: int
    truncated: bool
    next_start_line: int | None = Field(
        None, description="Pass as start_line to read the next chunk; null when at the end."
    )
    is_binary: bool = False
    content: str
    last_commit: CommitRef | None = None


# --------------------------------------------------------------------------- search
class SearchMatch(Model):
    path: str
    line_number: int | None = None
    snippet: str
    url: str | None = None


class SearchResult(Model):
    source: str
    query: str
    backend: str = Field(description="github-code-search | ripgrep | python")
    total_count: int
    matches: list[SearchMatch]
    truncated: bool = False
    notes: list[str] = Field(default_factory=list)


class SymbolMatch(Model):
    path: str
    line_number: int
    kind: str
    language: str
    signature: str


class SymbolResult(Model):
    source: str
    symbol: str
    matches: list[SymbolMatch]
    files_scanned: int
    notes: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- issues & PRs
class IssueBrief(Model):
    number: int
    title: str
    state: str
    author: str | None = None
    labels: list[str] = Field(default_factory=list)
    assignees: list[str] = Field(default_factory=list)
    comments: int = 0
    created_at: str | None = None
    updated_at: str | None = None
    url: str | None = None


class IssueList(Model):
    repo: str
    state: str
    count: int
    items: list[IssueBrief]


class CommentInfo(Model):
    author: str | None = None
    author_association: str | None = None
    created_at: str | None = None
    reactions: int = 0
    body: str
    truncated: bool = False


class IssueDetail(Model):
    repo: str
    number: int
    title: str
    state: str
    state_reason: str | None = None
    author: str | None = None
    labels: list[str] = Field(default_factory=list)
    assignees: list[str] = Field(default_factory=list)
    milestone: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    closed_at: str | None = None
    url: str | None = None
    body: str
    body_truncated: bool = False
    comment_count: int = 0
    comments: list[CommentInfo] = Field(default_factory=list)


class LinkedItem(Model):
    number: int
    kind: Literal["issue", "pull_request", "unknown"] = "unknown"
    title: str | None = None
    state: str | None = None
    relation: str = Field(description="closes | mentions | cross_reference")


class IssueSummary(Model):
    repo: str
    number: int
    title: str
    state: str
    url: str | None = None
    author: str | None = None
    labels: list[str]
    assignees: list[str]
    age_days: int
    days_since_update: int
    is_stale: bool
    participants: list[str]
    comment_count: int
    reactions: int
    body_excerpt: str
    key_comments: list[CommentInfo]
    maintainer_responded: bool
    linked: list[LinkedItem]
    signals: list[str] = Field(
        default_factory=list, description="Heuristic flags such as 'has_repro', 'stack_trace'."
    )


class PullRequestBrief(Model):
    number: int
    title: str
    state: str
    draft: bool = False
    author: str | None = None
    base: str | None = None
    head: str | None = None
    labels: list[str] = Field(default_factory=list)
    created_at: str | None = None
    updated_at: str | None = None
    merged_at: str | None = None
    url: str | None = None


class PullRequestList(Model):
    repo: str
    state: str
    count: int
    items: list[PullRequestBrief]


class ChangedFile(Model):
    path: str
    status: str
    additions: int
    deletions: int


class PullRequestDetail(Model):
    repo: str
    number: int
    title: str
    state: str
    draft: bool
    merged: bool
    mergeable_state: str | None = None
    author: str | None = None
    base: str
    head: str
    labels: list[str] = Field(default_factory=list)
    requested_reviewers: list[str] = Field(default_factory=list)
    created_at: str | None = None
    updated_at: str | None = None
    merged_at: str | None = None
    url: str | None = None
    body: str
    body_truncated: bool = False
    commits: int = 0
    additions: int = 0
    deletions: int = 0
    changed_files: int = 0
    files: list[ChangedFile] = Field(default_factory=list)
    files_truncated: bool = False


class DirectoryChange(Model):
    directory: str
    files: int
    additions: int
    deletions: int


class ReviewState(Model):
    reviewer: str
    state: str
    submitted_at: str | None = None


class CheckSummary(Model):
    overall: str | None = None
    total: int = 0
    failing: list[str] = Field(default_factory=list)
    pending: list[str] = Field(default_factory=list)


class PullRequestSummary(Model):
    repo: str
    number: int
    title: str
    state: str
    draft: bool
    url: str | None = None
    author: str | None = None
    base: str
    head: str
    size_class: Literal["XS", "S", "M", "L", "XL"]
    additions: int
    deletions: int
    changed_files: int
    commits: int
    changes_by_directory: list[DirectoryChange]
    top_files: list[ChangedFile]
    review_decision: str | None = None
    reviews: list[ReviewState]
    checks: CheckSummary
    mergeable: str | None = None
    closes_issues: list[LinkedItem]
    body_excerpt: str
    key_comments: list[CommentInfo]
    age_days: int
    signals: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- deps & structure
class Dependency(Model):
    name: str
    spec: str = Field(description="Version specifier as written ('' when unpinned).")
    kind: Literal["runtime", "dev", "optional", "build"] = "runtime"
    risks: list[str] = Field(default_factory=list)


class Manifest(Model):
    path: str
    ecosystem: str
    lockfile: str | None = None
    dependencies: list[Dependency]
    risks: list[str] = Field(default_factory=list)
    parse_error: str | None = None


class DependencyReport(Model):
    source: str
    manifests: list[Manifest]
    ecosystems: list[str]
    total_dependencies: int
    risk_counts: dict[str, int]
    conflicts: list[str] = Field(
        default_factory=list, description="Same package with different specs across manifests."
    )
    notes: list[str] = Field(default_factory=list)


class DirSummary(Model):
    path: str
    files: int
    role: str | None = None


class StructureSummary(Model):
    source: str
    total_files: int
    total_dirs: int
    languages: dict[str, int] = Field(description="Language -> number of files.")
    top_level: list[DirSummary]
    tree: str = Field(description="Directory-only outline up to max_depth.")
    entry_points: list[str]
    key_files: list[str]
    has_tests: bool
    test_locations: list[str]
    ci: list[str]
    containerization: list[str]
    docs: list[str]
    truncated: bool = False


# --------------------------------------------------------------------------- history
class BlameAuthor(Model):
    author: str
    lines: int
    percent: float


class FileHistory(Model):
    source: str
    path: str
    ref: str | None = None
    commits: list[CommitRef]
    total_commits_returned: int
    contributors: dict[str, int] = Field(description="Author -> commits in the returned window.")
    first_seen: str | None = None
    last_modified: str | None = None
    blame: list[BlameAuthor] | None = None
    notes: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- local
class LocalRepoIndex(Model):
    root: str
    is_git_repo: bool
    branch: str | None = None
    head: CommitRef | None = None
    remotes: dict[str, str] = Field(default_factory=dict)
    dirty: bool | None = None
    recent_commits: list[CommitRef] = Field(default_factory=list)
    structure: StructureSummary
    dependency_ecosystems: list[str] = Field(default_factory=list)
    dependency_count: int = 0
    search_backend: str
