"""Manifest parsers + offline, rule-based dependency risk heuristics.

Risk flags (no network / registry lookups in v1):

* ``unpinned``         - no version constraint, ``*`` or ``latest``
* ``unbounded_range``  - lower bound only (``>=1.0``) - future majors get pulled in
* ``vcs_or_url_source``- installed from git / an URL, bypassing the registry
* ``local_path``       - installed from a path on disk
* ``pre_1_0``          - 0.x versions: semver allows breaking changes in minors
* ``pseudo_version``   - Go pseudo-version pinned to an untagged commit
"""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Callable
from typing import Any, Literal

from github_mcp.models import Dependency

DepKind = Literal["runtime", "dev", "optional", "build"]

_PEP508_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(\[[^\]]*\])?\s*(.*)$")
_ZERO_MAJOR = re.compile(r"(?:^|[=^~<>!\s,v])0\.\d")


def normalize_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _python_spec_risks(spec: str) -> list[str]:
    risks: list[str] = []
    s = spec.strip()
    if not s:
        return ["unpinned"]
    if s.startswith("@") or "://" in s or s.startswith("git+"):
        return ["vcs_or_url_source"]
    if "==" not in s and "~=" not in s and "<" not in s and ">" in s:
        risks.append("unbounded_range")
    if _ZERO_MAJOR.search(s):
        risks.append("pre_1_0")
    return risks


def parse_pep508(requirement: str, kind: DepKind = "runtime") -> Dependency | None:
    req = requirement.split("#", 1)[0].strip()
    if not req:
        return None
    req = req.split(";", 1)[0].strip()  # drop environment markers
    match = _PEP508_RE.match(req)
    if not match:
        return None
    name, _extras, spec = match.groups()
    spec = spec.strip()
    return Dependency(name=name, spec=spec, kind=kind, risks=_python_spec_risks(spec))


def parse_requirements_txt(text: str) -> list[Dependency]:
    deps: list[Dependency] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith(
            (
                "-r",
                "-c",
                "--requirement",
                "--constraint",
                "--index-url",
                "--extra-index-url",
                "-i ",
                "--find-links",
                "-f ",
                "--hash",
            )
        ):
            continue
        if line.startswith(("-e ", "--editable")):
            target = line.split(None, 1)[1] if " " in line else ""
            local = not ("://" in target or target.startswith("git+"))
            deps.append(
                Dependency(
                    name=target.rsplit("/", 1)[-1] or target,
                    spec=target,
                    risks=["local_path" if local else "vcs_or_url_source"],
                )
            )
            continue
        if line.startswith(("git+", "http://", "https://", "./", "../", "/")):
            deps.append(
                Dependency(
                    name=line.rsplit("/", 1)[-1],
                    spec=line,
                    risks=["local_path" if line.startswith((".", "/")) else "vcs_or_url_source"],
                )
            )
            continue
        dep = parse_pep508(line.split(" --hash", 1)[0])
        if dep:
            deps.append(dep)
    return deps


def _poetry_dep(name: str, value: Any, kind: DepKind) -> Dependency:
    if isinstance(value, str):
        spec = value.strip()
        risks = ["unpinned"] if spec in ("", "*") else []
        if spec.startswith(">=") and "<" not in spec:
            risks.append("unbounded_range")
        if _ZERO_MAJOR.search(spec):
            risks.append("pre_1_0")
        return Dependency(name=name, spec=spec, kind=kind, risks=risks)
    if isinstance(value, dict):
        if "git" in value or "url" in value:
            return Dependency(
                name=name,
                spec=str(value.get("git") or value.get("url")),
                kind=kind,
                risks=["vcs_or_url_source"],
            )
        if "path" in value:
            return Dependency(
                name=name,
                spec=str(value["path"]),
                kind=kind,
                risks=["local_path"],
            )
        if value.get("optional"):
            kind = "optional"
        return _poetry_dep(name, str(value.get("version", "")), kind)
    if isinstance(value, list):  # multiple constraints
        specs = [v.get("version", "") if isinstance(v, dict) else str(v) for v in value]
        return Dependency(name=name, spec=" | ".join(specs), kind=kind)
    return Dependency(name=name, spec=str(value), kind=kind)


def parse_pyproject(text: str) -> list[Dependency]:
    data = tomllib.loads(text)
    deps: list[Dependency] = []
    project = data.get("project", {})
    for req in project.get("dependencies", []) or []:
        if (d := parse_pep508(req)) is not None:
            deps.append(d)
    for reqs in (project.get("optional-dependencies") or {}).values():
        for req in reqs:
            if (d := parse_pep508(req, "optional")) is not None:
                deps.append(d)
    for reqs in (data.get("dependency-groups") or {}).values():  # PEP 735
        for req in reqs:
            if isinstance(req, str) and (d := parse_pep508(req, "dev")) is not None:
                deps.append(d)
    for req in (data.get("build-system") or {}).get("requires", []) or []:
        if (d := parse_pep508(req, "build")) is not None:
            d.risks = [r for r in d.risks if r != "unpinned"]  # build reqs are rarely pinned
            deps.append(d)
    poetry = (data.get("tool") or {}).get("poetry") or {}
    for name, value in (poetry.get("dependencies") or {}).items():
        if name.lower() != "python":
            deps.append(_poetry_dep(name, value, "runtime"))
    for name, value in (poetry.get("dev-dependencies") or {}).items():
        deps.append(_poetry_dep(name, value, "dev"))
    for group in (poetry.get("group") or {}).values():
        for name, value in (group.get("dependencies") or {}).items():
            deps.append(_poetry_dep(name, value, "dev"))
    return deps


def _npm_risks(spec: str) -> list[str]:
    s = spec.strip()
    if s in ("", "*", "latest", "x", "next"):
        return ["unpinned"]
    if s.startswith(("file:", "link:")):
        return ["local_path"]
    if s.startswith("workspace:"):
        return []
    if s.startswith(("git", "http:", "https:", "github:", "gitlab:", "bitbucket:")) or re.match(
        r"^[\w.-]+/[\w.-]+(#.*)?$", s
    ):
        return ["vcs_or_url_source"]
    risks = []
    if s.startswith(">") and "<" not in s:
        risks.append("unbounded_range")
    if _ZERO_MAJOR.search(s):
        risks.append("pre_1_0")
    return risks


def parse_package_json(text: str) -> list[Dependency]:
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("package.json is not a JSON object")
    deps: list[Dependency] = []
    sections: dict[str, DepKind] = {
        "dependencies": "runtime",
        "devDependencies": "dev",
        "optionalDependencies": "optional",
        "peerDependencies": "optional",
    }
    for section, kind in sections.items():  # kind: DepKind
        for name, spec in (data.get(section) or {}).items():
            spec = str(spec)
            deps.append(Dependency(name=name, spec=spec, kind=kind, risks=_npm_risks(spec)))
    return deps


def parse_go_mod(text: str) -> list[Dependency]:
    deps: list[Dependency] = []
    replaced_local: set[str] = set()
    in_require = in_replace = False
    for raw in text.splitlines():
        line = raw.split("//", 1)[0].strip()
        comment = raw.split("//", 1)[1].strip() if "//" in raw else ""
        if not line:
            continue
        if line.startswith("require ("):
            in_require = True
            continue
        if line.startswith("replace ("):
            in_replace = True
            continue
        if line == ")":
            in_require = in_replace = False
            continue
        if line.startswith("replace ") or in_replace:
            body = line.removeprefix("replace ").strip()
            if "=>" in body:
                left, right = (p.strip() for p in body.split("=>", 1))
                if right.startswith((".", "/")):
                    replaced_local.add(left.split()[0])
            continue
        if line.startswith("require ") or in_require:
            parts = line.removeprefix("require ").split()
            if len(parts) < 2:
                continue
            module, version = parts[0], parts[1]
            risks: list[str] = []
            if re.match(r"^v0\.0\.0-\d{14}-[0-9a-f]{12}", version) or re.search(
                r"-\d{14}-[0-9a-f]{12}$", version
            ):
                risks.append("pseudo_version")
            if version.startswith("v0."):
                risks.append("pre_1_0")
            kind: DepKind = "optional" if comment == "indirect" else "runtime"
            deps.append(Dependency(name=module, spec=version, kind=kind, risks=risks))
    for dep in deps:
        if dep.name in replaced_local:
            dep.risks.append("local_path")
    return deps


def _cargo_dep(name: str, value: Any, kind: DepKind) -> Dependency:
    if isinstance(value, str):
        spec = value
    elif isinstance(value, dict):
        if "git" in value:
            return Dependency(
                name=name,
                spec=str(value["git"]),
                kind=kind,
                risks=["vcs_or_url_source"],
            )
        if "path" in value:
            return Dependency(
                name=name,
                spec=str(value["path"]),
                kind=kind,
                risks=["local_path"],
            )
        if value.get("workspace"):
            return Dependency(name=name, spec="workspace", kind=kind)
        spec = str(value.get("version", ""))
    else:
        spec = str(value)
    risks = []
    if spec.strip() in ("", "*"):
        risks.append("unpinned")
    elif spec.startswith(">") and "<" not in spec:
        risks.append("unbounded_range")
    if _ZERO_MAJOR.search(spec) or spec.startswith("0."):
        risks.append("pre_1_0")
    return Dependency(name=name, spec=spec, kind=kind, risks=risks)


def parse_cargo_toml(text: str) -> list[Dependency]:
    data = tomllib.loads(text)
    deps: list[Dependency] = []
    cargo_sections: tuple[tuple[str, DepKind], ...] = (
        ("dependencies", "runtime"),
        ("dev-dependencies", "dev"),
        ("build-dependencies", "build"),
    )
    for section, kind in cargo_sections:
        for name, value in (data.get(section) or {}).items():
            deps.append(_cargo_dep(name, value, kind))
    workspace = (data.get("workspace") or {}).get("dependencies") or {}
    for name, value in workspace.items():
        deps.append(_cargo_dep(name, value, "runtime"))
    return deps


# filename predicate -> (ecosystem, parser, lockfiles)
Parser = Callable[[str], list[Dependency]]


def manifest_kind(filename: str) -> tuple[str, Parser, tuple[str, ...]] | None:
    if filename == "package.json":
        return (
            "npm",
            parse_package_json,
            (
                "package-lock.json",
                "yarn.lock",
                "pnpm-lock.yaml",
                "bun.lockb",
                "bun.lock",
                "npm-shrinkwrap.json",
            ),
        )
    if filename == "pyproject.toml":
        return "python", parse_pyproject, ("poetry.lock", "uv.lock", "pdm.lock", "Pipfile.lock")
    if re.fullmatch(r"requirements([-_.][\w.-]*)?\.txt", filename):
        # A fully pinned requirements file *is* the lock; flag via per-dep risks instead.
        return "python", parse_requirements_txt, ("__requirements__",)
    if filename == "go.mod":
        return "go", parse_go_mod, ("go.sum",)
    if filename == "Cargo.toml":
        return "cargo", parse_cargo_toml, ("Cargo.lock",)
    return None
