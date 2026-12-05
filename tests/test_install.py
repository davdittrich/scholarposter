"""install.sh runs in a throwaway HOME with stubbed venv tools."""

import os
import shutil
import stat
import subprocess
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def run_install(tmp_path, *, noop_chmod=False):
    """Run install.sh; return (dest, home, pip_argv_file, result)."""
    home = tmp_path / "home"
    dest = tmp_path / "dest"
    stubs = tmp_path / "stubs"
    for d in (home, stubs, dest / ".venv" / "bin"):
        d.mkdir(parents=True)
    (home / ".bashrc").write_text("# user rc\n")
    argv_log = tmp_path / "pip.argv"
    # install.sh calls "$VENV/bin/pip" and "$VENV/bin/python": stubs live there.
    pip = dest / ".venv" / "bin" / "pip"
    pip.write_text(f'#!/bin/sh\necho "$@" >> "{argv_log}"\n')
    py = dest / ".venv" / "bin" / "python"
    py.write_text("#!/bin/sh\nexit 0\n")
    for f in (pip, py):
        f.chmod(f.stat().st_mode | stat.S_IXUSR)
    if noop_chmod:  # hides the late chmod so only the creation mode is observed
        chmod = stubs / "chmod"
        chmod.write_text("#!/bin/sh\nexit 0\n")
        chmod.chmod(0o755)
    env = {
        "PATH": f"{stubs}:{os.environ['PATH']}",
        "HOME": str(home),
        "SHELL": "/bin/bash",
        "TMPDIR": str(tmp_path),
    }
    result = subprocess.run(
        ["bash", str(ROOT / "install.sh"), str(dest)],
        env=env, capture_output=True, text=True, cwd=tmp_path, timeout=120,
    )
    assert result.returncode == 0, result.stderr
    return dest, home, argv_log, result


@pytest.mark.parametrize("where", ["equal", "dest_inside_source", "source_inside_dest"])
def test_refuses_dest_overlapping_source_without_rsync(tmp_path, where):
    """Without rsync the copy is rm -rf then cp: DEST on SOURCE deletes the source.

    Runs a copy of install.sh in a stub tree, never the real script.
    """
    src = tmp_path / "work" / "src"
    (src / "scholarposter").mkdir(parents=True)
    (src / "docs").mkdir()
    marker = src / "scholarposter" / "marker"
    marker.write_text("keep")
    for name in ("pyproject.toml", ".env.example"):
        (src / name).write_text("")
    shutil.copy(ROOT / "install.sh", src / "install.sh")
    dest = {"equal": src, "dest_inside_source": src / "out", "source_inside_dest": src.parent}[where]
    # A stub venv keeps an unguarded run from reaching the network.
    (dest / ".venv" / "bin").mkdir(parents=True, exist_ok=True)
    for tool in ("pip", "python"):
        (dest / ".venv" / "bin" / tool).write_text("#!/bin/sh\nexit 0\n")
        (dest / ".venv" / "bin" / tool).chmod(0o755)
    # PATH holds only the tools the script needs before and during the copy: no rsync.
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for tool in ("dirname", "realpath", "python3", "mkdir", "rm", "cp", "ln", "find", "basename"):
        (bindir / tool).symlink_to(shutil.which(tool))
    (tmp_path / "home").mkdir()
    env = {"PATH": str(bindir), "HOME": str(tmp_path / "home"), "SHELL": "/bin/bash", "TMPDIR": str(tmp_path)}
    result = subprocess.run(
        [shutil.which("bash"), str(src / "install.sh"), str(dest)],
        env=env, capture_output=True, text=True, cwd=tmp_path, timeout=120,
    )
    assert result.returncode == 1, result.stderr
    assert marker.read_text() == "keep"
    assert "must not overlap" in result.stderr


def test_secret_files_created_0600(tmp_path):
    dest, *_ = run_install(tmp_path, noop_chmod=True)
    for name in ("config.toml", ".env"):
        assert stat.S_IMODE((dest / name).stat().st_mode) == 0o600, name


def test_rc_unchanged_without_consent(tmp_path):
    _, home, _, result = run_install(tmp_path)
    assert (home / ".bashrc").read_bytes() == b"# user rc\n"
    assert 'export PATH="$HOME/.local/bin:$PATH"' in result.stdout


def test_pip_install_is_pinned(tmp_path):
    _, _, argv_log, _ = run_install(tmp_path)
    assert "--upgrade" not in argv_log.read_text()
    deps = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["dependencies"]
    assert all(">=" in d for d in deps)
