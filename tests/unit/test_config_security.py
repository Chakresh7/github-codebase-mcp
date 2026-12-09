from __future__ import annotations

import os
from pathlib import Path

import pytest

from github_mcp.config import ConfigurationError, Settings, check_startup_requirements
from github_mcp.errors import AccessDeniedError, InvalidInputError
from github_mcp.logging_setup import redact
from github_mcp.security import (
    LocalPathJail,
    RepoAuthorizer,
    normalize_repo_path,
    validate_owner,
    validate_ref,
    validate_repo,
)


# ----------------------------------------------------------------------------- config
def test_lists_parse_from_csv_and_json() -> None:
    s = Settings(_env_file=None, ALLOWED_REPOS="a/b, c/*", LOCAL_PATH_ALLOWLIST='["/x","/y"]')  # type: ignore[call-arg]
    assert s.allowed_repos == ["a/b", "c/*"]
    assert s.local_path_allowlist == ["/x", "/y"]


def test_lists_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALLOWED_REPOS", "o/r1,o/r2")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_" + "x" * 36)
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.allowed_repos == ["o/r1", "o/r2"]
    assert s.github_token is not None
    assert "ghp_" not in repr(s)  # secrets are never shown


def test_no_token_fails_startup() -> None:
    with pytest.raises(ConfigurationError, match="LOCAL_ONLY"):
        check_startup_requirements(Settings(_env_file=None))  # type: ignore[call-arg]


def test_local_only_without_token_is_allowed() -> None:
    check_startup_requirements(Settings(_env_file=None, LOCAL_ONLY=True))  # type: ignore[call-arg]


def test_http_requires_auth_token() -> None:
    s = Settings(_env_file=None, LOCAL_ONLY=True, TRANSPORT="http")  # type: ignore[call-arg]
    with pytest.raises(ConfigurationError, match="MCP_AUTH_TOKEN"):
        check_startup_requirements(s)
    short = Settings(_env_file=None, LOCAL_ONLY=True, TRANSPORT="http", MCP_AUTH_TOKEN="short")  # type: ignore[call-arg]
    with pytest.raises(ConfigurationError, match="16"):
        check_startup_requirements(short)


def test_app_settings_must_be_paired() -> None:
    with pytest.raises(ValueError, match="together"):
        Settings(_env_file=None, GITHUB_APP_ID="1")  # type: ignore[call-arg]


def test_ghes_graphql_url_derived() -> None:
    s = Settings(_env_file=None, GITHUB_API_URL="https://ghe.corp/api/v3/")  # type: ignore[call-arg]
    assert s.github_api_url == "https://ghe.corp/api/v3"
    assert s.github_graphql_url == "https://ghe.corp/api/graphql"


# ----------------------------------------------------------------------------- validators
@pytest.mark.parametrize("owner", ["octocat", "a", "my-org", "A1-b2"])
def test_valid_owners(owner: str) -> None:
    assert validate_owner(owner) == owner


@pytest.mark.parametrize("owner", ["", "-bad", "a" * 40, "has space", "a/b", "../x", "a_b"])
def test_invalid_owners(owner: str) -> None:
    with pytest.raises(InvalidInputError):
        validate_owner(owner)


def test_repo_validation() -> None:
    assert validate_repo("hello-world.git") == "hello-world"
    assert validate_repo("my_repo.js") == "my_repo.js"
    for bad in ["", ".", "..", "a/b", "a b", "x" * 101]:
        with pytest.raises(InvalidInputError):
            validate_repo(bad)


def test_ref_validation() -> None:
    assert validate_ref(None) is None
    assert validate_ref("HEAD") is None
    assert validate_ref("feature/x") == "feature/x"
    assert validate_ref("v1.2.3") == "v1.2.3"
    for bad in ["a..b", "-rf", "x y", "a~1", "x:y", "refs/heads/", "a\x00"]:
        with pytest.raises(InvalidInputError):
            validate_ref(bad)


def test_normalize_repo_path() -> None:
    assert normalize_repo_path("") == ""
    assert normalize_repo_path("/") == ""
    assert normalize_repo_path("src//app/./main.py") == "src/app/main.py"
    assert normalize_repo_path("src\\app\\x.py") == "src/app/x.py"
    for bad in ["../etc/passwd", "src/../../x", "/etc/passwd", "C:/Windows", "~/x", "a\x00b"]:
        with pytest.raises(InvalidInputError):
            normalize_repo_path(bad)


# ----------------------------------------------------------------------------- allowlist
def test_allowlist_exact_and_wildcard() -> None:
    authz = RepoAuthorizer(["octo/hello", "Acme/*"])
    assert authz.check("Octo", "Hello") == ("Octo", "Hello")
    assert authz.is_allowed("acme", "anything")
    with pytest.raises(AccessDeniedError, match="not in this server's allowlist"):
        authz.check("octo", "other")


def test_empty_allowlist_denies_everything() -> None:
    authz = RepoAuthorizer([], enforce=True)
    with pytest.raises(AccessDeniedError) as exc:
        authz.check("octo", "hello")
    assert "ALLOWED_REPOS" in exc.value.suggestion


def test_allowlist_disabled() -> None:
    assert RepoAuthorizer([], enforce=False).is_allowed("any", "repo")


@pytest.mark.parametrize("entry", ["octo", "octo/he*", "a/b/c"])
def test_bad_allowlist_entries(entry: str) -> None:
    with pytest.raises(ValueError):
        RepoAuthorizer([entry])


# ----------------------------------------------------------------------------- jail
def test_jail_allows_inside_and_relative(tmp_path: Path) -> None:
    (tmp_path / "proj").mkdir()
    jail = LocalPathJail([str(tmp_path)])
    assert jail.resolve(str(tmp_path / "proj")) == (tmp_path / "proj").resolve()
    assert jail.resolve("proj", must_be_dir=True) == (tmp_path / "proj").resolve()


def test_jail_blocks_traversal_and_outside(tmp_path: Path) -> None:
    inner = tmp_path / "root"
    inner.mkdir()
    (tmp_path / "outside.txt").write_text("x")
    jail = LocalPathJail([str(inner)])
    with pytest.raises(AccessDeniedError):
        jail.resolve(str(inner / ".." / "outside.txt"))
    with pytest.raises(AccessDeniedError):
        jail.resolve(str(tmp_path / "outside.txt"))
    with pytest.raises(InvalidInputError):
        jail.resolve_within(inner.resolve(), "../outside.txt")


def test_jail_blocks_symlink_escape(tmp_path: Path) -> None:
    inner = tmp_path / "root"
    inner.mkdir()
    secret = tmp_path / "secret.txt"
    secret.write_text("s")
    link = inner / "link.txt"
    try:
        os.symlink(secret, link)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not permitted on this system")
    jail = LocalPathJail([str(inner)])
    with pytest.raises(AccessDeniedError):
        jail.resolve(str(link))
    with pytest.raises(AccessDeniedError):
        jail.resolve_within(inner.resolve(), "link.txt")


def test_jail_disabled_or_empty(tmp_path: Path) -> None:
    with pytest.raises(AccessDeniedError, match="disabled"):
        LocalPathJail([str(tmp_path)], enabled=False).resolve(str(tmp_path))
    with pytest.raises(AccessDeniedError) as exc:
        LocalPathJail([]).resolve(str(tmp_path))
    assert "LOCAL_PATH_ALLOWLIST" in exc.value.suggestion


def test_jail_missing_path(tmp_path: Path) -> None:
    with pytest.raises(InvalidInputError, match="does not exist"):
        LocalPathJail([str(tmp_path)]).resolve(str(tmp_path / "nope"))


# ----------------------------------------------------------------------------- redaction
def test_redact_tokens() -> None:
    text = (
        "token ghp_"
        + "a" * 36
        + " and github_pat_"
        + "B" * 40
        + " Authorization: Bearer "
        + "z" * 30
    )
    out = redact(text)
    assert "ghp_" not in out and "github_pat_" not in out and "z" * 30 not in out
    assert redact("my-secret-value here", ["my-secret-value"]) == "[REDACTED] here"
