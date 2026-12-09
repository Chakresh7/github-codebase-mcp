"""Settings loaded from environment variables (and an optional ``.env`` file).

Secrets are only ever read from the environment and are held as ``SecretStr`` so
they never appear in reprs or logs.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

StrList = Annotated[list[str], NoDecode]


def _split_list(value: Any) -> Any:
    """Accept JSON arrays (``["a","b"]``) or comma/newline separated strings."""
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        if text.startswith("["):
            parsed = json.loads(text)
            if not isinstance(parsed, list):
                raise ValueError("expected a JSON array")
            return [str(v).strip() for v in parsed if str(v).strip()]
        return [part.strip() for part in text.replace("\n", ",").split(",") if part.strip()]
    return value


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Deployment mode ---------------------------------------------------------
    auth_mode: Literal["token", "github_oauth"] = Field(
        default="token",
        validation_alias="AUTH_MODE",
        description="token: one operator credential (PAT/App) for a private server. "
        "github_oauth: hosted multi-user connector; every user signs in with GitHub and "
        "the server acts with *their* token.",
    )

    # --- Multi-user GitHub OAuth (AUTH_MODE=github_oauth) -------------------------
    github_oauth_client_id: str | None = Field(
        default=None, validation_alias="GITHUB_OAUTH_CLIENT_ID"
    )
    github_oauth_client_secret: SecretStr | None = Field(
        default=None, validation_alias="GITHUB_OAUTH_CLIENT_SECRET"
    )
    public_base_url: str | None = Field(
        default=None,
        validation_alias="PUBLIC_BASE_URL",
        description="Public HTTPS origin users reach, e.g. https://mcp.example.com",
    )
    github_oauth_scopes: StrList = Field(
        default_factory=lambda: ["read:user"],
        validation_alias="GITHUB_OAUTH_SCOPES",
        description="OAuth App scopes. read:user = public repos only; add 'repo' for private "
        "repos. With a GitHub App's client credentials use 'user'.",
    )
    oauth_jwt_signing_key: SecretStr | None = Field(
        default=None, validation_alias="OAUTH_JWT_SIGNING_KEY"
    )
    oauth_allowed_redirect_uris: StrList = Field(
        default_factory=list, validation_alias="OAUTH_ALLOWED_REDIRECT_URIS"
    )
    per_user_requests_per_minute: int = Field(
        default=60, ge=0, validation_alias="PER_USER_REQUESTS_PER_MINUTE"
    )

    # --- GitHub authentication (AUTH_MODE=token) ----------------------------------
    github_token: SecretStr | None = Field(default=None, validation_alias="GITHUB_TOKEN")
    github_app_id: str | None = Field(default=None, validation_alias="GITHUB_APP_ID")
    github_app_private_key: SecretStr | None = Field(
        default=None,
        validation_alias="GITHUB_APP_PRIVATE_KEY",
        description="PEM contents (\\n escapes allowed) or a path to a .pem file.",
    )
    github_app_installation_id: int | None = Field(
        default=None, validation_alias="GITHUB_APP_INSTALLATION_ID"
    )
    github_api_url: str = Field(default="https://api.github.com", validation_alias="GITHUB_API_URL")
    github_graphql_url: str | None = Field(default=None, validation_alias="GITHUB_GRAPHQL_URL")
    validate_token_on_startup: bool = Field(
        default=True, validation_alias="VALIDATE_TOKEN_ON_STARTUP"
    )

    # --- Authorization -----------------------------------------------------------
    default_owner: str | None = Field(default=None, validation_alias="DEFAULT_OWNER")
    allowed_repos: StrList = Field(default_factory=list, validation_alias="ALLOWED_REPOS")
    enforce_repo_allowlist: bool | None = Field(
        default=None,
        validation_alias="ENFORCE_REPO_ALLOWLIST",
        description="Default: on in token mode, off in github_oauth mode (each user's own "
        "GitHub permissions are the boundary; set ALLOWED_REPOS to restrict further).",
    )
    allow_local_paths: bool = Field(default=True, validation_alias="ALLOW_LOCAL_PATHS")
    local_path_allowlist: StrList = Field(
        default_factory=list, validation_alias="LOCAL_PATH_ALLOWLIST"
    )
    local_only: bool = Field(default=False, validation_alias="LOCAL_ONLY")

    # --- Limits & performance ----------------------------------------------------
    cache_ttl_seconds: int = Field(default=300, ge=0, validation_alias="CACHE_TTL_SECONDS")
    cache_max_entries: int = Field(default=2048, ge=16, validation_alias="CACHE_MAX_ENTRIES")
    max_file_lines: int = Field(default=400, ge=10, validation_alias="MAX_FILE_LINES")
    max_file_bytes: int = Field(default=1_000_000, ge=1024, validation_alias="MAX_FILE_BYTES")
    http_timeout_seconds: float = Field(default=20.0, gt=0, validation_alias="HTTP_TIMEOUT_SECONDS")
    max_retries: int = Field(default=3, ge=0, le=10, validation_alias="MAX_RETRIES")
    max_retry_wait_seconds: float = Field(
        default=15.0, ge=0, validation_alias="MAX_RETRY_WAIT_SECONDS"
    )
    local_search_timeout_seconds: float = Field(
        default=15.0, gt=0, validation_alias="LOCAL_SEARCH_TIMEOUT_SECONDS"
    )

    # --- Transport ---------------------------------------------------------------
    transport: Literal["stdio", "http"] = Field(default="stdio", validation_alias="TRANSPORT")
    http_host: str = Field(default="127.0.0.1", validation_alias="HTTP_HOST")
    # PORT is what Render/Railway/Heroku/Cloud Run inject; HTTP_PORT wins if both are set.
    http_port: int = Field(
        default=8000, ge=1, le=65535, validation_alias=AliasChoices("HTTP_PORT", "PORT")
    )
    http_path: str = Field(default="/mcp", validation_alias="HTTP_PATH")
    mcp_auth_token: SecretStr | None = Field(default=None, validation_alias="MCP_AUTH_TOKEN")

    log_level: str = Field(default="INFO", validation_alias="LOG_LEVEL")

    @field_validator(
        "allowed_repos",
        "local_path_allowlist",
        "github_oauth_scopes",
        "oauth_allowed_redirect_uris",
        mode="before",
    )
    @classmethod
    def _parse_lists(cls, value: Any) -> Any:
        return _split_list(value)

    @field_validator(
        "github_token",
        "mcp_auth_token",
        "github_app_private_key",
        "github_oauth_client_secret",
        "oauth_jwt_signing_key",
        mode="before",
    )
    @classmethod
    def _blank_secret_is_none(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator(
        "github_app_id",
        "default_owner",
        "github_oauth_client_id",
        "public_base_url",
        "enforce_repo_allowlist",
        mode="before",
    )
    @classmethod
    def _blank_is_none(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("github_api_url")
    @classmethod
    def _strip_slash(cls, value: str) -> str:
        return value.rstrip("/")

    @model_validator(mode="after")
    def _derive(self) -> Settings:
        if self.github_graphql_url is None:
            api = self.github_api_url
            # github.com: https://api.github.com/graphql ; GHES: https://host/api/v3 -> /api/graphql
            if api.endswith("/api/v3"):
                self.github_graphql_url = api[: -len("/v3")] + "/graphql"
            else:
                self.github_graphql_url = api + "/graphql"
        if (self.github_app_id is None) != (self.github_app_private_key is None):
            raise ValueError(
                "GITHUB_APP_ID and GITHUB_APP_PRIVATE_KEY must be set together "
                "(or neither) to use GitHub App authentication."
            )
        return self

    # --- Derived helpers -----------------------------------------------------------
    @property
    def multi_user(self) -> bool:
        return self.auth_mode == "github_oauth"

    @property
    def repo_allowlist_enforced(self) -> bool:
        if self.enforce_repo_allowlist is not None:
            return self.enforce_repo_allowlist
        if self.multi_user:
            return bool(self.allowed_repos)
        return True

    @property
    def local_paths_enabled(self) -> bool:
        """Hosted multi-user servers must never expose their own filesystem."""
        return self.allow_local_paths and not self.multi_user

    @property
    def uses_github_app(self) -> bool:
        return self.github_app_id is not None and self.github_app_private_key is not None

    @property
    def has_github_auth(self) -> bool:
        return self.uses_github_app or self.github_token is not None

    def load_app_private_key(self) -> str:
        """Return the GitHub App private key PEM, reading it from disk if a path was given."""
        if self.github_app_private_key is None:
            raise ValueError("GITHUB_APP_PRIVATE_KEY is not set")
        raw = self.github_app_private_key.get_secret_value().strip()
        if "-----BEGIN" in raw:
            return raw.replace("\\n", "\n")
        path = Path(raw).expanduser()
        if not path.is_file():
            raise ValueError(
                "GITHUB_APP_PRIVATE_KEY is neither PEM content nor a readable file path."
            )
        return path.read_text(encoding="utf-8")


class ConfigurationError(RuntimeError):
    """Raised when the server is misconfigured and must not start."""


def _check_multi_user(settings: Settings) -> None:
    missing = [
        name
        for name, value in (
            ("GITHUB_OAUTH_CLIENT_ID", settings.github_oauth_client_id),
            ("GITHUB_OAUTH_CLIENT_SECRET", settings.github_oauth_client_secret),
            ("PUBLIC_BASE_URL", settings.public_base_url),
        )
        if value is None
    ]
    if missing:
        raise ConfigurationError(
            "AUTH_MODE=github_oauth requires " + ", ".join(missing) + ". Create a GitHub OAuth "
            "App (or GitHub App) with callback URL <PUBLIC_BASE_URL>/auth/callback."
        )
    if settings.transport != "http":
        raise ConfigurationError("AUTH_MODE=github_oauth requires TRANSPORT=http.")
    if settings.local_only:
        raise ConfigurationError("LOCAL_ONLY cannot be combined with AUTH_MODE=github_oauth.")
    if settings.github_token is not None or settings.uses_github_app:
        raise ConfigurationError(
            "AUTH_MODE=github_oauth acts with each user's own token; remove GITHUB_TOKEN / "
            "GITHUB_APP_* so no shared operator credential can leak to users."
        )
    if "github.com" not in settings.github_api_url:
        raise ConfigurationError(
            "AUTH_MODE=github_oauth currently supports github.com only (not GHES)."
        )
    if not settings.github_oauth_scopes:
        raise ConfigurationError("GITHUB_OAUTH_SCOPES must not be empty (use read:user).")


def check_startup_requirements(settings: Settings) -> None:
    """Fail fast on configurations that would be unsafe or unusable."""
    if settings.multi_user:
        _check_multi_user(settings)
        return
    if not settings.local_only and not settings.has_github_auth:
        raise ConfigurationError(
            "No GitHub credentials configured. Set GITHUB_TOKEN (fine-grained PAT recommended) "
            "or GITHUB_APP_ID + GITHUB_APP_PRIVATE_KEY. To run with local repository tools only, "
            "set LOCAL_ONLY=true."
        )
    if settings.local_only and not settings.allow_local_paths:
        raise ConfigurationError(
            "LOCAL_ONLY=true but ALLOW_LOCAL_PATHS=false: no tools would be usable."
        )
    if settings.transport == "http" and settings.mcp_auth_token is None:
        raise ConfigurationError(
            "TRANSPORT=http requires MCP_AUTH_TOKEN. Never expose a GitHub-token-powered "
            "server over HTTP without authentication."
        )
    if settings.mcp_auth_token is not None and len(settings.mcp_auth_token.get_secret_value()) < 16:
        raise ConfigurationError("MCP_AUTH_TOKEN must be at least 16 characters long.")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
