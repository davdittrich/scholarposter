"""install.sh runs in a throwaway HOME with stubbed venv tools."""

import os
import stat
import subprocess
import tomllib
from pathlib import Path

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
