"""Agy (Antigravity CLI) client for text summarization.

Runs `agy` as a subprocess, in an empty temporary working directory, with
`--sandbox --mode plan`. The prompt and the text go to stdin as one stream-json
line, so they never show in the process list. agy is the Google Antigravity
CLI: the text goes to a cloud service, so the child gets an allowlisted
environment (see _agy_env) and none of the other secrets in os.environ.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass

AGY_AVAILABLE: bool = shutil.which("agy") is not None
_NOT_FOUND = "CLI not found on PATH"
_LENGTH_NOTE = re.compile(r"\s*\*?\(\d+\s+characters?\)\*?\s*$")


class BackendDown(Exception):
    """A backend cannot be reached (connection error, missing CLI) or timed out.

    summarize() logs the reason once, skips the backend for the rest of the run
    and moves on. timeout is True when the failure was a timeout.
    """

    def __init__(self, reason: str, timeout: bool = False) -> None:
        super().__init__(reason)
        self.reason = reason
        self.timeout = timeout


_ENV_NAMES = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "LANG", "TERM", "TMPDIR",
    "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "all_proxy", "no_proxy",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE",
})
_ENV_PREFIXES = ("LC_", "XDG_", "AGY_", "ANTIGRAVITY_", "GOOGLE_", "GEMINI_")


def _agy_env() -> dict[str, str]:
    """Allowlisted copy of os.environ: agy is a cloud agent, so no other secret may reach it."""
    return {k: v for k, v in os.environ.items()
            if k in _ENV_NAMES or k.startswith(_ENV_PREFIXES)}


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
    """Summarize text using the agy CLI (stream-json over stdin and stdout).

    Returns (response_text, usage, reason). usage is an AgyUsage or None.
    A missing CLI and a timeout raise BackendDown. Every other failure returns
    (None, None, reason) and logs nothing: summarize() logs the reason once
    through _fail and moves on.
    """
    if not AGY_AVAILABLE:
        raise BackendDown(_NOT_FOUND)

    full_prompt = f"{prompt}\n\n{text}"
    # One line, no trailing newline; json.dumps escapes every newline in the text.
    line = json.dumps({"event": "user", "message": {"content": full_prompt}})

    # --add-dir with a fresh tmpdir isolates this invocation from concurrent
    # interactive agy sessions. --add-dir does not restrict access, so cwd is
    # the same empty dir; --sandbox and --mode plan limit what tools may do.
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            cmd = ["agy", "--add-dir", tmpdir, "--sandbox", "--mode", "plan"]
            if model:
                cmd.extend(["--model", model])
            cmd.extend(["--print", "", "--input-format", "stream-json",
                        "--output-format", "stream-json"])
            result = subprocess.run(
                cmd,
                input=line,
                capture_output=True,
                text=True,
                timeout=timeout,
                cwd=tmpdir,
                env=_agy_env(),
            )
    except subprocess.TimeoutExpired:
        raise BackendDown(f"timed out after {timeout}s", timeout=True) from None
    except FileNotFoundError:
        raise BackendDown(_NOT_FOUND) from None
    except Exception as e:
        # Class name only: str(e) can carry the command line.
        return (None, None, type(e).__name__)

    if result.returncode != 0:
        return (None, None, f"exited {result.returncode}: {result.stderr.strip()[:200]}")

    outcome = None
    for raw in result.stdout.splitlines():
        try:
            event = json.loads(raw)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("event") == "result":
            outcome = event.get("result")
    if not isinstance(outcome, dict):
        return (None, None, "no result event")
    if outcome.get("status") != "SUCCESS":
        return (None, None, f"status {outcome.get('status')}")

    # The prompt asks for "~150 characters", so the model may add a note such as
    # "*(152 characters)*" after the sentence.
    response = _LENGTH_NOTE.sub("", str(outcome.get("response") or "").strip())
    if not response:
        return (None, None, "empty content")

    usage_field = outcome.get("usage")
    reported = usage_field.get("total_tokens") if isinstance(usage_field, dict) else None
    is_estimated = not isinstance(reported, int)
    usage = AgyUsage(
        tokens_used=(len(full_prompt) + len(response)) // 4 if is_estimated else reported,
        cost_usd=None,
        cost_currency=None,
        is_estimated=is_estimated,
        cost_is_estimated=False,
    )
    return (response, usage, None)


__all__ = ["summarize_via_agy", "AGY_AVAILABLE", "AgyUsage", "BackendDown"]
