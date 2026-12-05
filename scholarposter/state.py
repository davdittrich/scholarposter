"""State management, caching, and file locking for scholarposter."""
from __future__ import annotations

import fcntl
import json
import os
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta, date
from pathlib import Path
from typing import TYPE_CHECKING, Any, Generator, Optional

from loguru import logger

from scholarposter.doi_norm import normalize_doi
from scholarposter.models import BibliographyEntry, PlatformState

if TYPE_CHECKING:
    from scholarposter.config import ScholarposterConfig


def atomic_write(path: Path, data: bytes, mode: int = 0o600) -> None:
    """Replace path with data atomically: unique temp file in the target dir, fsync, os.replace."""
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def parse_utc(s: Any) -> Optional[datetime]:
    """Parse an ISO timestamp; naive means UTC; bad or null gives None (caller sets the policy)."""
    try:
        dt = datetime.fromisoformat(s)
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def prune_expired(cache: dict[str, Any], now: datetime) -> dict[str, Any]:
    """Keep the entries whose `expires_at` is readable and later than `now`; drop the rest."""
    return {k: v for k, v in cache.items()
            if isinstance(v, dict) and (exp := parse_utc(v.get("expires_at"))) is not None and exp > now}


def read_records(path: Path) -> list[dict | str]:
    """Read a JSON-lines file. A line that is not a JSON object stays as its raw string."""
    records: list[dict | str] = []
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                rec = None
            records.append(rec if isinstance(rec, dict) else line)
    return records


class StateManager:
    def __init__(
        self,
        state_dir: Path,
        state_file: str = "state.json",
        cache_file: str = "cache.json",
        lock_file: str = "scholarposter.lock",
        audit_file: Optional[Path] = None,
        bibliography_file: str = "bibliography.json",
        audit_rotation_max_bytes: int = 0,   # 0 = disabled
        audit_retention_days: int = 0,        # 0 = disabled
    ):
        self._dir = Path(state_dir)
        self._state_path = self._dir / state_file
        self._cache_path = self._dir / cache_file
        self._lock_path = self._dir / lock_file
        self._audit_path: Optional[Path] = audit_file
        self._bibliography_path = self._dir / bibliography_file
        self._lock_fd: Optional[int] = None
        self._audit_rotation_max_bytes = audit_rotation_max_bytes
        self._audit_retention_days = audit_retention_days

    @classmethod
    def from_config(cls, cfg: ScholarposterConfig, config_dir: Path) -> "StateManager":
        """The one constructor every command uses: same paths and options for the same config."""
        a = cfg.audit
        return cls(
            state_dir=config_dir,
            state_file=cfg.state.state_file,
            cache_file=cfg.state.cache_file,
            lock_file=cfg.state.lock_file,
            audit_file=a.resolved_file if a.enabled else None,
            bibliography_file=cfg.state.bibliography_file,
            audit_rotation_max_bytes=a.rotation_max_mb * 1024 * 1024 if a.enabled else 0,
            audit_retention_days=a.retention_days if a.enabled else 0,
        )

    # -------------------------------------------------------------------------
    # State
    # -------------------------------------------------------------------------

    def load_state(self) -> dict[str, Any]:
        if not self._state_path.exists():
            return {}
        with open(self._state_path) as f:
            return json.load(f)

    def _save_state(self, data: dict[str, Any]) -> None:
        self._atomic_write(self._state_path, data)

    def update_platform_state(self, platform: str, ps: PlatformState, toot_id: Optional[int] = None) -> None:
        """Merge `ps` into the platform entry. `toot_id` names the toot behind `last_error` when `ps` does not move `last_toot_id`."""
        if self._lock_fd is None:
            logger.warning("update_platform_state called without holding lock")
        state = self.load_state()
        entry = state.get(platform, {}).copy()
        for key, value in ps.model_dump(exclude_unset=True).items():
            if value is None:
                entry.pop(key, None)
            elif isinstance(value, (datetime, date)):
                entry[key] = value.isoformat()
            else:
                entry[key] = value
        # Clear stale error on non-failure status
        if ps.last_status is not None and ps.last_status != "failed" and ps.last_error is None:
            entry.pop("last_error", None)
        # Accumulate failure history (intentionally outside model_dump — append semantics)
        if ps.last_error:
            history = list(entry.get("recent_errors", []))
            error_toot_id = toot_id if toot_id is not None else ps.last_toot_id
            history.append({
                "toot_id": str(error_toot_id) if error_toot_id else "",
                "error": ps.last_error,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            })
            entry["recent_errors"] = history[-20:]
        elif ps.last_status == "posted":
            entry.pop("recent_errors", None)
        state[platform] = entry
        self._save_state(state)

    def get_since_id(self, platform: str) -> Optional[int]:
        state = self.load_state()
        return state.get(platform, {}).get("last_toot_id")

    # -------------------------------------------------------------------------
    # Cache
    # -------------------------------------------------------------------------

    def _load_cache(self) -> dict[str, Any]:
        if not self._cache_path.exists():
            return {}
        with open(self._cache_path) as f:
            return json.load(f)

    def _save_cache(self, data: dict[str, Any]) -> None:
        self._atomic_write(self._cache_path, data)

    def cache_get(self, key: str) -> Optional[dict[str, Any]]:
        cache = self._prune_cache()
        entry = cache.get(key)
        if entry is None:
            return None
        return entry["value"]

    def cache_set(self, key: str, value: dict[str, Any], ttl_days: int) -> None:
        cache = self._load_cache()
        expires_at = datetime.now(timezone.utc) + timedelta(days=ttl_days)
        cache[key] = {"value": value, "expires_at": expires_at.isoformat()}
        self._save_cache(cache)

    def _prune_cache(self) -> dict[str, Any]:
        cache = self._load_cache()
        pruned = prune_expired(cache, datetime.now(timezone.utc))
        if len(pruned) < len(cache):
            self._save_cache(pruned)
        return pruned

    # -------------------------------------------------------------------------
    # Bibliography
    # -------------------------------------------------------------------------

    def load_bibliography(self) -> list[dict]:
        """Load bibliography entries. [] if the file is missing.

        A corrupt or non-list file is moved to `<name>.bak` (unless one exists, then it
        stays) and raises ValueError, so the data is never overwritten.
        """
        path = self._bibliography_path
        if not path.exists():
            return []
        try:
            data = json.loads(path.read_text())
            if not isinstance(data, list):
                raise ValueError(f"expected a JSON list, got {type(data).__name__}")
            return data
        except ValueError as e:  # JSONDecodeError and UnicodeDecodeError subclass it
            bak = path.with_name(path.name + ".bak")
            if bak.exists():
                outcome = f"left in place at {path}; {bak} already exists"
            else:
                os.replace(path, bak)
                outcome = f"moved to {bak}"
            raise ValueError(f"{path} is corrupt ({e}); original {outcome}") from e

    def _save_bibliography(self, data: list) -> None:
        self._atomic_write(self._bibliography_path, data)

    def append_bibliography(self, entry: "BibliographyEntry") -> None:
        """Append entry, dedup by DOI. Must be called while lock is held."""
        if self._lock_fd is None:
            logger.warning("append_bibliography called without holding lock")
        bib = self.load_bibliography()
        entry_dict = entry.model_dump(mode="json")
        key = normalize_doi(entry.doi)
        for existing in bib:
            if normalize_doi(existing.get("doi") or "") == key:
                old_platforms = existing.get("platforms", [])
                existing["platforms"] = list(dict.fromkeys(old_platforms + entry.platforms))
                break
        else:
            bib.append(entry_dict)
        self._save_bibliography(bib)

    # -------------------------------------------------------------------------
    # Audit log (FR-90)
    # -------------------------------------------------------------------------

    def append_audit(self, record: dict[str, Any]) -> None:
        """Append one JSON-lines record to audit.jsonl.

        Non-blocking: write failures are logged at WARNING and never propagate.
        Must be called while the process lock is held (warns if not).
        No-op when audit_file is None (audit disabled).
        """
        if self._audit_path is None:
            return
        if self._lock_fd is None:
            logger.warning("append_audit called without holding lock")
        try:
            line = json.dumps(record, default=str) + "\n"
            fd = os.open(
                str(self._audit_path),
                os.O_CREAT | os.O_APPEND | os.O_WRONLY,
                0o600,
            )
            try:
                os.write(fd, line.encode("utf-8"))
            finally:
                os.close(fd)
            if (
                self._audit_rotation_max_bytes > 0
                and self._audit_path.exists()
                and self._audit_path.stat().st_size >= self._audit_rotation_max_bytes
            ):
                stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
                stem = self._audit_path.stem
                suffix = self._audit_path.suffix
                archive = self._audit_path.with_name(f"{stem}.{stamp}{suffix}")
                counter = 0
                while archive.exists():
                    counter += 1
                    archive = self._audit_path.with_name(f"{stem}.{stamp}-{counter}{suffix}")
                os.rename(str(self._audit_path), str(archive))
                # Create a fresh empty audit file so callers can stat it
                fd2 = os.open(str(self._audit_path), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
                os.close(fd2)
                logger.info("Audit log rotated to {}.", archive.name)
        except Exception as e:
            logger.warning(f"Audit write failed (non-blocking): {e}")

    def prune_audit(self) -> int:
        """Delete audit records older than audit_retention_days. Returns count pruned.

        No-op when audit_retention_days is 0 or audit_file is None.
        Must be called while the process lock is held.
        """
        if self._audit_retention_days == 0 or self._audit_path is None:
            return 0
        if not self._audit_path.exists():
            return 0
        cutoff = datetime.now(timezone.utc) - timedelta(days=self._audit_retention_days)
        records = read_records(self._audit_path)
        # A bad line or a record without a readable timestamp stays: a pruner never deletes what it cannot date.
        kept = [
            r for r in records
            if isinstance(r, str) or (ts := parse_utc(r.get("timestamp"))) is None or ts >= cutoff
        ]
        pruned = len(records) - len(kept)
        if pruned > 0:
            atomic_write(
                self._audit_path,
                "".join((r if isinstance(r, str) else json.dumps(r, default=str)) + "\n" for r in kept).encode("utf-8"),
            )
            logger.info("Pruned {} audit record(s) older than {} days.", pruned, self._audit_retention_days)
        return pruned

    # -------------------------------------------------------------------------
    # Locking
    # -------------------------------------------------------------------------

    def acquire_lock(self) -> bool:
        try:
            fd = os.open(str(self._lock_path), os.O_CREAT | os.O_WRONLY)
        except OSError:
            return False
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)  # busy lock: do not leak the fd
            return False
        self._lock_fd = fd
        return True

    def release_lock(self) -> None:
        if self._lock_fd is not None:
            try:
                fcntl.flock(self._lock_fd, fcntl.LOCK_UN)
                os.close(self._lock_fd)
            except OSError:
                pass
            self._lock_fd = None

    @contextmanager
    def lock(self) -> Generator[None, None, None]:
        if not self.acquire_lock():
            raise RuntimeError("Could not acquire lock")
        try:
            yield
        finally:
            self.release_lock()

    # -------------------------------------------------------------------------
    # Helpers
    # -------------------------------------------------------------------------

    def _atomic_write(self, path: Path, data: dict[str, Any] | list[Any]) -> None:
        atomic_write(path, json.dumps(data, indent=2, default=str).encode("utf-8"))
