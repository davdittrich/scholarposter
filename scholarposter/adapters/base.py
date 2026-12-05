"""Base adapter ABC for scholarposter platform adapters."""
from __future__ import annotations

from abc import ABC, abstractmethod

import httpx

from scholarposter.models import PostResult, UnifiedPost


def is_transient(exc: BaseException) -> bool:
    """True when `exc` (or its cause) is a failed connect: nothing reached the server, so a retry cannot double-post.

    A client library may wrap the httpx error (atproto raises NetworkError from ConnectError), so test the cause too.
    """
    return any(isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout)) for e in (exc, exc.__cause__))


class BaseAdapter(ABC):
    @property
    @abstractmethod
    def platform_name(self) -> str:
        """Return the platform identifier string."""

    @abstractmethod
    def post(self, unified_post: UnifiedPost, dry_run: bool = False) -> PostResult:
        """Post to the platform. Returns PostResult."""
