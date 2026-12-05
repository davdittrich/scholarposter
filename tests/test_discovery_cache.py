"""DiscoveryCache: read-modify-write under the lock; bad expires_at counts as expired."""
from __future__ import annotations

import fcntl
import json
import os
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from scholarposter.discovery.cache import DiscoveryCache


def test_read_waits_for_lock(tmp_path):
    """While another process holds the lock, set() must not read the file."""
    path = tmp_path / "cache.json"
    cache = DiscoveryCache(path)
    cache.set("a", {"v": 1}, ttl_hours=24)
    events: list[str] = []
    real_read = DiscoveryCache._read

    def spy(self):
        events.append("read")
        return real_read(self)

    holder = os.open(str(path.with_suffix(".json.lock")), os.O_CREAT | os.O_WRONLY)
    fcntl.flock(holder, fcntl.LOCK_EX)
    try:
        with patch.object(DiscoveryCache, "_read", spy):
            cache.set("b", {"v": 2}, ttl_hours=24)
    finally:
        fcntl.flock(holder, fcntl.LOCK_UN)
        os.close(holder)
    assert events == []
    assert "b" not in json.loads(path.read_text())


def test_malformed_expires_at_is_expired(tmp_path):
    path = tmp_path / "cache.json"
    future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    path.write_text(json.dumps({
        "bad": {"value": {"v": 1}, "expires_at": "garbage"},
        "null": {"value": {"v": 1}, "expires_at": None},
        "ok": {"value": {"v": 3}, "expires_at": future},
    }))
    cache = DiscoveryCache(path)
    assert cache.get("bad") is None
    assert cache.get("null") is None
    cache.set("other", {"v": 2}, ttl_hours=24)
    data = json.loads(path.read_text())
    assert set(data) == {"ok", "other"}


def test_non_dict_file_is_empty(tmp_path):
    path = tmp_path / "cache.json"
    path.write_text("[1, 2]")
    cache = DiscoveryCache(path)
    assert cache.get("x") is None
    cache.set("x", {"v": 1}, ttl_hours=24)
    assert cache.get("x") == {"v": 1}
