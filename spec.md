**GitHub + Codebase Context MCP Server**  
**Spec (Python + FastMCP) — Clean, Production-Oriented Design**

### 1. Goal & Scope

Build a focused MCP server that gives AI agents deep, actionable understanding of GitHub repositories and local codebases.

**Core capabilities:**

- Repository metadata & overview
- Code search (content + path)
- File reading with smart context
- Issue & PR analysis / triage / summarization
- Dependency analysis
- Basic git history / blame insights
- Local cloned-repo support + remote GitHub API

**Non-goals (keep it focused):**

- Full CI/CD control
- Writing code / creating PRs (can be Phase 2)
- Full semantic search / embeddings (can be added later)

---

### 2. Recommended Stack

```text
Python 3.11+
fastmcp >= 2.0 (or latest stable)
PyGithub or httpx + GitHub REST/GraphQL
gitpython (for local git operations)
pathspec / fnmatch (ignore patterns)
rich / logging (structured logs to stderr only)
pydantic (for strong models)
python-dotenv
```

Optional later:

- `tree-sitter` + language parsers (for better structural understanding)
- `chromadb` or `lancedb` (local semantic index)

---

### 3. Project Structure (Clean Layout)

```text
github-codebase-mcp/
├── pyproject.toml / requirements.txt
├── .env.example
├── README.md
├── src/
│   └── github_mcp/
│       ├── __init__.py
│       ├── server.py              # Main FastMCP entrypoint
│       ├── config.py              # Settings & env loading
│       ├── models.py              # Pydantic models
│       ├── github_client.py       # GitHub API wrapper
│       ├── local_repo.py          # Local filesystem + git operations
│       ├── tools/
│       │   ├── __init__.py
│       │   ├── repo.py
│       │   ├── code.py
│       │   ├── issues.py
│       │   ├── prs.py
│       │   └── deps.py
│       ├── resources.py           # MCP Resources
│       └── prompts.py             # MCP Prompts
├── tests/
└── scripts/
    └── inspect.sh
```

---

### 4. Tool Design Principles (Very Important)

| Principle | Recommendation |
|---------|----------------|
| **Naming** | Verb + clear noun (`get_repo_overview`, `search_code`, `summarize_pull_request`) |
| **Focus** | Prefer 8–12 high-value tools over 30 thin wrappers |
| **Schemas** | Strong type hints + Pydantic models. Make required vs optional explicit |
| **Returns** | Always structured JSON-friendly dicts. Never dump huge raw responses |
| **Errors** | Raise clear, agent-readable errors (status + message + suggestion) |
| **Annotations** | Use `readOnlyHint=True` wherever possible |
| **Comments** | Every tool must have a rich docstring that becomes the tool description |
| **Safety** | Never allow arbitrary path traversal. Validate `owner/repo` and file paths |

---

### 5. Recommended Tools (Clean & High-Value Set)

#### A. Repository Level

1. `get_repo_overview(owner: str, repo: str)`

   → stars, language, description, topics, default branch, open issues/PRs count, last push, license, size
2. `list_repo_contents(owner: str, repo: str, path: str = "", ref: str = "HEAD")`

   → tree of files/folders with sizes
3. `get_file_content(owner: str, repo: str, path: str, ref: str = "HEAD", max_lines: int = 300)`

   → content + metadata (size, last modified, language)

#### B. Code Search & Understanding

4. `search_code(owner: str, repo: str, query: str, path: str | None = None, max_results: int = 20)`

   → GitHub code search or local `rg`/`git grep` style results with context lines
5. `find_symbol_or_definition(owner: str, repo: str, symbol: str, language: str | None = None)`

   → basic symbol location (can start simple with regex + path filtering)

#### C. Issues & PRs

6. `list_issues(owner: str, repo: str, state: str = "open", labels: list[str] | None = None, limit: int = 20)`
7. `get_issue(owner: str, repo: str, number: int)`
8. `summarize_issue(owner: str, repo: str, number: int)` → structured summary + key comments
9. `list_pull_requests(...)` + `get_pull_request(...)` + `summarize_pull_request(...)`

#### D. Dependencies & Structure

10. `analyze_dependencies(owner: str, repo: str)`

    → package.json / requirements.txt / pyproject.toml / go.mod etc. summary + outdated risk (basic)
11. `get_repo_structure_summary(owner: str, repo: str, max_depth: int = 3)`

    → high-level architecture view

#### E. Local Support (very useful)

12. `index_local_repo(path: str)` / `search_local_code(path: str, query: str)`

    → work on cloned repos without hitting GitHub API rate limits

---

### 6. Resources (Recommended)

Expose useful read-only context:

- `repo://{owner}/{repo}/overview`
- `repo://{owner}/{repo}/tree/{path}`
- `repo://{owner}/{repo}/file/{path}`
- `local://{absolute_path}/summary`

Resources should be lightweight and cacheable.

---

### 7. Prompts (High Value)

1. `triage_issue` — takes issue number → returns structured triage (priority, type, suggested assignee, related files)
2. `pr_review_checklist` — generates a review checklist based on the PR diff summary
3. `explain_codebase_area` — given a path or symbol, produces a clear explanation
4. `onboarding_summary` — high-level “what is this repo and how do I start contributing”

---

### 8. Best Practices Checklist

**Code Quality**

- One responsibility per tool
- Rich docstrings (these become the tool description the model sees)
- Type hints everywhere
- Pydantic models for complex returns
- All logging goes to **stderr** only
- No `print()` to stdout

**Security & Safety**

- Validate `owner` and `repo` (alphanumeric + `-_./`)
- Restrict local path access (optional allowlist)
- Never execute arbitrary shell commands from tool arguments
- Respect GitHub rate limits (add simple caching or backoff)

**Performance**

- Cache repo metadata and file trees for a short TTL
- Truncate large file contents intelligently
- Prefer GraphQL for multi-field fetches when possible

**Testing**

- Use MCP Inspector heavily
- Write unit tests for the GitHub client and local repo helpers
- Create 8–10 realistic evaluation questions later (as per MCP skill)

---

### 9. Configuration

```python
# config.py
from pydantic_settings import BaseSettings

class Settings(BaseSettings):
    github_token: str | None = None          # GITHUB_TOKEN
    default_owner: str | None = None
    cache_ttl_seconds: int = 300
    max_file_lines: int = 400
    allow_local_paths: bool = True
    local_path_allowlist: list[str] = []

    class Config:
        env_file = ".env"
```

---

### 10. Implementation Order (Recommended)

1. Project scaffolding + FastMCP server skeleton
2. Config + GitHub client (auth + basic requests)
3. Core tools: `get_repo_overview`, `get_file_content`, `list_repo_contents`
4. Code search tool
5. Issues + PR tools + summarization helpers
6. Local repo support
7. Resources + Prompts
8. Polish error messages + annotations
9. MCP Inspector testing + evaluation questions

---

### 11. Authentication & Authorization (Critical Addition)

A production-quality GitHub MCP server **must** handle authentication and authorization properly. Agents should never be given unrestricted access.

#### 11.1 Authentication to GitHub

**Supported methods (in order of preference):**

| Method | Use Case | Notes |
|--------|----------|-------|
| **Fine-grained Personal Access Token (PAT)** | Personal / single-user servers | Recommended for most portfolio & personal projects |
| **GitHub App** | Multi-user or organization use | Best for production / shared servers |
| **Classic PAT** | Quick prototyping only | Avoid in production |
| **OAuth App** | User-facing applications | More complex, usually not needed for MCP |

**Implementation requirements:**

- Load the token **only** from environment variables (`GITHUB_TOKEN` or `GITHUB_APP_`*)
- Never hardcode tokens
- Support both classic and fine-grained PATs
- Prefer **fine-grained PATs** with minimal required permissions
- Automatically detect token type and adjust behavior if needed
- Clear error messages when the token is missing, expired, or has insufficient scopes

**Recommended minimum scopes / permissions for fine-grained PAT:**

- Repository access: Only the repos the user explicitly allows
- Permissions:
  - Contents: Read
  - Issues: Read
  - Pull requests: Read
  - Metadata: Read
  - (Optional later) Workflows / Actions if you add CI tools

#### 11.2 Authorization Model (What the Agent Can Access)

The server must enforce **least privilege**:

1. **Repo Allowlist / Denylist** (highly recommended)
   - Configuration option: `ALLOWED_REPOS = ["owner/repo1", "owner/repo2"]` or `["owner/*"]`
   - If allowlist is set → reject any request outside it
   - Support wildcards carefully
2. **Read-only by default**
   - All tools should be marked `readOnlyHint=True` unless you explicitly add write tools later
   - Do **not** implement write operations (create issue, comment, merge PR, etc.) in v1
3. **Local filesystem restrictions**
   - `LOCAL_PATH_ALLOWLIST` — only allow specific directories
   - Reject any path outside the allowlist (prevent path traversal)
   - Optionally force the agent to work only inside a designated `WORKSPACE_ROOT`
4. **Rate limiting & abuse protection**
   - Track GitHub API remaining rate limit
   - Return clear “rate limit exceeded” errors with reset time
   - Optional simple in-memory or Redis-based request throttling per tool

#### 11.3 Token Handling Best Practices

```python
# Recommended pattern in config.py
class Settings(BaseSettings):
    github_token: str | None = Field(None, validation_alias="GITHUB_TOKEN")
    github_app_id: str | None = None
    github_app_private_key: str | None = None   # or path to .pem
    allowed_repos: list[str] = Field(default_factory=list)
    local_path_allowlist: list[str] = Field(default_factory=list)
    enforce_repo_allowlist: bool = True
```

- Use `pydantic-settings` with proper validation
- On startup, validate that a token exists and has at least basic access
- Log token presence (never the actual token) at INFO level to stderr
- Support both user tokens and GitHub App installation tokens

#### 11.4 Optional: MCP Server-Level Authentication

If you later expose this server remotely (HTTP/SSE or Cloudflare):

- Add simple API key / Bearer token authentication at the MCP transport level
- Or use FastMCP’s built-in auth providers if available
- Never expose a GitHub token-powered server publicly without additional auth

---

### Updated Security Summary (Add this to Best Practices)

- Authentication is mandatory (token required)
- Authorization via repo allowlist + path allowlist
- All tools are read-only in v1
- Tokens only from environment
- Clear, agent-friendly error messages for auth failures
- Rate limit awareness

---

