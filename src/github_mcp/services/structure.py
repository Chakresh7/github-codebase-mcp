"""High-level architecture view of a repository (GitHub or local)."""

from __future__ import annotations

import posixpath
import re
from collections import Counter

from github_mcp.backends.base import RepoBackend, TreeEntry
from github_mcp.models import DirSummary, StructureSummary
from github_mcp.textutil import detect_language

DIR_ROLES = {
    "src": "source",
    "lib": "source",
    "app": "application",
    "apps": "applications",
    "packages": "monorepo packages",
    "pkg": "library packages",
    "internal": "internal packages",
    "cmd": "entry points (binaries)",
    "server": "server",
    "client": "client",
    "api": "api",
    "web": "web frontend",
    "frontend": "frontend",
    "backend": "backend",
    "core": "core",
    "tests": "tests",
    "test": "tests",
    "__tests__": "tests",
    "spec": "tests",
    "e2e": "e2e tests",
    "docs": "documentation",
    "doc": "documentation",
    "examples": "examples",
    "example": "examples",
    "samples": "examples",
    "scripts": "tooling scripts",
    "bin": "scripts",
    "tools": "tooling",
    "config": "configuration",
    "configs": "configuration",
    ".github": "GitHub config / CI",
    "deploy": "deployment",
    "deployments": "deployment",
    "infra": "infrastructure",
    "terraform": "infrastructure",
    "k8s": "kubernetes",
    "helm": "kubernetes",
    "charts": "kubernetes",
    "migrations": "database migrations",
    "assets": "static assets",
    "static": "static assets",
    "public": "static assets",
    "benchmarks": "benchmarks",
    "bench": "benchmarks",
    "vendor": "vendored deps",
    "third_party": "vendored deps",
    "components": "UI components",
    "include": "headers",
}
ENTRY_POINT_NAMES = {
    "main.py",
    "__main__.py",
    "app.py",
    "server.py",
    "manage.py",
    "wsgi.py",
    "asgi.py",
    "cli.py",
    "index.js",
    "index.ts",
    "main.js",
    "main.ts",
    "server.js",
    "server.ts",
    "app.js",
    "app.ts",
    "main.go",
    "main.rs",
    "lib.rs",
    "Main.java",
    "Program.cs",
    "main.c",
    "main.cpp",
    "index.php",
    "main.swift",
    "main.kt",
}
KEY_FILE_RE = re.compile(
    r"^(readme|license|licence|copying|contributing|changelog|history|code_of_conduct|security|"
    r"governance|codeowners|agents|claude)(\.[\w.]+)?$|^(makefile|justfile|dockerfile|"
    r"pyproject\.toml|setup\.py|setup\.cfg|package\.json|go\.mod|cargo\.toml|pom\.xml|"
    r"build\.gradle(\.kts)?|gemfile|composer\.json|tsconfig\.json|\.env\.example|"
    r"mkdocs\.yml|turbo\.json|nx\.json|pnpm-workspace\.yaml)$",
    re.IGNORECASE,
)
TEST_DIR_NAMES = {"tests", "test", "__tests__", "spec", "specs", "e2e", "testing"}
TEST_FILE_RE = re.compile(
    r"(^test_.*\.py$|_test\.(py|go)$|\.(test|spec)\.[jt]sx?$|Test\.java$|Tests?\.cs$|_spec\.rb$)"
)
CI_FILES = {
    ".gitlab-ci.yml",
    "Jenkinsfile",
    ".travis.yml",
    "azure-pipelines.yml",
    "bitbucket-pipelines.yml",
    ".drone.yml",
    "appveyor.yml",
}


def _role(name: str) -> str | None:
    return DIR_ROLES.get(name.lower())


def render_dir_tree(
    entries: list[TreeEntry], max_depth: int, max_lines: int = 150
) -> tuple[str, bool]:
    counts: Counter[str] = Counter()
    for e in entries:
        if e.type == "file":
            parent = posixpath.dirname(e.path)
            while True:
                counts[parent] += 1
                if not parent:
                    break
                parent = posixpath.dirname(parent)
    dirs = sorted(e.path for e in entries if e.type == "dir" and e.path.count("/") < max_depth)
    lines = [f"./ ({counts['']} files)"]
    truncated = False
    for d in dirs:
        if len(lines) >= max_lines:
            truncated = True
            lines.append(f"… ({len(dirs) - len(lines) + 1} more directories)")
            break
        depth = d.count("/")
        name = posixpath.basename(d)
        role = _role(name)
        lines.append(
            f"{'  ' * (depth + 1)}{name}/ ({counts[d]} files)" + (f"  [{role}]" if role else "")
        )
    return "\n".join(lines), truncated


async def summarize_structure(backend: RepoBackend, max_depth: int = 3) -> StructureSummary:
    entries, tree_truncated = await backend.list_tree()
    files = [e for e in entries if e.type == "file"]
    dirs = [e for e in entries if e.type == "dir"]

    languages: Counter[str] = Counter()
    for f in files:
        lang = detect_language(f.path)
        if lang:
            languages[lang] += 1

    top_counts: Counter[str] = Counter()
    for f in files:
        if "/" in f.path:
            top_counts[f.path.split("/", 1)[0]] += 1
    top_level = [
        DirSummary(path=d, files=n, role=_role(d))
        for d, n in sorted(top_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ][:40]

    entry_points = []
    for f in files:
        name = posixpath.basename(f.path)
        depth = f.path.count("/")
        if (name in ENTRY_POINT_NAMES and depth <= 3 and not _is_test(f.path)) or (
            f.path.startswith("cmd/") and name == "main.go"
        ):
            entry_points.append(f.path)
    entry_points = sorted(set(entry_points), key=lambda p: (p.count("/"), p))[:20]

    key_files = sorted(f.path for f in files if "/" not in f.path and KEY_FILE_RE.match(f.path))
    key_files += sorted(
        f.path for f in files if f.path.lower() in (".github/codeowners", "docs/codeowners")
    )

    test_dirs: Counter[str] = Counter()
    for f in files:
        if _is_test(f.path):
            parts = f.path.split("/")
            anchor = next(
                (i for i, p in enumerate(parts[:-1]) if p.lower() in TEST_DIR_NAMES), None
            )
            key = (
                "/".join(parts[: anchor + 1])
                if anchor is not None
                else (posixpath.dirname(f.path) or ".")
            )
            test_dirs[key] += 1
    test_locations = [d for d, _ in test_dirs.most_common(10)]

    ci = sorted(
        f.path
        for f in files
        if (f.path.startswith(".github/workflows/") and f.path.endswith((".yml", ".yaml")))
        or f.path in CI_FILES
        or f.path.startswith(".circleci/")
    )[:20]
    containers = sorted(
        f.path
        for f in files
        if posixpath.basename(f.path)
        .lower()
        .startswith(("dockerfile", "docker-compose", "compose."))
        or posixpath.basename(f.path)
        in (
            "Chart.yaml",
            "skaffold.yaml",
            "Procfile",
            "fly.toml",
            "vercel.json",
            "netlify.toml",
            "app.yaml",
        )
        or f.path.endswith(".tf")
    )[:20]
    docs = sorted(
        {
            f.path.split("/", 1)[0] + "/"
            for f in files
            if f.path.split("/", 1)[0].lower() in ("docs", "doc", "documentation")
        }
        | {
            f.path
            for f in files
            if posixpath.basename(f.path) in ("mkdocs.yml", "conf.py") and f.path.count("/") <= 1
        }
        | {f.path for f in files if "/" not in f.path and f.path.lower().startswith("readme")}
    )[:20]

    tree, tree_cut = render_dir_tree(entries, max_depth)
    return StructureSummary(
        source=backend.source,
        total_files=len(files),
        total_dirs=len(dirs),
        languages=dict(languages.most_common(15)),
        top_level=top_level,
        tree=tree,
        entry_points=entry_points,
        key_files=key_files,
        has_tests=bool(test_locations),
        test_locations=test_locations,
        ci=ci,
        containerization=containers,
        docs=docs,
        truncated=tree_truncated or tree_cut,
    )


def _is_test(path: str) -> bool:
    parts = path.split("/")
    return any(p.lower() in TEST_DIR_NAMES for p in parts[:-1]) or bool(
        TEST_FILE_RE.search(parts[-1])
    )
