"""Secure .env file reader/writer built on python-dotenv."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import dotenv_values, set_key


def read_env(env_path: Path) -> dict[str, str]:
    """Read a .env file into a dict. Returns {} if file doesn't exist."""
    return {k: v for k, v in dotenv_values(env_path).items() if v is not None}


def write_env(env_path: Path, updates: dict[str, str]) -> None:
    """Update .env in place, one key at a time.

    set_key keeps comments and unrelated lines, escapes values, and replaces
    the file through a unique temp file. The final chmod sets 0600.
    """
    for key, value in updates.items():
        set_key(env_path, key, value)
    os.chmod(env_path, 0o600)
