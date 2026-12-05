"""Data models for scholarposter."""
from __future__ import annotations

import re
import unicodedata
import grapheme
from datetime import datetime, date
from enum import Enum
from typing import Literal, Optional
from pydantic import BaseModel, model_validator

_URL_STRIP_RE = re.compile(r'https?://[^\s]+')
_TAG_STRIP_RE = re.compile(r'#\S+')


class MediaType(str, Enum):
    IMAGE = "image"
    VIDEO = "video"
    AUDIO = "audio"
    DOCUMENT = "document"
    UNKNOWN = "unknown"

    @classmethod
    def from_mime(cls, mime_type: Optional[str]) -> "MediaType":
        if not mime_type:
            return cls.UNKNOWN
        prefix = mime_type.split("/")[0]
        if prefix == "image":
            return cls.IMAGE
        if prefix == "video":
            return cls.VIDEO
        if prefix == "audio":
            return cls.AUDIO
        if mime_type == "application/pdf":
            return cls.DOCUMENT
        return cls.UNKNOWN


class LinkType(str, Enum):
    """Classification of linked content: file (PDF/doc) or webpage (HTML)."""
    FILE = "file"
    WEBPAGE = "webpage"


class MediaAttachment(BaseModel):
    url: str
    mime_type: str
    media_type: MediaType = MediaType.UNKNOWN
    alt_text: Optional[str] = None
    width: Optional[int] = None
    height: Optional[int] = None
    size_bytes: Optional[int] = None
    duration_seconds: Optional[float] = None

    @model_validator(mode="after")
    def derive_media_type(self) -> "MediaAttachment":
        self.media_type = MediaType.from_mime(self.mime_type)
        return self


_CARD_STRIP_RE = re.compile(
    "["
    "\x00-\x08\x0b\x0c\x0e-\x1f"  # C0 control chars (keep \t \n \r)
    "\x7f-\x9f"                      # C1 control chars
    "\u200b\ufeff"                   # zero-width space, BOM
    "\u202a-\u202e"                  # bidi overrides LRE RLE LRO RLO PDF
    "]"
)


def sanitize_card_text(text: str, max_chars: int) -> str:
    """NFC-normalize, strip control/bidi chars, hard-truncate by graphemes."""
    text = unicodedata.normalize("NFC", text)
    text = _CARD_STRIP_RE.sub("", text)
    if grapheme.length(text) > max_chars:
        text = grapheme.slice(text, 0, max_chars)
    return text.strip()


_CARD_DESC_MAX_CHARS = 150   # ~visible chars in Bluesky/LinkedIn link card description
_CARD_TITLE_MAX_CHARS = 70   # ~visible chars in Bluesky/LinkedIn link card title


class LinkEnrichment(BaseModel):
    original_url: str
    resolved_url: Optional[str] = None
    title: Optional[str] = None
    description: Optional[str] = None
    doi: Optional[str] = None
    summary: Optional[str] = None
    body_text: Optional[str] = None
    thumbnail_url: Optional[str] = None
    thumbnail_bytes: Optional[bytes] = None
    link_type: LinkType = LinkType.WEBPAGE
    crossref_title: Optional[str] = None
    crossref_abstract: Optional[str] = None
    # US-013 / US-015a audit metadata (populated by EnrichmentPipeline)
    enrichment_path: list[str] = []
    llm_backend_used: Optional[str] = None
    llm_tokens: Optional[int] = None
    llm_cost_usd: Optional[float] = None
    llm_cost_currency: Optional[str] = None
    llm_cost_is_estimated: bool = False
    llm_usage_is_estimated: bool = False

    @property
    def enrichment_rank(self) -> int:
        """Rank by enrichment level. Higher = more enriched."""
        if self.doi:
            return 4
        if self.link_type == LinkType.FILE:
            return 3
        if self.description or self.title:
            return 2
        return 1

    @property
    def card_description(self) -> str:
        """Three-tiered card description: DOI > file/webpage > empty."""
        if self.doi:
            return sanitize_card_text(
                self.crossref_abstract or self.summary or self.description or "",
                _CARD_DESC_MAX_CHARS,
            )
        if self.link_type == LinkType.FILE:
            return sanitize_card_text(self.summary or self.description or "", _CARD_DESC_MAX_CHARS)
        return sanitize_card_text(self.description or self.summary or "", _CARD_DESC_MAX_CHARS)

    @property
    def card_title(self) -> str:
        """Crossref title > OG/extracted title > empty."""
        return sanitize_card_text(self.crossref_title or self.title or "", _CARD_TITLE_MAX_CHARS)


class UnifiedPost(BaseModel):
    source_id: str
    text: str
    source_url: str
    created_at: datetime
    is_reblog: bool = False
    original_author: Optional[str] = None
    original_url: Optional[str] = None
    media: list[MediaAttachment] = []
    hashtags: list[str] = []
    urls: list[str] = []
    links: list[LinkEnrichment] = []
    is_sensitive: bool = False
    has_poll: bool = False
    is_reply: bool = False
    is_self_thread_reply: bool = False
    visibility: Literal["public", "unlisted", "private", "direct"] = "public"
    has_content_warning: bool = False
    has_mention: bool = False

    @property
    def is_media_only(self) -> bool:
        """True if post has media but no meaningful text content (only URLs/hashtags)."""
        if not self.media:
            return False
        stripped = _URL_STRIP_RE.sub('', self.text)
        stripped = _TAG_STRIP_RE.sub('', stripped)
        return stripped.strip() == ""


class PostStatus(str, Enum):
    POSTED = "posted"
    FAILED = "failed"
    SKIPPED = "skipped"


class PostResult(BaseModel):
    platform: str
    status: PostStatus
    post_url: Optional[str] = None
    error: Optional[str] = None
    retryable: bool = False
    auth_expired: bool = False
    chunk_count: int = 1

    @property
    def is_success(self) -> bool:
        return self.status == PostStatus.POSTED


class PlatformState(BaseModel):
    last_toot_id: Optional[int] = None
    last_status: Optional[str] = None
    last_posted_at: Optional[datetime] = None
    last_error: Optional[str] = None
    auth_status: str = "normal"
    refresh_failure_count: int = 0
    refresh_warning_last_sent: Optional[date] = None


class BibliographyEntry(BaseModel):
    doi: str
    title: str
    authors: list[str] = []
    abstract: str = ""
    url: str
    shared_at: datetime
    publication_year: Optional[int] = None
    platforms: list[str] = []
    source_toot_id: str = ""  # traceability: links entry back to source toot
