"""Code search (GitHub) and backend-agnostic symbol/definition lookup."""

from __future__ import annotations

import asyncio
import posixpath
import re

from github_mcp.backends.base import RepoBackend
from github_mcp.backends.github import CONTENTS_HINT
from github_mcp.errors import InvalidInputError
from github_mcp.github_client import GitHubClient
from github_mcp.models import SearchMatch, SearchResult, SymbolMatch, SymbolResult

# Qualifiers that would widen the search scope beyond the authorized repository.
_SCOPE_QUALIFIERS = re.compile(r"(?i)(?:^|\s)-?(repo|org|user|owner|enterprise|is):")
_SYMBOL_RE = re.compile(r"^[A-Za-z_$][\w$]*(?:(?:\.|::)[A-Za-z_$][\w$]*)*$")


def build_code_search_query(query: str, owner: str, repo: str, path: str | None) -> str:
    query = (query or "").strip()
    if not query:
        raise InvalidInputError("Search query must not be empty.")
    if len(query) > 256:
        raise InvalidInputError("Search query is too long (max 256 characters).")
    if _SCOPE_QUALIFIERS.search(query):
        raise InvalidInputError(
            "The query may not contain repo:/org:/user:/is: qualifiers; scope is set by "
            "owner/repo.",
            suggestion="Remove the qualifier; other qualifiers like language:, extension:, "
            "filename: are allowed.",
        )
    q = f"{query} repo:{owner}/{repo}"
    if path:
        q += f" path:{path}"
    return q


async def search_code(
    client: GitHubClient, owner: str, repo: str, query: str, path: str | None, max_results: int
) -> SearchResult:
    q = build_code_search_query(query, owner, repo, path)
    data = await client.get(
        "/search/code",
        params={"q": q, "per_page": min(100, max_results)},
        accept="application/vnd.github.text-match+json",
        owner=owner,
        repo=repo,
        what=f"code search in {owner}/{repo}",
        permission_hint=CONTENTS_HINT,
    )
    matches: list[SearchMatch] = []
    for item in data.get("items", [])[:max_results]:
        fragments = [tm.get("fragment", "") for tm in item.get("text_matches", []) or []]
        snippet = "\n…\n".join(f.strip("\n") for f in fragments[:3])[:1500]
        matches.append(
            SearchMatch(path=item.get("path", ""), snippet=snippet, url=item.get("html_url"))
        )
    total = int(data.get("total_count", len(matches)))
    notes = [
        "GitHub code search indexes the default branch only and does not return line numbers; "
        "use get_file_content to read exact lines, or search_local_code on a clone.",
    ]
    if data.get("incomplete_results"):
        notes.append("GitHub reported incomplete results (search timed out server-side).")
    return SearchResult(
        source=f"{owner}/{repo}",
        query=query,
        backend="github-code-search",
        total_count=total,
        matches=matches,
        truncated=total > len(matches),
        notes=notes,
    )


# --------------------------------------------------------------------------- symbols
_MODS = r"(?:(?:public|private|protected|internal|static|final|abstract|sealed|override|virtual|async|synchronized|open|suspend|inline|export|default|readonly|extern|unsafe|pub(?:\([^)]*\))?)\s+)*"  # noqa: E501

LANGUAGE_EXTENSIONS: dict[str, set[str]] = {
    "python": {".py", ".pyi"},
    "javascript": {".js", ".jsx", ".mjs", ".cjs"},
    "typescript": {".ts", ".tsx", ".mts", ".cts"},
    "go": {".go"},
    "rust": {".rs"},
    "java": {".java"},
    "kotlin": {".kt", ".kts"},
    "csharp": {".cs"},
    "ruby": {".rb"},
    "php": {".php"},
    "c": {".c", ".h"},
    "cpp": {".cpp", ".cc", ".cxx", ".hpp", ".hh", ".h"},
    "swift": {".swift"},
}
LANGUAGE_ALIASES = {
    "py": "python",
    "js": "javascript",
    "ts": "typescript",
    "golang": "go",
    "rs": "rust",
    "c#": "csharp",
    "cs": "csharp",
    "c++": "cpp",
    "kt": "kotlin",
    "rb": "ruby",
}

# (kind, pattern) - "{s}" is replaced by the escaped symbol name.
_PATTERNS: dict[str, list[tuple[str, str]]] = {
    "python": [
        ("function", r"^\s*(?:async\s+)?def\s+{s}\s*\("),
        ("class", r"^\s*class\s+{s}\b"),
        ("variable", r"^{s}\s*(?::[^=]+)?=(?!=)"),
    ],
    "javascript": [
        ("function", r"^\s*" + _MODS + r"(?:async\s+)?function\s*\*?\s*{s}\s*\("),
        ("class", r"^\s*" + _MODS + r"class\s+{s}\b"),
        ("variable", r"^\s*" + _MODS + r"(?:const|let|var)\s+{s}\s*(?::[^=]+)?="),
        ("method", r"^\s*" + _MODS + r"(?:get\s+|set\s+)?{s}\s*\([^)]*\)\s*(?::[^{]+)?\{"),
    ],
    "typescript": [
        ("interface", r"^\s*" + _MODS + r"interface\s+{s}\b"),
        ("type", r"^\s*" + _MODS + r"type\s+{s}\b\s*(?:<[^>]*>)?\s*="),
        ("enum", r"^\s*" + _MODS + r"(?:const\s+)?enum\s+{s}\b"),
    ],
    "go": [
        ("function", r"^func\s+(?:\([^)]*\)\s*)?{s}\s*[\[(]"),
        ("type", r"^\s*type\s+{s}\b"),
        ("variable", r"^\s*(?:var|const)\s+{s}\b"),
    ],
    "rust": [
        ("function", r"^\s*" + _MODS + r"(?:const\s+)?(?:async\s+)?fn\s+{s}\b"),
        ("type", r"^\s*" + _MODS + r"(?:struct|enum|trait|type|union|mod)\s+{s}\b"),
        ("variable", r"^\s*" + _MODS + r"(?:const|static)\s+{s}\b"),
        ("macro", r"^\s*macro_rules!\s*{s}\b"),
    ],
    "java": [
        ("class", r"^\s*" + _MODS + r"(?:class|interface|enum|record|@interface)\s+{s}\b"),
        ("method", r"^\s*" + _MODS + r"(?:<[^>]+>\s+)?[\w<>\[\],.?\s]+\s+{s}\s*\([^;]*$"),
    ],
    "kotlin": [
        (
            "class",
            r"^\s*" + _MODS + r"(?:data\s+|enum\s+|sealed\s+)?(?:class|interface|object)\s+{s}\b",
        ),
        ("function", r"^\s*" + _MODS + r"fun\s+(?:<[^>]+>\s*)?(?:[\w.]+\.)?{s}\s*\("),
        ("variable", r"^\s*" + _MODS + r"(?:val|var)\s+{s}\b"),
    ],
    "csharp": [
        (
            "class",
            r"^\s*" + _MODS + r"(?:partial\s+)?(?:class|interface|struct|enum|record)\s+{s}\b",
        ),
        ("method", r"^\s*" + _MODS + r"[\w<>\[\],.?\s]+\s+{s}\s*(?:<[^>]+>)?\s*\([^;]*$"),
    ],
    "ruby": [
        ("function", r"^\s*def\s+(?:self\.)?{s}\b"),
        ("class", r"^\s*(?:class|module)\s+(?:[\w:]+::)?{s}\b"),
    ],
    "php": [
        ("function", r"^\s*" + _MODS + r"function\s+&?{s}\s*\("),
        ("class", r"^\s*(?:abstract\s+|final\s+)?(?:class|interface|trait|enum)\s+{s}\b"),
    ],
    "c": [
        ("function", r"^[A-Za-z_][\w\s\*]*[\s\*]{s}\s*\([^;]*$"),
        ("type", r"^\s*(?:typedef\s+)?(?:struct|enum|union)\s+{s}\b"),
        ("macro", r"^\s*#\s*define\s+{s}\b"),
    ],
    "cpp": [
        (
            "class",
            r"^\s*(?:template\s*<[^>]*>\s*)?(?:class|struct|enum(?:\s+class)?|union)\s+{s}\b",
        ),
        ("function", r"^[A-Za-z_][\w\s\*&:<>,]*[\s\*&:]{s}\s*\([^;]*$"),
        ("macro", r"^\s*#\s*define\s+{s}\b"),
    ],
    "swift": [
        ("function", r"^\s*" + _MODS + r"func\s+{s}\b"),
        ("type", r"^\s*" + _MODS + r"(?:class|struct|enum|protocol|actor|extension)\s+{s}\b"),
    ],
}
_PATTERNS["typescript"] = _PATTERNS["typescript"] + _PATTERNS["javascript"]

EXT_TO_LANGUAGE: dict[str, str] = {}
for _lang, _exts in LANGUAGE_EXTENSIONS.items():
    for _ext in _exts:
        EXT_TO_LANGUAGE.setdefault(_ext, _lang)


def resolve_language(language: str | None) -> str | None:
    if language is None or not language.strip():
        return None
    key = language.strip().lower()
    key = LANGUAGE_ALIASES.get(key, key)
    if key not in LANGUAGE_EXTENSIONS:
        raise InvalidInputError(
            f"Unsupported language {language!r}.",
            suggestion="Supported: " + ", ".join(sorted(LANGUAGE_EXTENSIONS)),
        )
    return key


def compile_symbol_patterns(name: str, language: str) -> list[tuple[str, re.Pattern[str]]]:
    escaped = re.escape(name)
    return [(kind, re.compile(p.replace("{s}", escaped))) for kind, p in _PATTERNS[language]]


def scan_definitions(path: str, text: str, name: str, max_hits: int = 20) -> list[SymbolMatch]:
    language = EXT_TO_LANGUAGE.get(posixpath.splitext(path)[1].lower())
    if language is None:
        return []
    patterns = compile_symbol_patterns(name, language)
    hits: list[SymbolMatch] = []
    for idx, line in enumerate(text.splitlines(), start=1):
        if len(line) > 1000 or name not in line:
            continue
        for kind, pattern in patterns:
            if pattern.search(line):
                hits.append(
                    SymbolMatch(
                        path=path,
                        line_number=idx,
                        kind=kind,
                        language=language,
                        signature=line.strip()[:240],
                    )
                )
                break
        if len(hits) >= max_hits:
            break
    return hits


async def find_symbol(
    backend: RepoBackend, symbol: str, language: str | None, max_results: int = 20
) -> SymbolResult:
    symbol = (symbol or "").strip()
    if not _SYMBOL_RE.match(symbol) or len(symbol) > 200:
        raise InvalidInputError(
            f"Invalid symbol {symbol!r}.",
            suggestion="Pass an identifier such as 'UserService', 'parse_config' or "
            "'Router.handle'.",
        )
    name = re.split(r"\.|::", symbol)[-1]
    lang = resolve_language(language)
    extensions = LANGUAGE_EXTENSIONS[lang] if lang else set(EXT_TO_LANGUAGE)
    candidates = await backend.candidate_files(name, extensions, limit=25)

    sem = asyncio.Semaphore(6)

    async def scan(path: str) -> list[SymbolMatch]:
        async with sem:
            text = await backend.read_text(path, max_bytes=1_000_000)
        return scan_definitions(path, text, name) if text else []

    results = await asyncio.gather(*(scan(p) for p in candidates))
    matches = [m for group in results for m in group]
    # Prefer type/class definitions, then functions, then the rest.
    order = {"class": 0, "interface": 0, "type": 0, "enum": 0, "function": 1, "method": 1}
    matches.sort(key=lambda m: (order.get(m.kind, 2), m.path, m.line_number))
    notes = ["Regex-based detection: may miss unusual formatting or report look-alikes."]
    if not candidates:
        notes.append("No files mention this name; check spelling or try without language.")
    return SymbolResult(
        source=backend.source,
        symbol=symbol,
        matches=matches[:max_results],
        files_scanned=len(candidates),
        notes=notes,
    )
