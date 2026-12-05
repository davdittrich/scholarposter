"""Tests for scholarposter.models"""
import pytest
from datetime import datetime, timezone
from scholarposter.models import (
    MediaType,
    MediaAttachment,
    LinkEnrichment,
    UnifiedPost,
    PostStatus,
    PostResult,
    PlatformState,
    LinkType,
    sanitize_card_text,
)


class TestMediaType:
    def test_enum_values(self):
        assert MediaType.IMAGE.value == "image"
        assert MediaType.VIDEO.value == "video"
        assert MediaType.AUDIO.value == "audio"
        assert MediaType.DOCUMENT.value == "document"
        assert MediaType.UNKNOWN.value == "unknown"

    def test_from_mime_image(self):
        assert MediaType.from_mime("image/jpeg") == MediaType.IMAGE
        assert MediaType.from_mime("image/png") == MediaType.IMAGE
        assert MediaType.from_mime("image/gif") == MediaType.IMAGE

    def test_from_mime_video(self):
        assert MediaType.from_mime("video/mp4") == MediaType.VIDEO
        assert MediaType.from_mime("video/webm") == MediaType.VIDEO

    def test_from_mime_audio(self):
        assert MediaType.from_mime("audio/mpeg") == MediaType.AUDIO
        assert MediaType.from_mime("audio/ogg") == MediaType.AUDIO

    def test_from_mime_document(self):
        assert MediaType.from_mime("application/pdf") == MediaType.DOCUMENT

    def test_from_mime_unknown(self):
        assert MediaType.from_mime("application/octet-stream") == MediaType.UNKNOWN
        assert MediaType.from_mime("text/plain") == MediaType.UNKNOWN
        assert MediaType.from_mime(None) == MediaType.UNKNOWN


class TestMediaAttachment:
    def test_minimal(self):
        att = MediaAttachment(url="https://example.com/img.jpg", mime_type="image/jpeg")
        assert att.url == "https://example.com/img.jpg"
        assert att.mime_type == "image/jpeg"
        assert att.media_type == MediaType.IMAGE
        assert att.alt_text is None
        assert att.width is None
        assert att.height is None

    def test_full(self):
        att = MediaAttachment(
            url="https://example.com/video.mp4",
            mime_type="video/mp4",
            alt_text="A research presentation",
            width=1920,
            height=1080,
        )
        assert att.media_type == MediaType.VIDEO
        assert att.alt_text == "A research presentation"

    def test_media_type_derived_from_mime(self):
        att = MediaAttachment(url="https://example.com/doc.pdf", mime_type="application/pdf")
        assert att.media_type == MediaType.DOCUMENT


class TestLinkEnrichment:
    def test_minimal(self):
        link = LinkEnrichment(original_url="https://doi.org/10.1000/xyz123")
        assert link.original_url == "https://doi.org/10.1000/xyz123"
        assert link.resolved_url is None
        assert link.title is None
        assert link.description is None
        assert link.doi is None
        assert link.summary is None
        assert link.body_text is None
        assert link.thumbnail_bytes is None

    def test_full(self):
        link = LinkEnrichment(
            original_url="https://doi.org/10.1000/xyz123",
            resolved_url="https://journal.example.com/article/xyz123",
            title="Nash Equilibria in Dynamic Games",
            description="We study Nash equilibria in games with multiple stages.",
            doi="10.1000/xyz123",
            summary="A study of Nash equilibria with applications to auction theory.",
            body_text="Full article text here...",
            thumbnail_bytes=b"\xff\xd8\xff\xe0",
        )
        assert link.doi == "10.1000/xyz123"
        assert link.thumbnail_bytes == b"\xff\xd8\xff\xe0"

    def test_enrichment_path_defaults_to_empty_list(self):
        link = LinkEnrichment(original_url="https://example.com")
        assert link.enrichment_path == []

    def test_enrichment_path_accepts_list_of_strings(self):
        link = LinkEnrichment(
            original_url="https://example.com",
            enrichment_path=["stage_1", "stage_3_html", "stage_4_crossref"],
        )
        assert "stage_1" in link.enrichment_path
        assert "stage_4_crossref" in link.enrichment_path

    def test_llm_backend_used_defaults_to_none(self):
        link = LinkEnrichment(original_url="https://example.com")
        assert link.llm_backend_used is None

    def test_llm_backend_used_accepts_string(self):
        link = LinkEnrichment(original_url="https://example.com", llm_backend_used="lemonade")
        assert link.llm_backend_used == "lemonade"


class TestLinkType:
    def test_enum_values(self):
        assert LinkType.FILE == "file"
        assert LinkType.WEBPAGE == "webpage"

    def test_default_is_webpage(self):
        link = LinkEnrichment(original_url="https://example.com")
        assert link.link_type == LinkType.WEBPAGE


class TestSanitizeCardText:
    def test_strips_bidi_overrides(self):
        assert sanitize_card_text("hello\u202eworld", 100) == "helloworld"

    def test_strips_null_bytes(self):
        assert sanitize_card_text("hello\x00world", 100) == "helloworld"

    def test_strips_zero_width(self):
        assert sanitize_card_text("hello\u200bworld", 100) == "helloworld"

    def test_nfc_normalization(self):
        # NFD café → NFC café
        assert sanitize_card_text("cafe\u0301", 100) == "café"

    def test_truncates_at_max_chars(self):
        assert len(sanitize_card_text("a" * 200, 150)) == 150

    def test_grapheme_aware_truncation(self):
        import grapheme
        # ZWJ emoji counts as 1 grapheme
        emoji = "👨‍👩‍👧‍👦"
        result = sanitize_card_text(emoji * 5, 3)
        assert grapheme.length(result) == 3


class TestCardDescription:
    def test_doi_with_abstract(self):
        link = LinkEnrichment(
            original_url="https://doi.org/10.1000/x",
            doi="10.1000/x",
            crossref_abstract="Key finding about X.",
            summary="AI summary.",
            description="OG desc.",
        )
        assert link.card_description == "Key finding about X."

    def test_doi_without_abstract_falls_to_summary(self):
        link = LinkEnrichment(
            original_url="https://doi.org/10.1000/x",
            doi="10.1000/x",
            summary="AI summary.",
            description="OG desc.",
        )
        assert link.card_description == "AI summary."

    def test_file_prefers_summary(self):
        link = LinkEnrichment(
            original_url="https://example.com/paper.pdf",
            link_type=LinkType.FILE,
            summary="AI summary.",
            description="PDF subject.",
        )
        assert link.card_description == "AI summary."

    def test_webpage_prefers_og(self):
        link = LinkEnrichment(
            original_url="https://example.com/page",
            link_type=LinkType.WEBPAGE,
            summary="AI summary.",
            description="OG description.",
        )
        assert link.card_description == "OG description."

    def test_webpage_without_og_falls_to_summary(self):
        link = LinkEnrichment(
            original_url="https://example.com/page",
            link_type=LinkType.WEBPAGE,
            summary="AI summary.",
        )
        assert link.card_description == "AI summary."

    def test_both_missing_returns_empty(self):
        link = LinkEnrichment(original_url="https://example.com")
        assert link.card_description == ""


class TestCardTitle:
    def test_crossref_title_wins(self):
        link = LinkEnrichment(
            original_url="https://example.com",
            crossref_title="Crossref Title",
            title="OG Title",
        )
        assert link.card_title == "Crossref Title"

    def test_og_title_fallback(self):
        link = LinkEnrichment(
            original_url="https://example.com",
            title="OG Title",
        )
        assert link.card_title == "OG Title"

    def test_missing_returns_empty(self):
        link = LinkEnrichment(original_url="https://example.com")
        assert link.card_title == ""


class TestEnrichmentRank:
    def test_doi_highest(self):
        link = LinkEnrichment(original_url="https://doi.org/10.1000/x", doi="10.1000/x")
        assert link.enrichment_rank == 4

    def test_file_over_webpage_with_og(self):
        link_file = LinkEnrichment(original_url="https://example.com/doc.pdf", link_type=LinkType.FILE)
        link_webpage = LinkEnrichment(original_url="https://example.com/page", link_type=LinkType.WEBPAGE, title="OG Title")
        assert link_file.enrichment_rank == 3
        assert link_webpage.enrichment_rank == 2

    def test_bare_link_lowest(self):
        link = LinkEnrichment(original_url="https://example.com")
        assert link.enrichment_rank == 1


def test_link_enrichment_dump_has_card_fields():
    """`enrich --json` dumps the model; docs/commands.md promises these three keys."""
    link = LinkEnrichment(
        original_url="https://doi.org/10.1000/x", doi="10.1000/x", crossref_title="Crossref Title",
        crossref_abstract="Abstract text",
    )
    dumped = link.model_dump(mode="json")
    assert dumped["enrichment_rank"] == 4
    assert dumped["card_title"] == "Crossref Title"
    assert dumped["card_description"] == "Abstract text"


class TestUnifiedPost:
    def test_minimal(self):
        post = UnifiedPost(
            source_id="113456789012345678",
            text="Hello world",
            source_url="https://fediscience.org/@user/113456789012345678",
            created_at=datetime(2024, 1, 15, 10, 30, tzinfo=timezone.utc),
        )
        assert post.source_id == "113456789012345678"
        assert post.text == "Hello world"
        assert post.is_reblog is False
        assert post.original_author is None
        assert post.original_url is None
        assert post.media == []
        assert post.hashtags == []
        assert post.urls == []
        assert post.links == []
        assert post.is_sensitive is False
        assert post.has_poll is False

    def test_reblog_fields(self):
        post = UnifiedPost(
            source_id="99999",
            text="Boosted: some text",
            source_url="https://fediscience.org/@user/99999",
            created_at=datetime(2024, 1, 15, tzinfo=timezone.utc),
            is_reblog=True,
            original_author="researcher@other.instance",
            original_url="https://other.instance/@researcher/12345",
        )
        assert post.is_reblog is True
        assert post.original_author == "researcher@other.instance"

    def test_with_media_and_hashtags(self):
        att = MediaAttachment(url="https://example.com/img.jpg", mime_type="image/jpeg")
        post = UnifiedPost(
            source_id="111",
            text="A post with media #Science",
            source_url="https://fediscience.org/@user/111",
            created_at=datetime(2024, 1, 15, tzinfo=timezone.utc),
            media=[att],
            hashtags=["Science"],
            urls=["https://example.com/paper"],
            is_sensitive=False,
            has_poll=False,
        )
        assert len(post.media) == 1
        assert "Science" in post.hashtags
        assert "https://example.com/paper" in post.urls


class TestPostStatus:
    def test_enum_values(self):
        assert PostStatus.POSTED.value == "posted"
        assert PostStatus.FAILED.value == "failed"
        assert PostStatus.SKIPPED.value == "skipped"


class TestPostResult:
    def test_success(self):
        result = PostResult(
            platform="bluesky",
            status=PostStatus.POSTED,
            post_url="https://bsky.app/profile/user/post/abc123",
        )
        assert result.status == PostStatus.POSTED
        assert result.error is None

    def test_failure(self):
        result = PostResult(
            platform="linkedin",
            status=PostStatus.FAILED,
            error="Rate limit exceeded",
        )
        assert result.status == PostStatus.FAILED
        assert result.post_url is None

    def test_skipped(self):
        result = PostResult(platform="bluesky", status=PostStatus.SKIPPED)
        assert result.status == PostStatus.SKIPPED


class TestPlatformState:
    def test_empty(self):
        state = PlatformState()
        assert state.last_toot_id is None
        assert state.last_status is None
        assert state.last_posted_at is None
        assert state.last_error is None

    def test_full(self):
        state = PlatformState(
            last_toot_id=113456789012345678,
            last_status="posted",
            last_posted_at=datetime(2024, 1, 15, 10, 30, tzinfo=timezone.utc),
            last_error=None,
        )
        assert state.last_toot_id == 113456789012345678
        assert state.last_status == "posted"

    def test_auth_status_default(self):
        ps = PlatformState()
        assert ps.auth_status == "normal"

    def test_refresh_fields_defaults(self):
        ps = PlatformState()
        assert ps.refresh_warning_last_sent is None


class TestIsMediaOnly:
    def _make_post(self, text="", media=None):
        return UnifiedPost(
            source_id="1", text=text,
            source_url="https://fediscience.org/@user/1",
            created_at=datetime(2024, 1, 15, tzinfo=timezone.utc),
            media=media or [],
        )

    def _make_media(self):
        return [MediaAttachment(url="https://example.com/img.jpg", mime_type="image/jpeg")]

    def test_is_media_only_true_for_url_only_text(self):
        post = self._make_post(text="https://example.com", media=self._make_media())
        assert post.is_media_only is True

    def test_is_media_only_true_for_hashtag_only_text(self):
        post = self._make_post(text="#photo #science", media=self._make_media())
        assert post.is_media_only is True

    def test_is_media_only_true_for_whitespace_only_text(self):
        post = self._make_post(text="   ", media=self._make_media())
        assert post.is_media_only is True

    def test_is_media_only_true_for_empty_text(self):
        post = self._make_post(text="", media=self._make_media())
        assert post.is_media_only is True

    def test_is_media_only_false_with_prose(self):
        post = self._make_post(text="Great paper! https://example.com", media=self._make_media())
        assert post.is_media_only is False

    def test_is_media_only_false_without_media(self):
        post = self._make_post(text="", media=[])
        assert post.is_media_only is False
