"""The gitleaks allowlist exempts whole files; this test keeps that exemption narrow.

Every secret-shaped string found in an allowlisted file must be one of the known, deliberately fake
fixtures below. A real credential pasted into one of these files fails this test instead of being
silently exempted from the secret scan.
"""

import hashlib
import re
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SECRET_SHAPES = re.compile(
    r"sk-[A-Za-z0-9_-]{16,}|AKIA[0-9A-Z]{16}"
    r"|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}"
)
KNOWN_FAKE_SHA256 = {  # hashes, so this file itself holds no secret-shaped string
    "03aafb028d538b06c4341bf8cf2a692a3c6d1f36e34e0e0b376f407c6117a246",
    "457643f44d19aed85fd756aa50cc0cd6b57376d4e8f5a72f9f85972a522002a3",
    "6460157539f35c57978691f7a6ee370e45dbebc3e7b84d21d1e52273d6f6e982",
    "997f3f57f6904c9de48378a4e89d306d316c806c16b8fad6902e624fcc2415e9",
    "d2d6167b315e2b2c165caf654662da1bd8b26e42100bfba35b45afeb20b794ba",
}


def _allowlisted_files() -> list[Path]:
    cfg = tomllib.loads((REPO / ".gitleaks.toml").read_text())
    files = []
    for pattern in cfg["allowlist"]["paths"]:
        literal = pattern.removeprefix("^").removesuffix("$").replace("\\.", ".")
        files.append(REPO / literal)
    return files


def test_allowlist_only_names_existing_test_files():
    files = _allowlisted_files()
    assert files, "allowlist unexpectedly empty"
    for f in files:
        assert f.is_file(), f"allowlist entry does not exist: {f}"
        assert "backend/tests/" in f.as_posix(), f"allowlist must only cover test files: {f}"


def test_allowlisted_files_contain_only_known_fake_secrets():
    for f in _allowlisted_files():
        found = set(SECRET_SHAPES.findall(f.read_text()))
        unknown = {v for v in found if hashlib.sha256(v.encode()).hexdigest() not in KNOWN_FAKE_SHA256}
        assert not unknown, f"{f.name}: unlisted secret-shaped strings (real credential?): {len(unknown)}"
