"""Dependency parsing, structure, symbols, local search and git history."""

from __future__ import annotations

from pathlib import Path

import pytest

from github_mcp.backends.local import LocalBackend
from github_mcp.errors import InvalidInputError
from github_mcp.local_repo import (
    _sanitize_remote,
    file_history,
    git_info,
    search_files,
    walk_tree,
)
from github_mcp.security import LocalPathJail
from github_mcp.services import code as code_service
from github_mcp.services.code import build_code_search_query, find_symbol, scan_definitions
from github_mcp.services.dep_parsers import (
    parse_cargo_toml,
    parse_go_mod,
    parse_package_json,
    parse_pyproject,
    parse_requirements_txt,
)
from github_mcp.services.deps import analyze_dependencies
from github_mcp.services.structure import summarize_structure
from github_mcp.textutil import detect_language, is_binary, window_lines
from tests.conftest import GIT_AVAILABLE


def risks(deps: list, name: str) -> list[str]:  # type: ignore[type-arg]
    return next(d.risks for d in deps if d.name == name)


# ----------------------------------------------------------------------------- parsers
def test_requirements_txt() -> None:
    deps = parse_requirements_txt(
        "# c\nrequests\nflask==2.0.1\nhttpx>=0.27\nfoo~=0.4\n-r other.txt\n"
        "-e ./local\ngit+https://github.com/x/y.git\n"
        "uvicorn[standard]>=0.30,<1 ; python_version>'3.8'\n"
    )
    names = [d.name for d in deps]
    assert names == ["requests", "flask", "httpx", "foo", "local", "y.git", "uvicorn"]
    assert risks(deps, "requests") == ["unpinned"]
    assert risks(deps, "flask") == []
    assert risks(deps, "httpx") == ["unbounded_range", "pre_1_0"]
    assert risks(deps, "foo") == ["pre_1_0"]
    assert risks(deps, "local") == ["local_path"]
    assert risks(deps, "y.git") == ["vcs_or_url_source"]
    assert risks(deps, "uvicorn") == ["pre_1_0"]


def test_pyproject_pep621_poetry_groups() -> None:
    deps = parse_pyproject(
        '[project]\ndependencies = ["a>=1", "b==2.0"]\n'
        '[project.optional-dependencies]\nextra = ["c"]\n'
        '[dependency-groups]\ndev = ["pytest>=8,<9"]\n'
        '[build-system]\nrequires = ["hatchling"]\n'
        '[tool.poetry.dependencies]\npython = "^3.11"\nd = "^1.2"\n'
        'e = {git = "https://g/e.git"}\nf = {path = "../f"}\n'
        '[tool.poetry.group.test.dependencies]\ng = "*"\n'
    )
    by = {d.name: d for d in deps}
    assert by["a"].risks == ["unbounded_range"] and by["a"].kind == "runtime"
    assert by["c"].kind == "optional" and by["c"].risks == ["unpinned"]
    assert by["pytest"].kind == "dev" and by["pytest"].risks == []
    assert by["hatchling"].kind == "build" and by["hatchling"].risks == []
    assert "python" not in by
    assert by["e"].risks == ["vcs_or_url_source"] and by["f"].risks == ["local_path"]
    assert by["g"].kind == "dev" and by["g"].risks == ["unpinned"]


def test_package_json() -> None:
    deps = parse_package_json(
        '{"dependencies": {"a": "*", "b": "^1.2.0", "c": "github:x/c", "d": "file:../d",'
        ' "e": ">=2"}, "devDependencies": {"f": "~0.3.1"}, "peerDependencies": {"g": "^18"}}'
    )
    by = {d.name: d for d in deps}
    assert by["a"].risks == ["unpinned"] and by["b"].risks == []
    assert by["c"].risks == ["vcs_or_url_source"] and by["d"].risks == ["local_path"]
    assert by["e"].risks == ["unbounded_range"]
    assert by["f"].kind == "dev" and by["f"].risks == ["pre_1_0"]
    assert by["g"].kind == "optional"


def test_go_mod() -> None:
    deps = parse_go_mod(
        "module x\n\ngo 1.22\n\nrequire (\n\tgithub.com/a/b v1.2.3\n"
        "\tgithub.com/c/d v0.0.0-20240101120000-abcdef123456 // indirect\n)\n"
        "require github.com/e/f v0.4.0\nreplace github.com/a/b => ../b\n"
    )
    by = {d.name: d for d in deps}
    assert by["github.com/a/b"].risks == ["local_path"]
    assert set(by["github.com/c/d"].risks) == {"pseudo_version", "pre_1_0"}
    assert by["github.com/c/d"].kind == "optional"
    assert by["github.com/e/f"].risks == ["pre_1_0"]


def test_cargo_toml() -> None:
    deps = parse_cargo_toml(
        '[dependencies]\nserde = "1.0"\ntokio = { version = "1", features = ["full"] }\n'
        'rand = "0.8"\nlocal = { path = "../local" }\ngitdep = { git = "https://g/x" }\n'
        'any = "*"\n[dev-dependencies]\ncriterion = "0.5"\n'
    )
    by = {d.name: d for d in deps}
    assert by["serde"].risks == [] and by["tokio"].spec == "1"
    assert by["rand"].risks == ["pre_1_0"] and by["any"].risks == ["unpinned"]
    assert by["local"].risks == ["local_path"] and by["gitdep"].risks == ["vcs_or_url_source"]
    assert by["criterion"].kind == "dev"


# ----------------------------------------------------------------------------- local backend
@pytest.fixture
def backend(sample_repo: Path) -> LocalBackend:
    jail = LocalPathJail([str(sample_repo.parent)])
    return LocalBackend(sample_repo.resolve(), jail)


def test_walk_tree_respects_gitignore(sample_repo: Path) -> None:
    entries, truncated = walk_tree(sample_repo)
    paths = {e.path for e in entries}
    assert not truncated
    assert "src/app/main.py" in paths and "src/app" in paths
    assert "secret.txt" not in paths and "build/out.txt" not in paths
    assert not any(p.startswith(".git/") or p == ".git" for p in paths)


async def test_dependency_report(backend: LocalBackend) -> None:
    report = await analyze_dependencies(backend)
    assert report.ecosystems == ["npm", "python"]
    by = {m.path: m for m in report.manifests}
    assert by["package.json"].risks == ["no_lockfile"]
    assert report.risk_counts["unpinned"] == 2  # requests + left-pad
    assert report.risk_counts["pre_1_0"] >= 1
    assert report.total_dependencies == 7


async def test_structure_summary(backend: LocalBackend) -> None:
    s = await summarize_structure(backend, max_depth=2)
    assert s.languages["Python"] == 2
    assert "src/app/main.py" in s.entry_points and "src/server/main.go" in s.entry_points
    assert {"README.md", "LICENSE", "Dockerfile", "pyproject.toml"} <= set(s.key_files)
    assert s.has_tests and s.test_locations == ["tests"]
    assert s.ci == [".github/workflows/ci.yml"]
    assert "Dockerfile" in s.containerization
    roles = {d.path: d.role for d in s.top_level}
    assert roles["src"] == "source" and roles["tests"] == "tests"
    assert "app/" in s.tree


async def test_find_symbol_local(backend: LocalBackend) -> None:
    result = await find_symbol(backend, "UserService", None)
    assert [(m.path, m.line_number, m.kind) for m in result.matches] == [
        ("src/app/main.py", 4, "class")
    ]
    ts = await find_symbol(backend, "parseConfig", "ts")
    assert ts.matches[0].kind == "function" and ts.matches[0].path == "src/app/util.ts"
    go = await find_symbol(backend, "Handler", "go")
    assert go.matches[0].kind == "type"


def test_scan_definitions_languages() -> None:
    assert scan_definitions("a.rs", "pub async fn run() {}\n", "run")[0].kind == "function"
    assert (
        scan_definitions("A.java", "  public static int calc(int x) {\n", "calc")[0].kind
        == "method"
    )
    assert scan_definitions("a.py", "x = calc(1)\n", "calc") == []  # usage, not definition
    assert scan_definitions("a.cs", "public sealed class Repo\n", "Repo")[0].kind == "class"


def test_invalid_symbol_and_language() -> None:
    with pytest.raises(InvalidInputError):
        code_service.resolve_language("cobol")


def test_code_search_query_blocks_scope_escape() -> None:
    assert build_code_search_query("foo language:go", "o", "r", "src") == (
        "foo language:go repo:o/r path:src"
    )
    for bad in ["foo repo:evil/secret", "org:evil foo", "x user:me", "x -repo:o/r"]:
        with pytest.raises(InvalidInputError):
            build_code_search_query(bad, "o", "r", None)


async def test_python_search(monkeypatch: pytest.MonkeyPatch, sample_repo: Path) -> None:
    monkeypatch.setattr("github_mcp.local_repo.ripgrep_path", lambda: None)
    root = sample_repo.resolve()
    out = await search_files(root, root, "userservice", max_results=10, context=1)
    assert out.backend == "python"
    paths = {(m.path, m.line_number) for m in out.matches}
    assert ("src/app/main.py", 4) in paths and ("tests/test_main.py", 1) in paths
    assert not any(m.path.startswith("build/") for m in out.matches)  # gitignored
    hit = next(m for m in out.matches if m.path == "src/app/main.py")
    assert ">4: class UserService:" in hit.snippet
    regex = await search_files(root, root, r"def \w+\(self", regex=True, case_sensitive=True)
    assert [m.line_number for m in regex.matches] == [5]
    glob = await search_files(root, root, "UserService", glob="tests/*")
    assert {m.path for m in glob.matches} == {"tests/test_main.py"}
    with pytest.raises(InvalidInputError):
        await search_files(root, root, "(unclosed", regex=True)


@pytest.mark.skipif(not GIT_AVAILABLE, reason="git not installed")
def test_git_info_and_history(sample_repo: Path) -> None:
    roots = [sample_repo.parent.resolve()]
    info = git_info(sample_repo.resolve(), roots)
    assert info.is_git and info.head is not None and info.head.message == "bob adds helper"
    assert info.remotes["origin"] == "https://github.com/o/r.git"  # credentials stripped
    assert len(info.recent) == 2
    commits, blame = file_history(
        sample_repo.resolve(), roots, (sample_repo / "src/app/main.py").resolve(), None, 10, True
    )
    assert [c.author for c in commits] == ["Bob", "Alice"]
    assert blame is not None
    owners = {b.author: b.lines for b in blame}
    assert owners["Alice"] > owners["Bob"] > 0


@pytest.mark.skipif(not GIT_AVAILABLE, reason="git not installed")
def test_git_repo_outside_jail_is_ignored(sample_repo: Path) -> None:
    sub = (sample_repo / "src").resolve()
    # Jail only covers the sub-directory: the enclosing git work tree must not be used.
    assert git_info(sub, [sub]).is_git is False


def test_sanitize_remote() -> None:
    assert _sanitize_remote("https://u:tok@github.com/o/r") == "https://github.com/o/r"
    assert _sanitize_remote("git@github.com:o/r.git") == "git@github.com:o/r.git"


# ----------------------------------------------------------------------------- text utils
def test_window_lines() -> None:
    text = "\n".join(f"l{i}" for i in range(1, 11))
    w = window_lines(text, start_line=3, max_lines=4)
    assert (w.start_line, w.end_line, w.total_lines, w.next_start_line) == (3, 6, 10, 7)
    assert w.content.splitlines() == ["l3", "l4", "l5", "l6"]
    end = window_lines(text, start_line=9, max_lines=5)
    assert not end.truncated and end.next_start_line is None
    assert window_lines(text, start_line=50).content == ""


def test_detect_language_and_binary() -> None:
    assert detect_language("src/x.tsx") == "TypeScript"
    assert detect_language("Dockerfile.prod") == "Dockerfile"
    assert detect_language("x.unknown") is None
    assert is_binary(b"\x00\x01abc") and not is_binary("héllo".encode())
