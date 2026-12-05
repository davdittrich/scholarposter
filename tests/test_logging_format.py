"""Loguru uses brace format: a %s/%d/%r placeholder with extra args is never filled."""

import ast
import re
from pathlib import Path

PKG = Path(__file__).resolve().parent.parent / "scholarposter"
LEVELS = {"trace", "debug", "info", "success", "warning", "error", "critical", "exception"}
PERCENT = re.compile(r"%[-+# 0]*\d*(?:\.\d+)?[sdrfi]")


def _first_text(node: ast.expr) -> str | None:
    """Literal text of a string arg; joins implicit concatenation and f-string parts."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(
            v.value for v in node.values if isinstance(v, ast.Constant) and isinstance(v.value, str)
        )
    return None


def _sites(names: set[str]) -> list[str]:
    out = []
    for path in sorted(PKG.rglob("*.py")):
        if path.name not in names:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in LEVELS
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "logger"
                and node.args
            ):
                continue
            text = _first_text(node.args[0])
            if text is not None and PERCENT.search(text) and len(node.args) > 1:
                out.append(f"{path.relative_to(PKG.parent)}:{node.lineno}")
    return out


def test_no_percent_s_in_graph():
    assert _sites({"graph.py"}) == []


def test_no_percent_s_in_bluesky():
    assert _sites({"bluesky.py"}) == []


def test_no_percent_s_in_state_cli():
    assert _sites({"state.py", "cli.py"}) == []


def test_no_percent_s_anywhere_else():
    assert _sites({p.name for p in PKG.rglob("*.py")} - {"graph.py", "bluesky.py", "state.py", "cli.py"}) == []
