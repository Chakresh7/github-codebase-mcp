# GitHub + Codebase Context MCP Server

A **read-only** [MCP](https://modelcontextprotocol.io) server, built with Python and FastMCP, that
gives AI agents deep context on GitHub repositories and local clones. It covers repo overviews,
file browsing and reading, code search, symbol lookup, issue and PR triage summaries,
dependency risk analysis, architecture summaries and git history/blame. Repository and
directory allowlists limit what it can reach.

## Features

| Area | Tools |
|---|---|
| Repository | `get_repo_overview`, `list_repo_contents`, `get_file_content` |
| Code | `search_code` (GitHub code search), `find_symbol_or_definition` |
| Issues | `list_issues`, `get_issue`, `summarize_issue` |
| Pull requests | `list_pull_requests`, `get_pull_request`, `summarize_pull_request` |
| Structure | `analyze_dependencies`, `get_repo_structure_summary` |
| History | `get_file_history` (commits plus blame ownership) |
| Local clones | `index_local_repo`, `search_local_code`, `read_local_file` |

`find_symbol_or_definition`, `analyze_dependencies`, `get_repo_structure_summary` and
`get_file_history` take either `owner` + `repo` (GitHub) **or** `local_path` (a clone), so you
can work on a clone without spending API quota.

**Resources:** `repo://{owner}/{repo}/overview`, `repo://{owner}/{repo}/tree/{path}`,
`repo://{owner}/{repo}/file/{path}`, `local://{absolute_path}/summary`

**Prompts:** `triage_issue`, `pr_review_checklist`, `explain_codebase_area`, `onboarding_summary`

Every tool is annotated `readOnlyHint=true`. v1 has no write operations.

## Quick start

```bash
uv sync
cp .env.example .env        # then set GITHUB_TOKEN, ALLOWED_REPOS, LOCAL_PATH_ALLOWLIST
uv run github-mcp           # stdio transport
```

Without any GitHub credentials, set `LOCAL_ONLY=true` to run just the local tools.

### Claude Code

```bash
claude mcp add github-codebase \
  -e GITHUB_TOKEN=github_pat_xxx \
  -e ALLOWED_REPOS="my-org/*" \
  -e LOCAL_PATH_ALLOWLIST=/home/me/src \
  -- uv --directory /path/to/github_dev_mcp run github-mcp
```

### Claude Desktop (`claude_desktop_config.json`)

```json
{
  "mcpServers": {
    "github-codebase": {
      "command": "uv",
      "args": ["--directory", "/path/to/github_dev_mcp", "run", "github-mcp"],
      "env": {
        "GITHUB_TOKEN": "github_pat_xxx",
        "ALLOWED_REPOS": "octocat/hello-world,my-org/*",
        "LOCAL_PATH_ALLOWLIST": "/home/me/src"
      }
    }
  }
}
```

## Two deployment modes

| | `AUTH_MODE=token` (default) | `AUTH_MODE=github_oauth` |
|---|---|---|
| Who uses it | You (or your team) on a private server | **Anyone**: a hosted connector |
| GitHub identity | One operator credential (PAT or GitHub App) | **Each user's own** GitHub account, via sign-in |
| What users can see | Repos in `ALLOWED_REPOS` | Whatever *their* GitHub account can see (optionally restricted by `ALLOWED_REPOS`) |
| Transport | stdio or HTTP + `MCP_AUTH_TOKEN` | HTTP + OAuth (works as a claude.ai custom connector) |
| Local clone tools | Yes (within `LOCAL_PATH_ALLOWLIST`) | **Disabled** (a hosted server never exposes its disk) |
| Rate limits | The operator's GitHub quota | Each user's own quota, plus a per-user throttle |

## Hosted multi-user connector

Anyone can add your server as a connector, sign in with GitHub, and explore the
repositories *their* account can access. No shared token exists, so nobody can see your private
repos, and one user's cached data never reaches another (caches are partitioned per user).

1. **Create a GitHub OAuth App** (Settings → Developer settings → OAuth Apps):
   - Homepage URL: `https://mcp.example.com`
   - Authorization callback URL: `https://mcp.example.com/auth/callback`
   - Scopes: `read:user` (the default) gives access to **public repos only**. To let users read
     their private repos, set `GITHUB_OAUTH_SCOPES=read:user,repo`. Note that GitHub's `repo`
     scope also grants write access; this server never writes, but users will see that on the
     consent screen. For fine-grained, read-only access to private repos, use a **GitHub App's**
     client ID and secret instead (permissions: Contents, Issues, Pull requests, Metadata: Read)
     with `GITHUB_OAUTH_SCOPES=user`.
2. **Configure** (environment variables, never baked into the image):
   ```bash
   AUTH_MODE=github_oauth
   TRANSPORT=http
   GITHUB_OAUTH_CLIENT_ID=Ov23li...
   GITHUB_OAUTH_CLIENT_SECRET=...
   PUBLIC_BASE_URL=https://mcp.example.com
   OAUTH_JWT_SIGNING_KEY=$(openssl rand -hex 32)
   PER_USER_REQUESTS_PER_MINUTE=60
   FASTMCP_HOME=/data            # persistent volume for OAuth state
   ```
3. **Deploy** the `Dockerfile` to any HTTPS host (Fly.io, Railway, Render, Cloud Run) or behind
   Caddy or nginx with TLS. Mount a volume at `/data` so sign-ins survive restarts.
4. **Connect:** in Claude, choose *Add custom connector* and enter `https://mcp.example.com/mcp`.
   Users get a consent screen, sign in with GitHub, and are connected.

How it works: FastMCP's GitHub OAuth proxy handles MCP OAuth with clients (dynamic client
registration and PKCE). Clients only ever hold server-issued session tokens. Users' GitHub
tokens are stored encrypted on the server and attached per request, so every GitHub call is
made as the signed-in user.

Operating notes:
- Run a **single instance**, or point the OAuth storage and the throttle at shared
  infrastructure first. Both are in-process or on local disk by default.
- github.com only; GitHub Enterprise Server isn't supported in this mode yet.
- `ALLOWED_REPOS` still works and restricts *every* user to that list (useful for an org-only
  connector).

## Authentication (token mode)

Credentials are read **only from environment variables**. They are held as secrets, redacted
from logs and never returned by any tool.

| Method | Configure | Notes |
|---|---|---|
| **Fine-grained PAT** (recommended) | `GITHUB_TOKEN=github_pat_…` | Select only the repositories you need |
| **GitHub App** | `GITHUB_APP_ID`, `GITHUB_APP_PRIVATE_KEY` (PEM or path), optional `GITHUB_APP_INSTALLATION_ID` | Mints read-only installation tokens and refreshes them 5 min before they expire; picks the installation per repository |
| Classic PAT | `GITHUB_TOKEN=ghp_…` | Works, but logs a warning; also warns about write scopes |

**Minimum fine-grained PAT permissions** (repository permissions, all *Read-only*):
Contents, Issues, Pull requests, Metadata.

The server detects the token type and checks it against GitHub at startup
(`VALIDATE_TOKEN_ON_STARTUP=true`). It refuses to start if no credentials are configured and
`LOCAL_ONLY` is not set.

## Security model

- **Repository allowlist:** `ALLOWED_REPOS=owner/repo,owner/*`. With
  `ENFORCE_REPO_ALLOWLIST=true` (the default) and an empty list, **every** repository is denied.
  Code search queries may not use `repo:`, `org:`, `user:` or `is:` qualifiers, so search cannot
  reach outside the allowlist.
- **Local path jail:** only directories in `LOCAL_PATH_ALLOWLIST` are readable. Paths are
  resolved with symlinks followed, so `..`, absolute paths elsewhere and symlinks pointing out
  are rejected. Git metadata is only read when the work tree itself is inside the jail, and
  credentials are stripped from remote URLs.
- **No shell:** ripgrep and git run with argument lists; user input goes after `--` or `-e`.
- **Input validation:** owner, repo, ref and path are checked before any request is made.
- **Rate limits:** remaining quota is tracked per resource. Responses are cached with ETag
  revalidation (a 304 doesn't use quota). 5xx errors, network errors and secondary limits are
  retried with exponential backoff and jitter. When the primary limit runs out, the error says
  when it resets.
- **HTTP transport:** `TRANSPORT=http` requires `MCP_AUTH_TOKEN` (at least 16 characters),
  compared in constant time. The server binds to `127.0.0.1` by default and warns on any other
  host; put TLS in front of it.
- **Errors** are agent-readable: `[code] (HTTP status) message. Suggestion: …`. Unexpected
  exceptions are logged to stderr and masked in the response.
- **Logging** goes to stderr only; stdout carries the MCP protocol.

## HTTP mode

```bash
TRANSPORT=http MCP_AUTH_TOKEN="$(openssl rand -hex 32)" uv run github-mcp
# clients connect to http://127.0.0.1:8000/mcp with "Authorization: Bearer <token>"
```

## Development

```bash
uv sync
uv run ruff check . && uv run ruff format --check .
uv run mypy                       # strict
uv run pytest --cov=github_mcp    # unit + in-process MCP client integration tests
./scripts/inspect.sh              # MCP Inspector (scripts/inspect.ps1 on Windows)
```

Architecture: the tools are thin wrappers. They validate input, apply the authorization
checks, call a service and return a Pydantic model. The services work against a `RepoBackend`
protocol with two implementations, `GitHubBackend` (REST + GraphQL over async httpx) and
`LocalBackend` (filesystem + git). Dependency, structure and symbol analysis are written once
and work on both.

```
src/github_mcp/
  server.py         FastMCP app, lifespan (token check), transports, bearer auth
  config.py         pydantic-settings, startup requirement checks
  security.py       validators, RepoAuthorizer, LocalPathJail
  auth.py           PAT + GitHub App token providers
  github_client.py  retries, rate limits, ETag/TTL cache, pagination, GraphQL, error mapping
  local_repo.py     gitignore-aware walking, ripgrep/Python search, git log/blame
  backends/         RepoBackend protocol, GitHubBackend, LocalBackend
  services/         repo, code, issues, prs, deps (+parsers), structure, history
  tools/            MCP tool registration
  resources.py, prompts.py, models.py, errors.py
```

See `tests/evals/questions.md` for the evaluation set.

## Limits (v1)

- GitHub code search covers the default branch only and gives no line numbers. Use a local
  clone with `search_local_code` for exact results.
- Symbol lookup is regex-based (no tree-sitter yet).
- Dependency risk flags are offline heuristics: no registry or advisory lookups.
- No write operations (creating issues, commenting, merging) by design.
