#!/usr/bin/env python3
"""Static import-boundary checker (stdlib only; works on packages that do not exist yet).

Rules (docs/SYSTEM_DESIGN.md §4/§12.1, docs/adr/0004, CLAUDE.md hard rules):
  R1 data_plane must not import control_plane or intelligence_plane
  R2 control_plane must not import intelligence_plane
  R3 nothing except api/ (and the top-level CLI entry module dataops_ai.cli, for operator commands) may import intelligence_plane
  R4 control_plane/simulation must not import data_plane.collectors
  R5 api/routers/public_demo.py must not import data_plane.collectors, recovery execute
     path, or the investigation-trigger entrypoint
  R6 intelligence_plane must not import api.auth (no path to role/scope helpers) nor
     control_plane.recovery (no path to /recovery-actions/*)
  R9 the whole control_plane (detector, lifecycle) must not import data_plane.collectors
  R10 only intelligence_plane/providers/openai_client.py may import the openai SDK
  R11 the AI plane must not import incident lifecycle/service code (it can read, never change incident state)
  R8 the three planes must not import dataops_ai.jobs or dataops_ai.api (jobs/api sit above them)
  R7 pyproject must not declare explicitly rejected dependencies (Celery, Kafka, agent frameworks)
Exit code 1 on any violation. Complements (does not replace) `lint-imports`.
"""
from __future__ import annotations

import ast
import re
import sys
from dataclasses import dataclass
from pathlib import Path

PKG = "dataops_ai"
REJECTED_DEPS = ("celery", "kafka", "confluent-kafka", "aiokafka", "langgraph", "langchain", "crewai", "autogen")


@dataclass(frozen=True)
class Violation:
    rule: str
    file: str
    line: int
    detail: str

    def __str__(self) -> str:
        return f"[{self.rule}] {self.file}:{self.line}: {self.detail}"


def _module_name(root: Path, path: Path) -> str:
    rel = path.relative_to(root.parent).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _imports(path: Path, this_module: str):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    is_pkg = path.name == "__init__.py"
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                yield node.lineno, a.name
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = this_module.split(".")
                base = base if is_pkg else base[:-1]
                base = base[: len(base) - (node.level - 1)]
                prefix = ".".join(base + ([node.module] if node.module else []))
            else:
                prefix = node.module or ""
            yield node.lineno, prefix
            for a in node.names:  # `from pkg import submodule`
                yield node.lineno, f"{prefix}.{a.name}"


def _under(mod: str, target: str) -> bool:
    return mod == target or mod.startswith(target + ".")


def check_tree(pkg_root: Path) -> list[Violation]:
    """pkg_root is the directory of the `dataops_ai` package."""
    out: list[Violation] = []
    for path in sorted(pkg_root.rglob("*.py")):
        me = _module_name(pkg_root, path)
        rel = str(path)
        for line, imp in _imports(path, me):
            def bad(rule: str, why: str) -> None:
                out.append(Violation(rule, rel, line, f"{me} imports {imp} ({why})"))

            if _under(me, f"{PKG}.data_plane"):
                if _under(imp, f"{PKG}.control_plane") or _under(imp, f"{PKG}.intelligence_plane"):
                    bad("R1", "data_plane is the bottom layer")
            if _under(me, f"{PKG}.control_plane") and _under(imp, f"{PKG}.intelligence_plane"):
                bad("R2", "control_plane must not depend on intelligence_plane")
            if _under(imp, f"{PKG}.intelligence_plane") and not (
                _under(me, f"{PKG}.api") or _under(me, f"{PKG}.intelligence_plane") or me == f"{PKG}.cli"
            ):
                bad("R3", "only api/ may import intelligence_plane")
            if _under(me, f"{PKG}.control_plane.simulation") and _under(imp, f"{PKG}.data_plane.collectors"):
                bad("R4", "simulation isolation: no path to real collectors")
            if _under(me, f"{PKG}.control_plane") and _under(imp, f"{PKG}.data_plane.collectors"):
                bad("R9", "detection/lifecycle read stored facts only; collectors belong to jobs/")
            if imp.split(".")[0] == "openai" and me != f"{PKG}.intelligence_plane.providers.openai_client":
                bad("R10", "only the single OpenAI provider module may import the vendor SDK (ADR 0012)")
            if _under(me, f"{PKG}.intelligence_plane") and (
                _under(imp, f"{PKG}.control_plane.incidents") or _under(imp, f"{PKG}.data_plane.collectors")
            ):
                bad("R11", "the AI plane may read incidents but has no import path to change their state")
            if me == f"{PKG}.api.routers.public_demo":
                if (
                    _under(imp, f"{PKG}.data_plane.collectors")
                    or re.search(r"recovery", imp)
                    or _under(imp, f"{PKG}.intelligence_plane")
                    or imp.split(".")[0] in {"openai", "anthropic"}  # zero live LLM cost (ADR 0004/0008)
                    or re.search(r"investigation.*(trigger|entry)|trigger.*investigation", imp)
                ):
                    bad("R5", "public demo router must stay structurally separate (ADR 0004)")
            if any(_under(me, f"{PKG}.{pl}") for pl in ("data_plane", "control_plane", "intelligence_plane")) and (
                _under(imp, f"{PKG}.jobs") or _under(imp, f"{PKG}.api")
            ):
                bad("R8", "planes sit below jobs/ and api/; jobs and API call planes, never the reverse")
            if _under(me, f"{PKG}.intelligence_plane") and (
                _under(imp, f"{PKG}.api.auth") or _under(imp, f"{PKG}.control_plane.recovery")
            ):
                bad("R6", "AI plane must have no path to authz helpers or recovery execution")
    return out


def check_dependencies(pyproject: Path) -> list[Violation]:
    out: list[Violation] = []
    if not pyproject.exists():
        return out
    for n, text in enumerate(pyproject.read_text(encoding="utf-8").splitlines(), 1):
        m = re.match(r'\s*"([A-Za-z0-9_.\-]+)', text)
        if m and m.group(1).lower() in REJECTED_DEPS:
            out.append(Violation("R7", str(pyproject), n, f"rejected dependency {m.group(1)} (CLAUDE.md)"))
    return out


def main(argv: list[str]) -> int:
    repo = Path(argv[1]) if len(argv) > 1 else Path(__file__).resolve().parents[1]
    pkg = repo / "backend" / PKG
    if not pkg.is_dir():
        print(f"package not found: {pkg}", file=sys.stderr)
        return 2
    violations = check_tree(pkg) + check_dependencies(repo / "backend" / "pyproject.toml")
    for v in violations:
        print(v)
    print(f"import boundaries: {len(violations)} violation(s)")
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
