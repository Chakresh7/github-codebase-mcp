from __future__ import annotations

from datetime import UTC, datetime

from github_mcp.models import ChangedFile, CheckSummary
from github_mcp.services.issues import extract_links, summarize_issue_data, text_signals
from github_mcp.services.prs import (
    group_by_directory,
    latest_reviews,
    pr_signals,
    size_class,
    summarize_checks,
    summarize_pr_data,
)

NOW = datetime(2026, 12, 1, tzinfo=UTC)


def _comment(author: str, assoc: str, when: str, reactions: int, body: str) -> dict[str, object]:
    return {
        "author": {"login": author},
        "authorAssociation": assoc,
        "createdAt": when,
        "reactions": {"totalCount": reactions},
        "body": body,
    }


ISSUE = {
    "number": 7,
    "title": "Crash when parsing config",
    "state": "OPEN",
    "stateReason": None,
    "body": "Steps to reproduce:\n```\nrun x\n```\nTraceback (most recent call last):\n"
    "  boom\nVersion 1.2.3. Related to #3 and fixes #5? no, see #7.",
    "url": "https://github.com/octo/hello/issues/7",
    "createdAt": "2026-06-01T00:00:00Z",
    "updatedAt": "2026-08-01T00:00:00Z",
    "author": {"login": "reporter"},
    "labels": {"nodes": [{"name": "bug"}]},
    "assignees": {"nodes": []},
    "reactions": {"totalCount": 4},
    "comments": {
        "totalCount": 3,
        "nodes": [
            _comment("u1", "NONE", "2026-06-02T00:00:00Z", 10, "Same here " * 100),
            _comment("maint", "MEMBER", "2026-06-03T00:00:00Z", 0, "Looking into it."),
            _comment("u2", "NONE", "2026-06-04T00:00:00Z", 1, "+1"),
        ],
    },
    "timelineItems": {
        "nodes": [
            {
                "__typename": "CrossReferencedEvent",
                "source": {
                    "__typename": "PullRequest",
                    "number": 9,
                    "title": "Fix",
                    "state": "OPEN",
                },
            }
        ]
    },
}


def test_issue_summary() -> None:
    s = summarize_issue_data("octo/hello", ISSUE, now=NOW)
    assert s.state == "open"
    assert s.age_days == 183 and s.days_since_update == 122
    assert s.is_stale
    assert s.maintainer_responded
    assert s.participants == ["reporter", "u1", "maint", "u2"]
    assert {"has_repro_or_code", "stack_trace", "version_info", "labeled_bug"} <= set(s.signals)
    numbers = {link.number: link for link in s.linked}
    assert numbers[9].kind == "pull_request" and numbers[9].relation == "cross_reference"
    assert numbers[5].relation == "closes"
    assert numbers[3].relation == "mentions"
    assert 7 not in numbers  # self reference ignored
    assert s.key_comments[0].author == "u1" and s.key_comments[0].truncated
    assert [c.author for c in s.key_comments] == ["u1", "maint", "u2"]


def test_extract_links_ignores_urls_and_anchors() -> None:
    links = extract_links(["see https://x.com/a#12 and &#34; Closes #4"], 1)
    assert [(link.number, link.relation) for link in links] == [(4, "closes")]


def test_text_signals_empty_body() -> None:
    assert "empty_description" in text_signals("How?", "", ["question"])


def test_size_class() -> None:
    assert [size_class(n) for n in (0, 50, 200, 700, 5000)] == ["XS", "S", "M", "L", "XL"]


def test_checks_summary() -> None:
    commits = {
        "nodes": [
            {
                "commit": {
                    "statusCheckRollup": {
                        "state": "FAILURE",
                        "contexts": {
                            "nodes": [
                                {
                                    "__typename": "CheckRun",
                                    "name": "lint",
                                    "status": "COMPLETED",
                                    "conclusion": "SUCCESS",
                                },
                                {
                                    "__typename": "CheckRun",
                                    "name": "test",
                                    "status": "COMPLETED",
                                    "conclusion": "FAILURE",
                                },
                                {
                                    "__typename": "CheckRun",
                                    "name": "e2e",
                                    "status": "IN_PROGRESS",
                                    "conclusion": None,
                                },
                                {
                                    "__typename": "StatusContext",
                                    "context": "ci/legacy",
                                    "state": "ERROR",
                                },
                            ]
                        },
                    }
                }
            }
        ]
    }
    checks = summarize_checks(commits)
    assert checks.overall == "failure" and checks.total == 4
    assert checks.failing == ["test", "ci/legacy"] and checks.pending == ["e2e"]
    assert summarize_checks({}).total == 0


def test_latest_reviews_comment_does_not_mask_approval() -> None:
    reviews = latest_reviews(
        [
            {"author": {"login": "a"}, "state": "CHANGES_REQUESTED"},
            {"author": {"login": "a"}, "state": "APPROVED"},
            {"author": {"login": "a"}, "state": "COMMENTED"},
            {"author": {"login": "b"}, "state": "COMMENTED"},
        ]
    )
    assert {r.reviewer: r.state for r in reviews} == {"a": "APPROVED", "b": "COMMENTED"}


def test_group_by_directory() -> None:
    files = [
        ChangedFile(path="src/a/x.py", status="modified", additions=10, deletions=0),
        ChangedFile(path="src/a/b/y.py", status="added", additions=5, deletions=5),
        ChangedFile(path="README.md", status="modified", additions=1, deletions=0),
    ]
    groups = {g.directory: g for g in group_by_directory(files)}
    assert groups["src/a"].files == 2 and groups["src/a"].additions == 15
    assert groups["(root)"].files == 1


def test_pr_signals() -> None:
    files = [
        ChangedFile(path=".github/workflows/ci.yml", status="modified", additions=1, deletions=0),
        ChangedFile(path="package.json", status="modified", additions=1, deletions=1),
        ChangedFile(path="src/app.ts", status="modified", additions=1, deletions=1),
    ]
    signals = pr_signals(
        {
            "isDraft": True,
            "body": "",
            "mergeable": "CONFLICTING",
            "state": "OPEN",
            "additions": 3,
            "deletions": 2,
            "changedFiles": 3,
        },
        files,
        CheckSummary(failing=["test"]),
        since_update=40,
    )
    assert set(signals) == {
        "draft",
        "no_description",
        "touches_ci",
        "touches_dependencies",
        "no_test_changes",
        "failing_checks",
        "merge_conflict",
        "stale",
    }


def test_pr_summary() -> None:
    pr = {
        "number": 12,
        "title": "Add parser",
        "state": "OPEN",
        "isDraft": False,
        "body": "Closes #7\n\nAdds a parser.",
        "url": "u",
        "createdAt": "2026-11-01T00:00:00Z",
        "updatedAt": "2026-11-30T00:00:00Z",
        "author": {"login": "dev"},
        "baseRefName": "main",
        "headRefName": "feat/parser",
        "additions": 120,
        "deletions": 30,
        "changedFiles": 2,
        "commits": {"totalCount": 3, "nodes": []},
        "mergeable": "MERGEABLE",
        "reviewDecision": "REVIEW_REQUIRED",
        "reviews": {"nodes": []},
        "files": {
            "nodes": [
                {"path": "src/parser.py", "additions": 100, "deletions": 30, "changeType": "ADDED"},
                {
                    "path": "tests/test_parser.py",
                    "additions": 20,
                    "deletions": 0,
                    "changeType": "ADDED",
                },
            ]
        },
        "closingIssuesReferences": {"nodes": [{"number": 7, "title": "Crash", "state": "OPEN"}]},
        "comments": {"totalCount": 0, "nodes": []},
    }
    s = summarize_pr_data("octo/hello", pr, now=NOW)
    assert s.size_class == "M" and s.commits == 3
    assert s.review_decision == "review_required" and s.mergeable == "mergeable"
    assert [i.number for i in s.closes_issues] == [7]
    assert s.top_files[0].path == "src/parser.py"
    assert "includes_tests" in s.signals and "stale" not in s.signals
    assert s.age_days == 30
