"""End-to-end tests through a real MCP client against the in-process server."""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from fastmcp import Client

from github_mcp.config import ConfigurationError, Settings
from github_mcp.server import create_server
from tests.conftest import GIT_AVAILABLE

GITHUB_TOOLS = {
    "get_repo_overview",
    "list_repo_contents",
    "get_file_content",
    "search_code",
    "list_issues",
    "get_issue",
    "summarize_issue",
    "list_pull_requests",
    "get_pull_request",
    "summarize_pull_request",
}
HYBRID_TOOLS = {
    "find_symbol_or_definition",
    "analyze_dependencies",
    "get_repo_structure_summary",
    "get_file_history",
}
LOCAL_TOOLS = {"index_local_repo", "search_local_code", "read_local_file"}


def b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def graphql_router(request: httpx.Request) -> httpx.Response:
    query = json.loads(request.content)["query"]
    if "nameWithOwner" in query:
        return httpx.Response(
            200,
            json={
                "data": {
                    "repository": {
                        "nameWithOwner": "octo/hello",
                        "description": "Demo",
                        "url": "https://github.com/octo/hello",
                        "homepageUrl": "",
                        "defaultBranchRef": {"name": "main"},
                        "primaryLanguage": {"name": "Python"},
                        "languages": {
                            "totalSize": 1000,
                            "edges": [
                                {"size": 750, "node": {"name": "Python"}},
                                {"size": 250, "node": {"name": "Go"}},
                            ],
                        },
                        "repositoryTopics": {"nodes": [{"topic": {"name": "mcp"}}]},
                        "stargazerCount": 42,
                        "forkCount": 3,
                        "watchers": {"totalCount": 5},
                        "issues": {"totalCount": 7},
                        "pullRequests": {"totalCount": 2},
                        "licenseInfo": {"spdxId": "MIT", "name": "MIT License"},
                        "diskUsage": 1234,
                        "visibility": "PUBLIC",
                        "isArchived": False,
                        "isFork": False,
                        "createdAt": "2024-01-01T00:00:00Z",
                        "pushedAt": "2026-12-01T00:00:00Z",
                        "latestRelease": {
                            "tagName": "v1.0.0",
                            "name": "One",
                            "publishedAt": "2026-01-01T00:00:00Z",
                        },
                    }
                }
            },
        )
    if "issue(number" in query:
        return httpx.Response(
            200,
            json={
                "data": {
                    "repository": {
                        "issue": {
                            "number": 7,
                            "title": "Bug",
                            "state": "OPEN",
                            "stateReason": None,
                            "body": "Broken",
                            "url": "u",
                            "createdAt": "2026-11-01T00:00:00Z",
                            "updatedAt": "2026-11-02T00:00:00Z",
                            "closedAt": None,
                            "author": {"login": "rep"},
                            "authorAssociation": "NONE",
                            "labels": {"nodes": [{"name": "bug"}]},
                            "assignees": {"nodes": []},
                            "reactions": {"totalCount": 1},
                            "comments": {"totalCount": 0, "nodes": []},
                            "timelineItems": {"nodes": []},
                        }
                    }
                }
            },
        )
    if "pullRequest(number" in query:
        return httpx.Response(
            200,
            json={
                "data": {
                    "repository": {
                        "pullRequest": {
                            "number": 3,
                            "title": "Feat",
                            "state": "OPEN",
                            "isDraft": False,
                            "body": "Fixes #7",
                            "url": "u",
                            "createdAt": "2026-11-01T00:00:00Z",
                            "updatedAt": "2026-11-30T00:00:00Z",
                            "mergedAt": None,
                            "author": {"login": "dev"},
                            "baseRefName": "main",
                            "headRefName": "feat",
                            "additions": 5,
                            "deletions": 1,
                            "changedFiles": 1,
                            "commits": {"totalCount": 1, "nodes": []},
                            "mergeable": "MERGEABLE",
                            "reviewDecision": None,
                            "reviews": {"nodes": []},
                            "files": {
                                "nodes": [
                                    {
                                        "path": "src/app.py",
                                        "additions": 5,
                                        "deletions": 1,
                                        "changeType": "MODIFIED",
                                    }
                                ]
                            },
                            "closingIssuesReferences": {"nodes": []},
                            "comments": {"totalCount": 0, "nodes": []},
                        }
                    }
                }
            },
        )
    if "blame(path" in query:
        return httpx.Response(
            200,
            json={
                "data": {
                    "repository": {
                        "object": {
                            "blame": {
                                "ranges": [
                                    {
                                        "startingLine": 1,
                                        "endingLine": 3,
                                        "commit": {
                                            "author": {"name": "A", "user": {"login": "alice"}}
                                        },
                                    },
                                    {
                                        "startingLine": 4,
                                        "endingLine": 4,
                                        "commit": {"author": {"name": "B", "user": None}},
                                    },
                                ]
                            }
                        }
                    }
                }
            },
        )
    return httpx.Response(200, json={"errors": [{"message": f"unexpected query {query[:40]}"}]})


@pytest.fixture
def github_api(gh: respx.MockRouter) -> respx.MockRouter:
    gh.post("/graphql").mock(side_effect=graphql_router)
    gh.get("/repos/octo/hello/contents").respond(
        200,
        json=[
            {"name": "src", "path": "src", "type": "dir"},
            {"name": "README.md", "path": "README.md", "type": "file", "size": 10},
        ],
    )
    app_py = "def main():\n    return 1\n\nclass Server:\n    pass\n"
    gh.get("/repos/octo/hello/contents/src/app.py").respond(
        200,
        json={"type": "file", "size": len(app_py), "encoding": "base64", "content": b64(app_py)},
    )
    gh.get("/repos/octo/hello/contents/requirements.txt").respond(
        200, json={"type": "file", "size": 10, "encoding": "base64", "content": b64("flask\n")}
    )
    gh.get("/repos/octo/hello/git/trees/HEAD").respond(
        200,
        json={
            "truncated": False,
            "tree": [
                {"path": "src", "type": "tree"},
                {"path": "src/app.py", "type": "blob", "size": 50},
                {"path": "requirements.txt", "type": "blob", "size": 10},
                {"path": "README.md", "type": "blob", "size": 10},
            ],
        },
    )
    gh.get("/search/code").respond(
        200,
        json={
            "total_count": 1,
            "items": [
                {
                    "path": "src/app.py",
                    "html_url": "https://github.com/x",
                    "text_matches": [{"fragment": "class Server:"}],
                }
            ],
        },
    )
    gh.get("/repos/octo/hello/issues").respond(
        200,
        json=[
            {
                "number": 7,
                "title": "Bug",
                "state": "open",
                "user": {"login": "rep"},
                "labels": [],
                "comments": 1,
            },
            {"number": 3, "title": "PR", "state": "open", "pull_request": {}, "labels": []},
        ],
    )
    gh.get("/repos/octo/hello/issues/7").respond(
        200,
        json={
            "number": 7,
            "title": "Bug",
            "state": "open",
            "body": "Broken",
            "comments": 1,
            "user": {"login": "rep"},
            "labels": [{"name": "bug"}],
        },
    )
    gh.get("/repos/octo/hello/issues/7/comments").respond(
        200,
        json=[
            {
                "user": {"login": "maint"},
                "author_association": "OWNER",
                "body": "On it",
                "reactions": {"total_count": 2},
            }
        ],
    )
    gh.get("/repos/octo/hello/pulls").respond(
        200,
        json=[
            {
                "number": 3,
                "title": "Feat",
                "state": "open",
                "user": {"login": "dev"},
                "base": {"ref": "main"},
                "head": {"ref": "feat"},
                "labels": [],
            }
        ],
    )
    gh.get("/repos/octo/hello/pulls/3").respond(
        200,
        json={
            "number": 3,
            "title": "Feat",
            "state": "open",
            "merged": False,
            "body": "x",
            "base": {"ref": "main"},
            "head": {"ref": "feat"},
            "changed_files": 1,
            "additions": 5,
        },
    )
    gh.get("/repos/octo/hello/pulls/3/files").respond(
        200, json=[{"filename": "src/app.py", "status": "modified", "additions": 5, "deletions": 1}]
    )
    gh.get("/repos/octo/hello/commits").respond(
        200,
        json=[
            {
                "sha": "a" * 40,
                "author": {"login": "alice"},
                "commit": {
                    "message": "feat: x\n\nbody",
                    "author": {"name": "A", "date": "2026-01-02T00:00:00Z"},
                },
            },
            {
                "sha": "b" * 40,
                "author": None,
                "commit": {
                    "message": "init",
                    "author": {"name": "B", "date": "2026-01-01T00:00:00Z"},
                },
            },
        ],
    )
    return gh


async def call(client: Client, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    result = await client.call_tool(tool, args)
    assert result.structured_content is not None, result
    return result.structured_content


async def error_text(client: Client, tool: str, args: dict[str, Any]) -> str:
    result = await client.call_tool(tool, args, raise_on_error=False)
    assert result.is_error
    return str(result.content[0].text)  # type: ignore[union-attr]


# ----------------------------------------------------------------------------- listing
async def test_lists_all_tools_read_only(make_settings: Callable[..., Settings]) -> None:
    async with Client(create_server(make_settings())) as client:
        tools = {t.name: t for t in await client.list_tools()}
    assert set(tools) == GITHUB_TOOLS | HYBRID_TOOLS | LOCAL_TOOLS
    assert len(tools) == 17
    for tool in tools.values():
        assert tool.annotations is not None and tool.annotations.read_only_hint is True
        assert tool.annotations.destructive_hint is False
        assert tool.description and len(tool.description) > 80
    assert tools["search_local_code"].annotations.open_world_hint is False  # type: ignore[union-attr]


async def test_local_only_mode_hides_github_tools(make_settings: Callable[..., Settings]) -> None:
    server = create_server(make_settings(GITHUB_TOKEN="", LOCAL_ONLY=True))
    async with Client(server) as client:
        names = {t.name for t in await client.list_tools()}
        assert names == HYBRID_TOOLS | LOCAL_TOOLS
        text = await error_text(client, "analyze_dependencies", {"owner": "octo", "repo": "hello"})
        assert "[access_denied]" in text and "LOCAL_ONLY" in text


def test_missing_token_refuses_to_start(make_settings: Callable[..., Settings]) -> None:
    with pytest.raises(ConfigurationError):
        create_server(make_settings(GITHUB_TOKEN=""))


async def test_startup_token_validation_failure(
    make_settings: Callable[..., Settings], gh: respx.MockRouter
) -> None:
    gh.get("/rate_limit").respond(401, json={"message": "Bad credentials"})
    server = create_server(make_settings(VALIDATE_TOKEN_ON_STARTUP=True))
    with pytest.raises(Exception):  # noqa: B017 - the lifespan aborts startup
        async with Client(server):
            pass


# ----------------------------------------------------------------------------- github tools
async def test_github_tools_end_to_end(
    make_settings: Callable[..., Settings], github_api: respx.MockRouter
) -> None:
    async with Client(create_server(make_settings())) as c:
        o = {"owner": "octo", "repo": "hello"}
        ov = await call(c, "get_repo_overview", o)
        assert ov["stars"] == 42 and ov["languages"] == {"Python": 75.0, "Go": 25.0}
        assert ov["latest_release"]["tag"] == "v1.0.0" and ov["license"] == "MIT"

        ls = await call(c, "list_repo_contents", o)
        assert [e["type"] for e in ls["entries"]] == ["dir", "file"]

        fc = await call(c, "get_file_content", {**o, "path": "src/app.py", "max_lines": 2})
        assert fc["content"] == "def main():\n    return 1"
        assert fc["next_start_line"] == 3 and fc["language"] == "Python"

        sr = await call(c, "search_code", {**o, "query": "Server"})
        assert sr["matches"][0]["path"] == "src/app.py"

        issues = await call(c, "list_issues", o)
        assert [i["number"] for i in issues["items"]] == [7]  # PR filtered out

        issue = await call(c, "get_issue", {**o, "number": 7})
        assert issue["comments"][0]["author"] == "maint"

        summary = await call(c, "summarize_issue", {**o, "number": 7})
        assert summary["labels"] == ["bug"] and summary["is_stale"] is False

        prs = await call(c, "list_pull_requests", o)
        assert prs["items"][0]["head"] == "feat"

        pr = await call(c, "get_pull_request", {**o, "number": 3})
        assert pr["files"][0]["path"] == "src/app.py"

        prs_sum = await call(c, "summarize_pull_request", {**o, "number": 3})
        assert prs_sum["size_class"] == "XS"
        assert [i["number"] for i in prs_sum["closes_issues"]] == [7]

        deps = await call(c, "analyze_dependencies", o)
        assert deps["manifests"][0]["dependencies"][0]["risks"] == ["unpinned"]

        st = await call(c, "get_repo_structure_summary", o)
        assert st["total_files"] == 3 and "README.md" in st["key_files"]

        sym = await call(c, "find_symbol_or_definition", {**o, "symbol": "Server"})
        assert sym["matches"][0]["line_number"] == 4

        hist = await call(c, "get_file_history", {**o, "path": "src/app.py", "include_blame": True})
        assert [x["author"] for x in hist["commits"]] == ["alice", "B"]
        assert hist["blame"][0] == {"author": "alice", "lines": 3, "percent": 75.0}


async def test_authorization_and_validation_errors(
    make_settings: Callable[..., Settings], github_api: respx.MockRouter
) -> None:
    async with Client(create_server(make_settings())) as c:
        text = await error_text(c, "get_repo_overview", {"owner": "evil", "repo": "secret"})
        assert "[access_denied]" in text and "octo/hello" in text
        text = await error_text(
            c, "get_file_content", {"owner": "octo", "repo": "hello", "path": "../../etc/passwd"}
        )
        assert "[invalid_input]" in text and "traversal" in text
        text = await error_text(
            c, "search_code", {"owner": "octo", "repo": "hello", "query": "x repo:evil/secret"}
        )
        assert "[invalid_input]" in text
        text = await error_text(c, "analyze_dependencies", {})
        assert "Specify a target" in text
    assert not any(call.request.url.path.startswith("/repos/evil") for call in github_api.calls)


async def test_upstream_errors_are_agent_readable(
    make_settings: Callable[..., Settings], gh: respx.MockRouter
) -> None:
    gh.get("/repos/octo/hello/issues/99").respond(404, json={"message": "Not Found"})
    gh.get("/repos/octo/hello/pulls").respond(
        403,
        json={"message": "API rate limit exceeded"},
        headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1900000000"},
    )
    async with Client(create_server(make_settings())) as c:
        text = await error_text(c, "get_issue", {"owner": "octo", "repo": "hello", "number": 99})
        assert text.startswith("[not_found] (HTTP 404)") and "Suggestion:" in text
        text = await error_text(c, "list_pull_requests", {"owner": "octo", "repo": "hello"})
        assert "[rate_limited]" in text and "resets at" in text


# ----------------------------------------------------------------------------- local tools
async def test_local_tools_end_to_end(
    make_settings: Callable[..., Settings], sample_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("github_mcp.local_repo.ripgrep_path", lambda: None)
    async with Client(create_server(make_settings())) as c:
        idx = await call(c, "index_local_repo", {"path": str(sample_repo)})
        assert idx["structure"]["has_tests"] is True
        assert idx["dependency_ecosystems"] == ["npm", "python"]
        if GIT_AVAILABLE:
            assert idx["is_git_repo"] and idx["remotes"]["origin"] == "https://github.com/o/r.git"

        sr = await call(c, "search_local_code", {"path": "project", "query": "parse_config"})
        assert sr["matches"][0]["path"] == "src/app/main.py"

        rf = await call(
            c, "read_local_file", {"path": str(sample_repo / "src/app/main.py"), "max_lines": 3}
        )
        assert rf["content"].startswith("import os") and rf["truncated"] is True

        binary = await call(c, "read_local_file", {"path": str(sample_repo / "assets/logo.bin")})
        assert binary["is_binary"] is True and binary["content"] == ""

        sym = await call(
            c,
            "find_symbol_or_definition",
            {"symbol": "UserService", "local_path": str(sample_repo)},
        )
        assert sym["matches"][0]["kind"] == "class"

        if GIT_AVAILABLE:
            hist = await call(
                c,
                "get_file_history",
                {"path": "src/app/main.py", "local_path": str(sample_repo), "include_blame": True},
            )
            assert hist["total_commits_returned"] == 2

        text = await error_text(c, "read_local_file", {"path": str(sample_repo.parent.parent)})
        assert "[access_denied]" in text or "[invalid_input]" in text
        text = await error_text(
            c, "search_local_code", {"path": str(sample_repo), "query": "x", "sub_path": "../.."}
        )
        assert "[invalid_input]" in text


# ----------------------------------------------------------------------------- resources & prompts
async def test_resources_and_prompts(
    make_settings: Callable[..., Settings], github_api: respx.MockRouter
) -> None:
    async with Client(create_server(make_settings())) as c:
        templates = {t.uri_template for t in await c.list_resource_templates()}
        assert {
            "repo://{owner}/{repo}/overview",
            "repo://{owner}/{repo}/file/{path*}",
            "local://{path*}/summary",
        } <= templates
        overview = await c.read_resource("repo://octo/hello/overview")
        assert json.loads(overview[0].text)["stars"] == 42  # type: ignore[union-attr]
        file_res = await c.read_resource("repo://octo/hello/file/src/app.py")
        assert "class Server" in json.loads(file_res[0].text)["content"]  # type: ignore[union-attr]
        with pytest.raises(Exception, match="access_denied"):
            await c.read_resource("repo://evil/secret/overview")

        prompts = {p.name for p in await c.list_prompts()}
        assert prompts == {
            "triage_issue",
            "pr_review_checklist",
            "explain_codebase_area",
            "onboarding_summary",
        }
        triage = await c.get_prompt(
            "triage_issue", {"owner": "octo", "repo": "hello", "issue_number": 7}
        )
        assert "summarize_issue" in triage.messages[0].content.text  # type: ignore[union-attr]
