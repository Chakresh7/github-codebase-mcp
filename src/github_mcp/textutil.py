"""Text helpers: language detection, binary sniffing, line windowing, excerpts."""

from __future__ import annotations

import posixpath
from dataclasses import dataclass

EXTENSION_LANGUAGES: dict[str, str] = {
    ".py": "Python",
    ".pyi": "Python",
    ".ipynb": "Jupyter Notebook",
    ".js": "JavaScript",
    ".mjs": "JavaScript",
    ".cjs": "JavaScript",
    ".jsx": "JavaScript",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".mts": "TypeScript",
    ".cts": "TypeScript",
    ".go": "Go",
    ".rs": "Rust",
    ".java": "Java",
    ".kt": "Kotlin",
    ".kts": "Kotlin",
    ".scala": "Scala",
    ".rb": "Ruby",
    ".php": "PHP",
    ".cs": "C#",
    ".fs": "F#",
    ".c": "C",
    ".h": "C",
    ".cpp": "C++",
    ".cc": "C++",
    ".cxx": "C++",
    ".hpp": "C++",
    ".hh": "C++",
    ".m": "Objective-C",
    ".mm": "Objective-C",
    ".swift": "Swift",
    ".dart": "Dart",
    ".lua": "Lua",
    ".r": "R",
    ".jl": "Julia",
    ".ex": "Elixir",
    ".exs": "Elixir",
    ".erl": "Erlang",
    ".hs": "Haskell",
    ".clj": "Clojure",
    ".elm": "Elm",
    ".vue": "Vue",
    ".svelte": "Svelte",
    ".sh": "Shell",
    ".bash": "Shell",
    ".zsh": "Shell",
    ".ps1": "PowerShell",
    ".psm1": "PowerShell",
    ".bat": "Batchfile",
    ".sql": "SQL",
    ".html": "HTML",
    ".htm": "HTML",
    ".css": "CSS",
    ".scss": "SCSS",
    ".sass": "Sass",
    ".less": "Less",
    ".md": "Markdown",
    ".mdx": "MDX",
    ".rst": "reStructuredText",
    ".json": "JSON",
    ".yaml": "YAML",
    ".yml": "YAML",
    ".toml": "TOML",
    ".xml": "XML",
    ".ini": "INI",
    ".cfg": "INI",
    ".proto": "Protocol Buffers",
    ".graphql": "GraphQL",
    ".gql": "GraphQL",
    ".tf": "HCL",
    ".hcl": "HCL",
    ".zig": "Zig",
    ".nim": "Nim",
    ".sol": "Solidity",
    ".gradle": "Gradle",
}

FILENAME_LANGUAGES: dict[str, str] = {
    "Dockerfile": "Dockerfile",
    "Makefile": "Makefile",
    "CMakeLists.txt": "CMake",
    "Gemfile": "Ruby",
    "Rakefile": "Ruby",
    "Jenkinsfile": "Groovy",
    "Justfile": "Just",
}

# Languages that count as "code" for structure summaries (vs data/docs).
NON_CODE = {"Markdown", "MDX", "reStructuredText", "JSON", "YAML", "TOML", "XML", "INI"}


def detect_language(path: str) -> str | None:
    name = posixpath.basename(path.replace("\\", "/"))
    if name in FILENAME_LANGUAGES:
        return FILENAME_LANGUAGES[name]
    if name.startswith("Dockerfile"):
        return "Dockerfile"
    _, ext = posixpath.splitext(name)
    return EXTENSION_LANGUAGES.get(ext.lower())


def is_binary(data: bytes) -> bool:
    if not data:
        return False
    sample = data[:8192]
    if b"\x00" in sample:
        return True
    # Heuristic: lots of non-text control bytes means binary.
    text_chars = bytes({7, 8, 9, 10, 12, 13, 27} | set(range(0x20, 0x100)) - {0x7F})
    nontext = sample.translate(None, text_chars)
    return len(nontext) / len(sample) > 0.30


def decode_text(data: bytes) -> str:
    for encoding in ("utf-8", "utf-16"):
        try:
            if encoding == "utf-16" and not data.startswith((b"\xff\xfe", b"\xfe\xff")):
                continue
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


@dataclass
class LineWindow:
    content: str
    total_lines: int
    start_line: int
    end_line: int
    truncated: bool
    next_start_line: int | None


def window_lines(
    text: str, start_line: int = 1, max_lines: int = 300, max_chars: int = 200_000
) -> LineWindow:
    """Return lines ``start_line..start_line+max_lines-1`` (1-based) with continuation info."""
    lines = text.splitlines()
    total = len(lines)
    start = max(1, start_line)
    if total == 0:
        return LineWindow("", 0, 0, 0, False, None)
    if start > total:
        return LineWindow("", total, start, start - 1, False, None)
    selected: list[str] = []
    chars = 0
    end = start - 1
    for idx in range(start - 1, min(total, start - 1 + max_lines)):
        line = lines[idx]
        if chars + len(line) > max_chars and selected:
            break
        selected.append(line)
        chars += len(line) + 1
        end = idx + 1
    truncated = end < total
    return LineWindow(
        content="\n".join(selected),
        total_lines=total,
        start_line=start,
        end_line=end,
        truncated=truncated,
        next_start_line=end + 1 if truncated else None,
    )


def excerpt(text: str | None, limit: int = 600) -> tuple[str, bool]:
    """Collapse whitespace-heavy text to ``limit`` chars; returns (text, truncated)."""
    if not text:
        return "", False
    cleaned = "\n".join(line.rstrip() for line in text.strip().splitlines())
    while "\n\n\n" in cleaned:
        cleaned = cleaned.replace("\n\n\n", "\n\n")
    if len(cleaned) <= limit:
        return cleaned, False
    cut = cleaned[:limit]
    space = cut.rfind(" ")
    if space > limit * 0.7:
        cut = cut[:space]
    return cut.rstrip() + " …", True
