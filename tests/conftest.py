from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import respx

from github_mcp.config import Settings

API = "https://api.github.com"
TOKEN = "github_pat_" + "A" * 60

_ENV_PREFIXES = (
    "GITHUB_",
    "ALLOWED_REPOS",
    "ENFORCE_REPO_ALLOWLIST",
    "ALLOW_LOCAL_PATHS",
    "LOCAL_PATH_ALLOWLIST",
    "LOCAL_ONLY",
    "TRANSPORT",
    "MCP_AUTH_TOKEN",
    "HTTP_",
    "CACHE_",
    "MAX_",
    "VALIDATE_TOKEN_ON_STARTUP",
    "DEFAULT_OWNER",
    "LOG_LEVEL",
    "PORT",
    "AUTH_MODE",
    "PUBLIC_BASE_URL",
    "OAUTH_",
    "PER_USER_",
)


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make sure the developer's real environment never leaks into tests."""
    for key in list(os.environ):
        if key.upper().startswith(_ENV_PREFIXES):
            monkeypatch.delenv(key, raising=False)


@pytest.fixture
def make_settings(tmp_path: Path) -> Callable[..., Settings]:
    def factory(**overrides: Any) -> Settings:
        values: dict[str, Any] = {
            "GITHUB_TOKEN": TOKEN,
            "ALLOWED_REPOS": "octo/hello,acme/*",
            "LOCAL_PATH_ALLOWLIST": str(tmp_path),
            "VALIDATE_TOKEN_ON_STARTUP": False,
            "MAX_RETRY_WAIT_SECONDS": 0,
        }
        values.update(overrides)
        return Settings(_env_file=None, **values)  # type: ignore[call-arg]

    return factory


@pytest.fixture
def gh() -> Iterator[respx.MockRouter]:
    with respx.mock(base_url=API, assert_all_called=False) as router:
        yield router


def _git_available() -> bool:
    try:
        import git

        git.Git().version()
        return True
    except Exception:
        return False


GIT_AVAILABLE = _git_available()


@pytest.fixture
def sample_repo(tmp_path: Path) -> Path:
    """A small multi-language project, committed with two authors when git is available."""
    root = tmp_path / "project"
    files = {
        "README.md": "# Project\n\nDemo project.\n",
        "LICENSE": "MIT\n",
        ".gitignore": "secret.txt\nbuild/\n",
        "secret.txt": "TOP SECRET token\n",
        "pyproject.toml": (
            '[project]\nname = "demo"\ndependencies = ["httpx>=0.27", "pydantic==2.7.0",'
            ' "requests"]\n[dependency-groups]\ndev = ["pytest>=8,<9"]\n'
        ),
        "package.json": '{"dependencies": {"left-pad": "*", "react": "^18.2.0"},'
        ' "devDependencies": {"vite": "^0.9.1"}}',
        "src/app/main.py": (
            "import os\n\n\nclass UserService:\n    def get(self, user_id):\n"
            "        return user_id\n\n\nasync def parse_config(path):\n"
            "    return open(path).read()\n\nMAX_USERS = 10\n"
        ),
        "src/app/util.ts": (
            "export interface Options { verbose: boolean }\n"
            "export function parseConfig(p: string): Options {\n  return {verbose: true}\n}\n"
            "export const helper = (x: number) => x * 2\n"
        ),
        "src/server/main.go": "package main\n\nfunc main() {}\n\ntype Handler struct{}\n",
        "tests/test_main.py": "from app.main import UserService\n\ndef test_x():\n"
        "    assert UserService().get(1) == 1\n",
        ".github/workflows/ci.yml": "name: ci\non: push\n",
        "Dockerfile": "FROM python:3.12\n",
        "build/out.txt": "ignored artifact UserService\n",
        "assets/logo.bin": "\x00\x01\x02binary",
    }
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    if GIT_AVAILABLE:
        import git

        repo = git.Repo.init(root)
        with repo.config_writer() as cw:
            cw.set_value("user", "name", "Alice")
            cw.set_value("user", "email", "alice@example.com")
            cw.set_value("commit", "gpgsign", "false")
        repo.index.add([r for r in files if r not in ("secret.txt", "build/out.txt")])
        alice = git.Actor("Alice", "alice@example.com")
        repo.index.commit("initial commit", author=alice, committer=alice)
        (root / "src/app/main.py").write_text(
            files["src/app/main.py"] + "\n\ndef added_by_bob():\n    return 1\n", encoding="utf-8"
        )
        repo.index.add(["src/app/main.py"])
        bob = git.Actor("Bob", "bob@example.com")
        repo.index.commit("bob adds helper", author=bob, committer=bob)
        repo.create_remote("origin", "https://user:ghp_secrettoken1234567890@github.com/o/r.git")
    return root
