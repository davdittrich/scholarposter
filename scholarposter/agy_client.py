"""Agy (Antigravity CLI) client for text summarization.

Runs `agy --print` as a subprocess, in an empty temporary working directory,
with `--sandbox --mode plan`. agy is the Google Antigravity CLI: the text goes
to a cloud service.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass

AGY_AVAILABLE: bool = shutil.which("agy") is not None
_NOT_FOUND = "CLI not found on PATH"
_LENGTH_NOTE = re.compile(r"\s*\*?\(\d+\s+characters?\)\*?\s*$")


@dataclass
class AgyUsage:
    tokens_used: int
    cost_usd: float | None
    cost_currency: str | None
    is_estimated: bool = True
    cost_is_estimated: bool = False


def summarize_via_agy(
    text: str,
    prompt: str,
    model: str = "",
    *,
    timeout: int,
) -> tuple[str | None, AgyUsage | None, str | None]:
    """Summarize text using agy CLI (--print mode).

    Returns (response_text, usage, reason). usage is an AgyUsage or None.
    On any failure it returns (None, None, reason) and logs nothing:
    summarize() logs the reason once through _fail and moves on.
    """
    if not AGY_AVAILABLE:
        return (None, None, _NOT_FOUND)

    full_prompt = f"{prompt}\n\n{text}"

    # --add-dir with a fresh tmpdir isolates this invocation from concurrent
    # interactive agy sessions. --add-dir does not restrict access, so cwd is
    # the same empty dir; --sandbox and --mode plan limit what tools may do.
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            cmd = ["agy", "--add-dir", tmpdir, "--sandbox", "--mode", "plan", "--print", full_prompt]
            if model:
                cmd.extend(["--model", model])
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout,
                cwd=tmpdir,
            )
    except subprocess.TimeoutExpired:
        return (None, None, f"timed out after {timeout}s")
    except FileNotFoundError:
        return (None, None, _NOT_FOUND)
    except Exception as e:
        # Class name only: str(e) can carry the command line, which holds the text.
        return (None, None, type(e).__name__)

    if result.returncode != 0:
        return (None, None, f"exited {result.returncode}: {result.stderr.strip()[:200]}")

    # The prompt asks for "~150 characters", so the model may add a note such as
    # "*(152 characters)*" after the sentence.
    response = _LENGTH_NOTE.sub("", result.stdout.strip())
    if not response:
        return (None, None, "empty content")

    estimated_tokens = (len(full_prompt) + len(response)) // 4
    usage = AgyUsage(
        tokens_used=estimated_tokens,
        cost_usd=None,
        cost_currency=None,
        is_estimated=True,
        cost_is_estimated=False,
    )
    return (response, usage, None)


__all__ = ["summarize_via_agy", "AGY_AVAILABLE", "AgyUsage"]
