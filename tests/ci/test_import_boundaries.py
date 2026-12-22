"""Architecture-invariant CI tests (docs/TEST_STRATEGY.md "Architecture Invariant Acceptance Tests").

Static analysis only — no app import, no DB. Run: `python -m pytest tests/ci`.
Each rule is proven non-vacuous by planting a violation in a temp tree.
"""
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tools"))
import import_boundaries as ib  # noqa: E402


def _tree(tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "dataops_ai"
    for rel, body in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(body))
    for d in [root, *[p for p in root.rglob("*") if p.is_dir()]]:
        (d / "__init__.py").touch()
    return root


def test_real_tree_has_no_violations():
    assert ib.check_tree(REPO / "backend" / "dataops_ai") == []


def test_real_tree_dependencies_clean():
    assert ib.check_dependencies(REPO / "backend" / "pyproject.toml") == []


def test_cli_exit_code_zero_on_real_repo():
    r = subprocess.run([sys.executable, str(REPO / "tools" / "import_boundaries.py"), str(REPO)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.parametrize(
    "rule,path,body",
    [
        ("R1", "data_plane/x.py", "from dataops_ai.control_plane import y"),
        ("R1", "data_plane/x.py", "import dataops_ai.intelligence_plane.agent"),
        ("R2", "control_plane/x.py", "from dataops_ai.intelligence_plane import agent"),
        ("R3", "data_plane/x.py", "from dataops_ai import intelligence_plane"),
        ("R4", "control_plane/simulation/x.py", "from dataops_ai.data_plane.collectors import air_quality"),
        ("R4", "control_plane/simulation/x.py", "from dataops_ai.data_plane import collectors\nfrom dataops_ai.data_plane.collectors import c"),
        ("R5", "api/routers/public_demo.py", "from dataops_ai.data_plane.collectors import c"),
        ("R5", "api/routers/public_demo.py", "from dataops_ai.control_plane.recovery import execute"),
        ("R5", "api/routers/public_demo.py", "import openai"),
        ("R5", "api/routers/public_demo.py", "from dataops_ai.intelligence_plane import agent"),
        ("R6", "intelligence_plane/x.py", "from dataops_ai.api.auth.security import require_scope"),
        ("R6", "intelligence_plane/x.py", "from dataops_ai.control_plane.recovery import approve"),
        ("R3", "jobs/x.py", "from dataops_ai.intelligence_plane import cli"),
        ("R10", "intelligence_plane/agent/x.py", "import openai"),
        ("R10", "api/routers/x.py", "from openai import OpenAI"),
        ("R11", "intelligence_plane/investigation/x.py", "from dataops_ai.control_plane.incidents import service"),
        ("R11", "intelligence_plane/investigation/x.py", "from dataops_ai.control_plane.incidents.lifecycle import resolve"),
        ("R9", "control_plane/detection/x.py", "from dataops_ai.data_plane.collectors import fixture"),
        ("R9", "control_plane/incidents/x.py", "from dataops_ai.data_plane import collectors"),
        ("R8", "control_plane/x.py", "from dataops_ai.jobs import registry"),
        ("R8", "data_plane/x.py", "from dataops_ai.api.config import Settings"),
        ("R1", "data_plane/sub/x.py", "from ...control_plane import y"),  # relative import
    ],
)
def test_planted_violation_is_detected(tmp_path, rule, path, body):
    root = _tree(tmp_path, {path: body})
    assert rule in {v.rule for v in ib.check_tree(root)}


def test_allowed_directions_pass(tmp_path):
    root = _tree(
        tmp_path,
        {
            "api/routers/inv.py": "from dataops_ai.intelligence_plane import agent\nfrom dataops_ai.control_plane import incidents",
            "intelligence_plane/agent.py": "from dataops_ai.control_plane import detection\nfrom dataops_ai.data_plane import models",  # R11: incident lifecycle is off limits to the AI plane
            "control_plane/incidents.py": "from dataops_ai.data_plane import models",
            "control_plane/simulation/s.py": "from dataops_ai.data_plane.repository import r",
            "api/routers/public_demo.py": "from dataops_ai.control_plane.simulation import s",
            "cli.py": "from dataops_ai.intelligence_plane import cli",  # R3 exception: operator CLI entry module
        },
    )
    assert ib.check_tree(root) == []


def test_rejected_dependency_detected(tmp_path):
    f = tmp_path / "pyproject.toml"
    f.write_text('[project]\ndependencies = [\n  "fastapi",\n  "celery>=5",\n]\n')
    assert [v.rule for v in ib.check_dependencies(f)] == ["R7"]


def test_container_images_are_digest_pinned():
    """Reproducibility: no mutable image tags in Dockerfiles, Compose or CI service images."""
    import re

    files = [REPO / "backend/Dockerfile", REPO / "frontend/Dockerfile", REPO / "docker-compose.yml",
             REPO / ".github/workflows/ci.yml"]
    unpinned = []
    for f in files:
        for n, line in enumerate(f.read_text().splitlines(), 1):
            m = re.search(r"(?:^FROM\s+(\S+)|COPY --from=(\S+)|\bimage:\s*(\S+))", line)
            ref = m and next(g for g in m.groups() if g)
            if ref and "@sha256:" not in ref and not re.fullmatch(r"(deps|build|runner)", ref):
                unpinned.append(f"{f.name}:{n}: {ref}")
    assert unpinned == []
