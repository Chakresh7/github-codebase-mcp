"""Dependency analysis across all manifests in a repository (GitHub or local)."""

from __future__ import annotations

import asyncio
import posixpath
from collections import Counter, defaultdict

from github_mcp.backends.base import RepoBackend
from github_mcp.models import DependencyReport, Manifest
from github_mcp.services.dep_parsers import manifest_kind, normalize_name

MAX_MANIFESTS = 25
SKIP_SEGMENTS = {
    "node_modules",
    "vendor",
    "third_party",
    "site-packages",
    ".venv",
    "venv",
    "dist",
    "build",
    "target",
    "fixtures",
    "testdata",
}


def _skip(path: str) -> bool:
    return any(seg in SKIP_SEGMENTS for seg in path.split("/")[:-1])


async def analyze_dependencies(backend: RepoBackend) -> DependencyReport:
    entries, truncated = await backend.list_tree()
    files = {e.path for e in entries if e.type == "file"}
    manifests_found: list[tuple[str, str, tuple[str, ...]]] = []
    parsers = {}
    for path in sorted(files, key=lambda p: (p.count("/"), p)):
        if _skip(path):
            continue
        kind = manifest_kind(posixpath.basename(path))
        if kind is None:
            continue
        ecosystem, parser, locks = kind
        manifests_found.append((path, ecosystem, locks))
        parsers[path] = parser
    notes: list[str] = []
    if truncated:
        notes.append("Repository tree was truncated; some manifests may be missing.")
    if len(manifests_found) > MAX_MANIFESTS:
        notes.append(
            f"Found {len(manifests_found)} manifests; analyzed the first {MAX_MANIFESTS} "
            "(shallowest paths first)."
        )
        manifests_found = manifests_found[:MAX_MANIFESTS]

    sem = asyncio.Semaphore(6)

    async def load(path: str) -> str | None:
        async with sem:
            return await backend.read_text(path, max_bytes=2_000_000)

    texts = await asyncio.gather(*(load(p) for p, _, _ in manifests_found))

    manifests: list[Manifest] = []
    for (path, ecosystem, locks), text in zip(manifests_found, texts, strict=True):
        directory = posixpath.dirname(path)
        lockfile = None
        risks: list[str] = []
        if locks == ("__requirements__",):
            lockfile = None
        else:
            for lock in locks:
                candidate = f"{directory}/{lock}" if directory else lock
                if candidate in files:
                    lockfile = candidate
                    break
        if text is None:
            manifests.append(
                Manifest(
                    path=path,
                    ecosystem=ecosystem,
                    lockfile=lockfile,
                    dependencies=[],
                    parse_error="unreadable or too large",
                )
            )
            continue
        try:
            deps = parsers[path](text)
        except Exception as exc:  # malformed manifest: report, don't fail the whole tool
            manifests.append(
                Manifest(
                    path=path,
                    ecosystem=ecosystem,
                    lockfile=lockfile,
                    dependencies=[],
                    parse_error=f"{type(exc).__name__}: {exc}"[:200],
                )
            )
            continue
        if locks != ("__requirements__",) and lockfile is None and deps:
            # Root workspace lockfiles cover nested JS/Rust packages.
            root_lock = next((lock for lock in locks if lock in files), None)
            if root_lock is None:
                risks.append("no_lockfile")
            else:
                lockfile = root_lock
        manifests.append(
            Manifest(
                path=path, ecosystem=ecosystem, lockfile=lockfile, dependencies=deps, risks=risks
            )
        )

    risk_counts: Counter[str] = Counter()
    specs: dict[tuple[str, str], set[str]] = defaultdict(set)
    for m in manifests:
        risk_counts.update(m.risks)
        for d in m.dependencies:
            risk_counts.update(d.risks)
            if d.spec and d.kind != "build":
                specs[(m.ecosystem, normalize_name(d.name))].add(d.spec)
    conflicts = [
        f"{eco}:{name} -> {sorted(values)}"
        for (eco, name), values in sorted(specs.items())
        if len(values) > 1
    ][:30]
    if not manifests:
        notes.append(
            "No supported manifests found (package.json, pyproject.toml, "
            "requirements*.txt, go.mod, Cargo.toml)."
        )
    notes.append(
        "Risk flags are offline heuristics; no registry lookups for newer versions or "
        "advisories are performed."
    )
    return DependencyReport(
        source=backend.source,
        manifests=manifests,
        ecosystems=sorted({m.ecosystem for m in manifests}),
        total_dependencies=sum(len(m.dependencies) for m in manifests),
        risk_counts=dict(risk_counts),
        conflicts=conflicts,
        notes=notes,
    )
