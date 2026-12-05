"""StateManager and DiscoveryCache prune the TTL cache with one shared function."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from scholarposter import state
from scholarposter.discovery import cache as dcache
from scholarposter.discovery.cache import DiscoveryCache
from scholarposter.state import StateManager

NOW = datetime(2030, 1, 1, tzinfo=timezone.utc)


def _mixed() -> dict:
    d = timedelta(days=1)
    return {
        "valid": {"expires_at": (NOW + d).isoformat()},
        "expired": {"expires_at": (NOW - d).isoformat()},
        "naive_expired": {"expires_at": (NOW - d).replace(tzinfo=None).isoformat()},
        "naive_valid": {"expires_at": (NOW + d).replace(tzinfo=None).isoformat()},
        "edge_equal": {"expires_at": NOW.isoformat()},
        "unreadable": {"expires_at": "garbage"},
        "missing": {},
        "non_dict": "x",
    }


def test_prune_expired_rule():
    assert set(state.prune_expired(_mixed(), NOW)) == {"valid", "naive_valid"}


def test_both_paths_give_one_result(tmp_path, monkeypatch):
    far = datetime.now(timezone.utc) + timedelta(days=36500)
    past = datetime.now(timezone.utc) - timedelta(days=1)
    cache = {
        "valid": {"expires_at": far.isoformat()},
        "naive_valid": {"expires_at": far.replace(tzinfo=None).isoformat()},
        "expired": {"expires_at": past.isoformat()},
        "naive_expired": {"expires_at": past.replace(tzinfo=None).isoformat()},
        "unreadable": {"expires_at": "garbage"},
        "non_dict": "x",
    }
    mgr = StateManager(state_dir=tmp_path)
    mgr._save_cache(cache)
    dc = DiscoveryCache(tmp_path / "dc.json")
    (tmp_path / "dc.json").write_text(json.dumps(cache))
    assert mgr._prune_cache() == dc._prune(cache) == {k: cache[k] for k in ("valid", "naive_valid")}


@pytest.mark.parametrize("module", [state, dcache])
def test_both_paths_call_shared_helper(tmp_path, monkeypatch, module):
    calls = []
    monkeypatch.setattr(module, "prune_expired", lambda c, now: calls.append(now) or {})
    if module is state:
        mgr = StateManager(state_dir=tmp_path)
        mgr._save_cache({"k": {"expires_at": "2999-01-01T00:00:00+00:00"}})
        mgr._prune_cache()
    else:
        DiscoveryCache(tmp_path / "dc.json")._prune({"k": {}})
    assert len(calls) == 1
