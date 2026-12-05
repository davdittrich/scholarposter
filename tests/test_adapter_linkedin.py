"""Tests for scholarposter.adapters.linkedin"""
import json
from datetime import datetime, timezone
from unittest.mock import patch
import httpx
import pytest
import respx
from scholarposter.adapters.linkedin import LinkedInAdapter
from scholarposter.config import EnrichmentConfig, MediaConfig, ThumbnailFallbackConfig
from scholarposter.models import UnifiedPost, MediaAttachment, LinkEnrichment, PostStatus


def make_post(text="Hello world", urls=None, media=None, links=None) -> UnifiedPost:
    return UnifiedPost(
        source_id="1",
        text=text,
        source_url="https://fediscience.org/@user/1",
        created_at=datetime(2024, 1, 15, tzinfo=timezone.utc),
        urls=urls or [],
        media=media or [],
        links=links or [],
    )


class TestLinkedInAdapter:
    def test_platform_name(self):
        adapter = LinkedInAdapter(access_token="test_token", owner_urn="urn:li:person:abc123")
        assert adapter.platform_name == "linkedin"

    def test_dry_run_makes_no_api_calls(self):
        adapter = LinkedInAdapter(access_token="test_token", owner_urn="urn:li:person:abc123")
        post = make_post("Hello LinkedIn")
        result = adapter.post(post, dry_run=True)
        assert result.status == PostStatus.POSTED

    @respx.mock
    def test_text_post(self):
        respx.post("https://api.linkedin.com/rest/posts").mock(
            return_value=httpx.Response(201, headers={"x-restli-id": "urn:li:share:1234"})
        )
        adapter = LinkedInAdapter(access_token="test_token", owner_urn="urn:li:person:abc123")
        post = make_post("Test post text")
        result = adapter.post(post)
        assert result.status == PostStatus.POSTED

    @respx.mock
    def test_article_post_with_link(self):
        """Updated: thumbnail_bytes required; mock _upload_image and posts API."""
        respx.post("https://api.linkedin.com/rest/posts").mock(
            return_value=httpx.Response(201, headers={"x-restli-id": "urn:li:share:5678"})
        )
        link = LinkEnrichment(
            original_url="https://example.com/paper",
            title="Test Paper",
            description="An important paper",
            thumbnail_bytes=b"IMGDATA",
        )
        adapter = LinkedInAdapter(
            access_token="test_token",
            owner_urn="urn:li:person:abc123",
            media_config=MediaConfig(enabled=True),
        )
        post = make_post("Check this out", links=[link])
        with patch.object(adapter, '_upload_image', return_value="urn:li:image:5678"):
            result = adapter.post(post)
        assert result.status == PostStatus.POSTED

    @respx.mock
    def test_api_failure_returns_failed(self):
        respx.post("https://api.linkedin.com/rest/posts").mock(
            return_value=httpx.Response(400, json={"message": "Bad request"})
        )
        adapter = LinkedInAdapter(access_token="test_token", owner_urn="urn:li:person:abc123")
        post = make_post("Test post")
        result = adapter.post(post)
        assert result.status == PostStatus.FAILED
        assert result.retryable is False

    @respx.mock
    def test_image_upload_flow(self):
        # Step 1: register image upload
        respx.post("https://api.linkedin.com/rest/images?action=initializeUpload").mock(
            return_value=httpx.Response(200, json={
                "value": {
                    "uploadUrl": "https://upload.linkedin.com/media/upload",
                    "image": "urn:li:image:1234",
                }
            })
        )
        # Step 2: upload binary
        respx.put("https://upload.linkedin.com/media/upload").mock(
            return_value=httpx.Response(201)
        )
        # Step 3: post with image
        respx.post("https://api.linkedin.com/rest/posts").mock(
            return_value=httpx.Response(201, headers={"x-restli-id": "urn:li:share:9999"})
        )
        att = MediaAttachment(url="https://example.com/img.jpg", mime_type="image/jpeg", alt_text="A chart")
        adapter = LinkedInAdapter(access_token="test_token", owner_urn="urn:li:person:abc123")
        with patch("scholarposter.adapters.linkedin.download_media", return_value=b"\xff\xd8\xff"):
            post = make_post("Post with image", media=[att])
            result = adapter.post(post)
        assert result.status == PostStatus.POSTED

class TestCommentaryEscaping:
    """mastodon-kd0: LinkedIn cuts commentary at an unescaped little-text character."""

    def _commentary(self, text):
        adapter = LinkedInAdapter(
            access_token="[REDACTED:API key param]", owner_urn="urn:li:person:test",
        )
        post = UnifiedPost(
            source_id="1", text=text, source_url="https://x.com/1",
            created_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
        )
        return adapter._build_payload(post, image_urn=None)["commentary"]

    def test_reserved_characters_are_escaped(self):
        out = self._commentary("shim (delegate-agy) a_b [x] {y} <z> p|q *s* ~t~ @u back\\slash")
        assert out == (
            "shim \\(delegate-agy\\) a\\_b \\[x\\] \\{y\\} \\<z\\> p\\|q \\*s\\* \\~t\\~ \\@u back\\\\slash"
        )

    def test_hashtag_stays_plain(self):
        assert self._commentary("over #Antigravity #cli") == "over #Antigravity #cli"


class TestCardDescriptionInPayload:
    """FR-20c, FR-34a: summary in article card, not in text."""

    def test_summary_not_in_commentary(self):
        """FR-20c: summary never appended to commentary text."""
        adapter = LinkedInAdapter(
            access_token="test-token", owner_urn="urn:li:person:test",
            media_config=MediaConfig(enabled=True),
        )
        post = UnifiedPost(
            source_id="1", text="Check this out", source_url="https://x.com/1",
            created_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
            links=[LinkEnrichment(
                original_url="https://example.com",
                summary="AI summary that should NOT be in text",
            )],
        )
        payload = adapter._build_payload(post, image_urn=None)
        assert "AI summary that should NOT be in text" not in payload["commentary"]

    def test_article_uses_card_description(self):
        """FR-34a: article description from link.card_description."""
        adapter = LinkedInAdapter(
            access_token="test-token", owner_urn="urn:li:person:test",
            media_config=MediaConfig(enabled=True),
        )
        post = UnifiedPost(
            source_id="1", text="Paper", source_url="https://x.com/1",
            created_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
            links=[LinkEnrichment(
                original_url="https://example.com",
                doi="10.1000/test",
                crossref_title="Crossref Title",
                crossref_abstract="Crossref Abstract",
                title="OG Title",
                description="OG Desc",
            )],
        )
        payload = adapter._build_payload(post, image_urn=None, article_thumbnail_urn="urn:li:image:T")
        # DOI link → card_description uses crossref_abstract
        assert payload["content"]["article"]["description"] == "Crossref Abstract"
        assert payload["content"]["article"]["title"] == "Crossref Title"

    def test_most_enriched_link_selected(self):
        """FR-34a: most enriched URL drives the article card."""
        adapter = LinkedInAdapter(
            access_token="test-token", owner_urn="urn:li:person:test",
            media_config=MediaConfig(enabled=True),
        )
        post = UnifiedPost(
            source_id="1", text="Two links", source_url="https://x.com/1",
            created_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
            links=[
                LinkEnrichment(original_url="https://bare.com"),
                LinkEnrichment(original_url="https://doi.org/10.1000/x", doi="10.1000/x",
                               crossref_title="DOI Paper", crossref_abstract="DOI Abstract"),
            ],
        )
        payload = adapter._build_payload(post, image_urn=None, article_thumbnail_urn="urn:li:image:T")
        assert payload["content"]["article"]["source"] == "https://doi.org/10.1000/x"


class TestArticleThumbnailAndTitle:
    """WU-1: LinkedIn article payload — required title + thumbnail ImageUrn."""

    # ── helpers ──────────────────────────────────────────────────────────────

    @staticmethod
    def _adapter(media_enabled: bool = True) -> LinkedInAdapter:
        return LinkedInAdapter(
            access_token="tok",
            owner_urn="urn:li:person:test",
            media_config=MediaConfig(enabled=media_enabled),
        )

    # ── test 1: title netloc fallback when card_title is "" ──────────────────

    def test_article_title_always_present_when_no_card_title(self):
        """Discriminating: OLD omits 'title'; NEW uses netloc fallback."""
        adapter = self._adapter()
        post = UnifiedPost(
            source_id="1",
            text="no title link",
            source_url="https://x.com/1",
            created_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
            links=[LinkEnrichment(original_url="https://example.com/paper")],
        )
        # No title, no crossref_title → card_title == ""
        payload = adapter._build_payload(post, image_urn=None, article_thumbnail_urn="urn:li:image:T")
        article = payload["content"]["article"]
        assert "title" in article, "title key must always be present"
        assert article["title"] == "example.com"

    # ── test 2: title present when card_title truthy (regression guard) ──────

    def test_article_title_present_when_card_title_truthy(self):
        """Regression guard: crossref_title → article['title']."""
        adapter = self._adapter()
        post = UnifiedPost(
            source_id="1",
            text="paper",
            source_url="https://x.com/1",
            created_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
            links=[LinkEnrichment(
                original_url="https://example.com/paper",
                crossref_title="Paper X",
            )],
        )
        payload = adapter._build_payload(post, image_urn=None, article_thumbnail_urn="urn:li:image:T")
        assert payload["content"]["article"]["title"] == "Paper X"

    # ── test 3: thumbnailUrl must NOT appear; bytes=None → text-only ─────────

    @respx.mock
    def test_article_no_thumbnailUrl_field(self):
        """Discriminating: OLD sets thumbnailUrl; NEW must not; no bytes → no article block."""
        route = respx.post("https://api.linkedin.com/rest/posts").mock(
            return_value=httpx.Response(201, headers={"x-restli-id": "urn:li:share:X"})
        )
        adapter = LinkedInAdapter(
            access_token="tok", owner_urn="urn:li:person:test", media_config=MediaConfig(enabled=True),
            enrichment_cfg=EnrichmentConfig(thumbnail_fallback=ThumbnailFallbackConfig(enabled=False)),
        )
        link = LinkEnrichment(
            original_url="https://example.com/paper",
            thumbnail_bytes=None,
        )
        post = make_post("link post", links=[link])
        result = adapter.post(post)
        assert result.status == PostStatus.POSTED
        assert "thumbnailUrl" not in route.calls[0].request.content.decode()

    # ── test 4: thumbnail uploaded → article["thumbnail"] = urn ─────────────

    @respx.mock
    def test_article_thumbnail_uploaded_when_bytes_present(self):
        """Discriminating: when bytes present, article gets 'thumbnail' URN; no thumbnailUrl."""
        respx.post("https://api.linkedin.com/rest/posts").mock(
            return_value=httpx.Response(201, headers={"x-restli-id": "urn:li:share:X"})
        )
        link = LinkEnrichment(
            original_url="https://example.com/paper",
            thumbnail_bytes=b"IMGDATA",
            title="Paper",
        )
        adapter = self._adapter()
        post = make_post("link post", links=[link])
        with patch.object(adapter, '_upload_image', return_value="urn:li:image:ABC") as mock_up:
            result = adapter.post(post)
            mock_up.assert_called_once_with(b"IMGDATA")
        assert result.status == PostStatus.POSTED
        # Verify payload via _build_payload directly with the urn
        payload = adapter._build_payload(post, image_urn=None, article_thumbnail_urn="urn:li:image:ABC")
        article = payload["content"]["article"]
        assert article.get("thumbnail") == "urn:li:image:ABC"
        assert "thumbnailUrl" not in article

    # ── test 5: upload raises → FAILED, post API never called ────────────────

    def test_article_thumbnail_upload_failure_returns_failed(self):
        """Discriminating: _upload_image raises → PostStatus.FAILED; no post API call."""
        link = LinkEnrichment(
            original_url="https://example.com/paper",
            thumbnail_bytes=b"IMGDATA",
        )
        adapter = self._adapter()
        post = make_post("link post", links=[link])
        with patch.object(adapter, '_upload_image', side_effect=httpx.HTTPError("timeout")):
            with patch("scholarposter.adapters.linkedin.httpx.Client") as mock_client:
                result = adapter.post(post)
                # httpx.Client should not be called for the posts API
                mock_client.assert_not_called()
        assert result.status == PostStatus.FAILED
        assert result.error and "thumbnail" in result.error.lower()

    # ── test 6: bytes=None, fallback disabled → FAILED (T-47) ───────────────

    @respx.mock
    def test_article_no_bytes_posts_text_only(self):
        """Link present, bytes=None, fallback disabled → POSTED text-only (no article block)."""
        route = respx.post("https://api.linkedin.com/rest/posts").mock(
            return_value=httpx.Response(201, headers={"x-restli-id": "urn:li:share:X"})
        )
        link = LinkEnrichment(
            original_url="https://example.com/paper",
            thumbnail_bytes=None,
        )
        adapter = LinkedInAdapter(
            access_token="tok",
            owner_urn="urn:li:person:test",
            media_config=MediaConfig(enabled=True),
            enrichment_cfg=EnrichmentConfig(thumbnail_fallback=ThumbnailFallbackConfig(enabled=False)),
        )
        post = make_post("link post", links=[link])
        result = adapter.post(post)
        assert result.status == PostStatus.POSTED
        assert "content" not in json.loads(route.calls[0].request.content)

    # ── test 7: media.enabled=False → text-only ──────

    @respx.mock
    def test_article_media_disabled_posts_text_only(self):
        """Media disabled → POSTED text-only, no thumbnail upload."""
        route = respx.post("https://api.linkedin.com/rest/posts").mock(
            return_value=httpx.Response(201, headers={"x-restli-id": "urn:li:share:X"})
        )
        link = LinkEnrichment(
            original_url="https://example.com/paper",
            thumbnail_bytes=b"IMGDATA",
        )
        adapter = self._adapter(media_enabled=False)
        post = make_post("link post", links=[link])
        with patch.object(adapter, "_upload_image") as mock_up:
            result = adapter.post(post)
        mock_up.assert_not_called()
        assert result.status == PostStatus.POSTED
        assert "content" not in json.loads(route.calls[0].request.content)


class TestThumbnailFallback:
    """T-45, T-46, T-48, T-54, T-55: thumbnail fallback integration tests."""

    @staticmethod
    def _adapter(thumbnail_fallback_enabled: bool = True, media_enabled: bool = True) -> LinkedInAdapter:
        return LinkedInAdapter(
            access_token="tok",
            owner_urn="urn:li:person:test",
            media_config=MediaConfig(enabled=media_enabled),
            enrichment_cfg=EnrichmentConfig(
                thumbnail_fallback=ThumbnailFallbackConfig(enabled=thumbnail_fallback_enabled)
            ),
        )

    @respx.mock
    def test_fallback_generates_thumbnail_when_missing(self):
        """T-45: fallback enabled, no bytes → generates JPEG, post succeeds."""
        respx.post("https://api.linkedin.com/rest/posts").mock(
            return_value=httpx.Response(201, headers={"x-restli-id": "urn:li:share:X"})
        )
        link = LinkEnrichment(original_url="https://arxiv.org/abs/2401.12345", thumbnail_bytes=None)
        adapter = self._adapter()
        post = make_post("paper link", links=[link])
        with patch.object(adapter, "_upload_image", return_value="urn:li:image:FALLBACK") as mock_up:
            result = adapter.post(post)
        assert result.status == PostStatus.POSTED
        assert mock_up.called
        uploaded_bytes = mock_up.call_args[0][0]
        assert uploaded_bytes is not None and len(uploaded_bytes) > 0

    def test_fallback_not_called_when_bytes_present(self):
        """T-46: bytes already set → generate_card_thumbnail not called."""
        link = LinkEnrichment(original_url="https://example.com/paper", thumbnail_bytes=b"IMGDATA")
        adapter = self._adapter()
        post = make_post("link post", links=[link])
        with patch("scholarposter.adapters.linkedin.generate_card_thumbnail") as mock_gen:
            with patch.object(adapter, "_upload_image", return_value="urn:li:image:ABC"):
                with patch("scholarposter.adapters.linkedin.httpx.Client") as mock_client:
                    mock_client.return_value.__enter__ = lambda s: mock_client.return_value
                    mock_client.return_value.__exit__ = lambda *a: False
                    mock_client.return_value.post.return_value.status_code = 201
                    mock_client.return_value.post.return_value.headers = {"x-restli-id": "urn:li:share:X"}
                    adapter.post(post)
        mock_gen.assert_not_called()

    @respx.mock
    def test_media_disabled_no_thumbnail_posts_text_only(self):
        """T-48: media.enabled=False, no thumbnail → text-only post, fallback never runs."""
        route = respx.post("https://api.linkedin.com/rest/posts").mock(
            return_value=httpx.Response(201, headers={"x-restli-id": "urn:li:share:X"})
        )
        link = LinkEnrichment(original_url="https://example.com/paper", thumbnail_bytes=None)
        adapter = self._adapter(media_enabled=False)
        post = make_post("link post", links=[link])
        with patch("scholarposter.adapters.linkedin.generate_card_thumbnail") as mock_gen:
            result = adapter.post(post)
        mock_gen.assert_not_called()
        assert result.status == PostStatus.POSTED
        assert "content" not in json.loads(route.calls[0].request.content)

    @respx.mock
    def test_fallback_exception_caught_posts_text_only(self):
        """T-54: generate_card_thumbnail raises → caught; the post goes out text-only."""
        route = respx.post("https://api.linkedin.com/rest/posts").mock(
            return_value=httpx.Response(201, headers={"x-restli-id": "urn:li:share:X"})
        )
        link = LinkEnrichment(original_url="https://example.com/paper", thumbnail_bytes=None)
        adapter = self._adapter()
        post = make_post("link post", links=[link])
        with patch("scholarposter.adapters.linkedin.generate_card_thumbnail", side_effect=RuntimeError("bad")):
            result = adapter.post(post)
        assert result.status == PostStatus.POSTED
        assert "content" not in json.loads(route.calls[0].request.content)

    @respx.mock
    def test_text_only_post_no_links_proceeds(self):
        """T-55: links=[] with enrichment_cfg passed → text-only post, no error."""
        respx.post("https://api.linkedin.com/rest/posts").mock(
            return_value=httpx.Response(201, headers={"x-restli-id": "urn:li:share:X"})
        )
        adapter = self._adapter()
        post = make_post("text only post with no links")
        result = adapter.post(post)
        assert result.status == PostStatus.POSTED


class TestClassification:
    """P10: 401 is auth_expired and skipped; only 429 and connect errors retry; escape before the 3000 cut."""

    @staticmethod
    def _adapter() -> LinkedInAdapter:
        return LinkedInAdapter(access_token="tok", owner_urn="urn:li:person:abc123")

    @respx.mock
    def test_401_sets_auth_expired_and_skips(self):
        respx.post("https://api.linkedin.com/rest/posts").mock(
            return_value=httpx.Response(401, json={"message": "Unauthorized"})
        )
        result = self._adapter().post(make_post("Test post"))
        assert result.status == PostStatus.SKIPPED
        assert result.auth_expired is True

    @respx.mock
    def test_read_timeout_posts_once(self):
        route = respx.post("https://api.linkedin.com/rest/posts").mock(
            side_effect=[httpx.ReadTimeout("slow"), httpx.Response(503)]
        )
        result = self._adapter().post(make_post("Test post"))
        assert route.call_count == 1
        assert result.status == PostStatus.FAILED
        assert result.retryable is False

    @respx.mock
    def test_5xx_is_not_retryable(self):
        respx.post("https://api.linkedin.com/rest/posts").mock(return_value=httpx.Response(503))
        assert self._adapter().post(make_post("Test post")).retryable is False

    @respx.mock
    @pytest.mark.parametrize("exc", [httpx.ConnectError("refused"), httpx.ConnectTimeout("slow")])
    def test_connect_errors_are_retryable(self, exc):
        respx.post("https://api.linkedin.com/rest/posts").mock(side_effect=exc)
        assert self._adapter().post(make_post("Test post")).retryable is True

    @respx.mock
    def test_429_is_retryable(self):
        respx.post("https://api.linkedin.com/rest/posts").mock(return_value=httpx.Response(429))
        assert self._adapter().post(make_post("Test post")).retryable is True

    @respx.mock
    def test_media_disabled_url_text_only(self):
        route = respx.post("https://api.linkedin.com/rest/posts").mock(
            return_value=httpx.Response(201, headers={"x-restli-id": "urn:li:share:1"})
        )
        link = LinkEnrichment(original_url="https://example.com/paper", thumbnail_bytes=b"IMG")
        adapter = LinkedInAdapter(
            access_token="tok", owner_urn="urn:li:person:abc123", media_config=MediaConfig(enabled=False),
        )
        result = adapter.post(make_post("see https://example.com/paper", links=[link]))
        assert result.status == PostStatus.POSTED
        assert "content" not in json.loads(route.calls[0].request.content)

    def test_escaped_text_at_most_3000(self):
        adapter = self._adapter()
        commentary = adapter._build_payload(make_post("(" * 2900), image_urn=None)["commentary"]
        assert len(commentary) <= 3000
        trailing = len(commentary.rstrip("…")) - len(commentary.rstrip("…").rstrip("\\"))
        assert trailing % 2 == 0, "lone trailing backslash"


class TestUploadAuthExpired:
    """mastodon-2a7.13: a 401 from either upload step is auth_expired, as at the posts endpoint."""

    _INIT = "https://api.linkedin.com/rest/images?action=initializeUpload"
    _PUT = "https://upload.linkedin.com/media/upload"

    def _mock_upload(self, failing_step):
        ok_init = httpx.Response(200, json={"value": {"uploadUrl": self._PUT, "image": "urn:li:image:1"}})
        respx.post(self._INIT).mock(return_value=httpx.Response(401) if failing_step == "init" else ok_init)
        respx.put(self._PUT).mock(return_value=httpx.Response(401 if failing_step == "put" else 201))
        return respx.post("https://api.linkedin.com/rest/posts").mock(
            return_value=httpx.Response(201, headers={"x-restli-id": "urn:li:share:1"})
        )

    @respx.mock
    @pytest.mark.parametrize("step", ["init", "put"])
    def test_article_thumbnail_401_is_skipped(self, step):
        posts = self._mock_upload(step)
        link = LinkEnrichment(original_url="https://example.com/paper", thumbnail_bytes=b"IMG")
        adapter = LinkedInAdapter(access_token="tok", owner_urn="urn:li:person:abc123")
        result = adapter.post(make_post("see it", links=[link]))
        assert result.status == PostStatus.SKIPPED
        assert result.auth_expired is True
        assert not posts.called

    @respx.mock
    @pytest.mark.parametrize("step", ["init", "put"])
    def test_image_401_is_skipped(self, step):
        posts = self._mock_upload(step)
        att = MediaAttachment(url="https://example.com/img.jpg", mime_type="image/jpeg", alt_text="A chart")
        adapter = LinkedInAdapter(access_token="tok", owner_urn="urn:li:person:abc123")
        with patch("scholarposter.adapters.linkedin.download_media", return_value=b"\xff\xd8\xff"):
            result = adapter.post(make_post("with image", media=[att]))
        assert result.status == PostStatus.SKIPPED
        assert result.auth_expired is True
        assert not posts.called
