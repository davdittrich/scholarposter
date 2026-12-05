"""The state layer must not depend on the enrichment layer."""
import subprocess
import sys
from pathlib import Path

ROOT = str(Path(__file__).resolve().parents[1])


def test_state_does_not_import_enrichment():
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); import scholarposter.state;"
        "bad = [m for m in sys.modules if m.startswith('scholarposter.enrichment')];"
        "sys.exit(1 if bad else 0)"
    )
    r = subprocess.run([sys.executable, "-I", "-c", code, ROOT], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
