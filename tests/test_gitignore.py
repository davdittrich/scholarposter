"""The .gitignore must hide generated state and lock files, and no source module."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _ignored(path: str) -> bool:
    # --no-index: judge the rules alone, even for a tracked path
    r = subprocess.run(
        ["git", "check-ignore", "-q", "--no-index", path], cwd=ROOT, capture_output=True, timeout=30
    )
    assert r.returncode in (0, 1), r.stderr
    return r.returncode == 0


@pytest.mark.skipif(
    shutil.which("git") is None or not (ROOT / ".git").exists(), reason="needs a git checkout"
)
class TestGitignore:
    def test_discovery_cache_and_lock_ignored(self) -> None:
        assert _ignored("discovery_cache.json")
        assert _ignored("x.json.lock")

    def test_config_module_not_ignored(self) -> None:
        assert not _ignored("scholarposter/config.py")

    def test_root_config_py_still_ignored(self) -> None:
        assert _ignored("config.py")
