"""Bluesky retry classification: a retry must never double-post a chunk."""
from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock

import httpx
import pytest
from atproto_client import exceptions as atp
from atproto_client.request import _handle_request_errors

from scholarposter.adapters.bluesky import BlueskyAdapter
from scholarposter.models import PostStatus, UnifiedPost

_TWO_CHUNKS = "A" * 290 + " " + "B" * 290


def _post(text: str) -> UnifiedPost:
    return UnifiedPost(
        source_id="1", text=text, source_url="https://example.com/1",
        created_at=datetime(2024, 1, 15, tzinfo=timezone.utc),
    )


def _wrapped(exc: Exception) -> Exception:
    """The exception the atproto client raises for an httpx error (cause kept)."""
    try:
        _handle_request_errors(exc)
    except Exception as wrapped:
        return wrapped
    raise AssertionError("atproto did not wrap " + type(exc).__name__)


def _client(*effects) -> MagicMock:
    client = MagicMock()
    client.me.did = "did:plc:test"
    client.com.atproto.repo.create_record.side_effect = list(effects)
    return client


def _created() -> MagicMock:
    r = MagicMock()
    r.uri = "at://did:plc:test/app.bsky.feed.post/abc"
    r.cid = "bafyreitest"
    return r


@pytest.mark.parametrize(
    "exc",
    [
        _wrapped(httpx.ConnectError("refused")),
        _wrapped(httpx.ConnectTimeout("slow")),
        atp.RateLimitExceededError(),
    ],
    ids=["connect_error", "connect_timeout", "http_429"],
)
def test_failure_before_first_chunk_is_retryable(exc):
    result = BlueskyAdapter(_client(exc)).post(_post("hello"))
    assert result.status == PostStatus.FAILED
    assert result.retryable is True


@pytest.mark.parametrize(
    "exc",
    [
        _wrapped(httpx.ReadTimeout("slow")),  # the server may have created the post
        atp.NetworkError(),                   # HTTP 502 and the like: no httpx cause
        Exception("boom"),
    ],
    ids=["read_timeout", "bare_network_error", "plain_exception"],
)
def test_non_transient_failure_not_retryable(exc):
    result = BlueskyAdapter(_client(exc)).post(_post("hello"))
    assert result.status == PostStatus.FAILED
    assert result.retryable is False


def test_failure_after_first_chunk_not_retryable():
    client = _client(_created(), _wrapped(httpx.ConnectError("refused")))
    result = BlueskyAdapter(client).post(_post(_TWO_CHUNKS))
    assert result.status == PostStatus.FAILED
    assert result.retryable is False
    client.com.atproto.repo.delete_record.assert_called_once()
