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

from loguru import logger

AGY_AVAILABLE: bool = shutil.which("agy") is not None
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
) -> tuple[str | None, AgyUsage | None]:
    """Summarize text using agy CLI (--print mode).

    Returns (response_text, usage) where usage is an AgyUsage or None.
    Falls back to (None, None) if agy is not installed or any error occurs.
    The summarizer fallback chain handles the None text case.
    """
    if not AGY_AVAILABLE:
        logger.warning("agy CLI not found on PATH")
        return (None, None)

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
        logger.warning(f"agy timed out after {timeout}s")
        return (None, None)
    except FileNotFoundError:
        logger.warning("agy CLI not found on PATH")
        return (None, None)
    except Exception as e:
        logger.warning(f"agy error: {e}")
        return (None, None)

    if result.returncode != 0:
        logger.warning(f"agy exited {result.returncode}: {result.stderr.strip()[:200]}")
        return (None, None)

    # The prompt asks for "~150 characters", so the model may add a note such as
    # "*(152 characters)*" after the sentence.
    response = _LENGTH_NOTE.sub("", result.stdout.strip())
    if not response:
        return (None, None)

    estimated_tokens = (len(full_prompt) + len(response)) // 4
    usage = AgyUsage(
        tokens_used=estimated_tokens,
        cost_usd=None,
        cost_currency=None,
        is_estimated=True,
        cost_is_estimated=False,
    )
    return (response, usage)


__all__ = ["summarize_via_agy", "AGY_AVAILABLE", "AgyUsage"]
