"""Tests for scholarposter.enrichment.pipeline"""
import httpx
import pytest
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch
from scholarposter.enrichment.pipeline import EnrichmentPipeline
from scholarposter.config import EnrichmentConfig, CrossrefConfig, SummarizationConfig, UrlUnshortenConfig, ProgressiveEnrichmentConfig
from scholarposter.models import UnifiedPost, LinkEnrichment, LinkType
from scholarposter.state import StateManager


def _mock_html_client(html_text: str, content_type: str = "text/html", status: int = 200):
    """Build a mock httpx.Client that streams the given HTML text."""
    mock_stream = MagicMock()
    mock_stream.status_code = status
    mock_stream.headers = {"content-type": content_type}
    if status >= 400:
        mock_stream.raise_for_status.side_effect = httpx.HTTPStatusError(
            "error", request=MagicMock(), response=MagicMock()
        )
    mock_stream.iter_bytes.return_value = [html_text.encode()]
    mock_stream_ctx = MagicMock()
    mock_stream_ctx.__enter__ = MagicMock(return_value=mock_stream)
    mock_stream_ctx.__exit__ = MagicMock(return_value=False)
    mock_client = MagicMock()
    mock_client.stream.return_value = mock_stream_ctx
    mock_client.__enter__ = MagicMock(return_value=mock_client)
    mock_client.__exit__ = MagicMock(return_value=False)
    return mock_client


def make_post(urls=None, text="A post", hashtags=None) -> UnifiedPost:
    return UnifiedPost(
        source_id="1",
        text=text,
        source_url="https://fediscience.org/@user/1",
        created_at=datetime(2024, 1, 15, tzinfo=timezone.utc),
        urls=urls or [],
        hashtags=hashtags or [],
    )


@pytest.fixture
def state_dir(tmp_path):
    return tmp_path


@pytest.fixture
def state(state_dir):
    return StateManager(state_dir=state_dir)


@pytest.fixture
def config():
    return EnrichmentConfig(
        crossref=CrossrefConfig(enabled=True, etiquette_email="test@example.com"),
        summarization=SummarizationConfig(enabled=False),
        url_unshorten=UrlUnshortenConfig(enabled=True),
    )


class TestEnrichmentPipeline:
    def test_no_urls_returns_empty_links(self, config, state):
        pipeline = EnrichmentPipeline(config=config, cache=state)
        post = make_post(urls=[])
        result = pipeline.enrich(post)
        assert result.links == []

    def test_url_produces_link_enrichment(self, config, state):
        pipeline = EnrichmentPipeline(config=config, cache=state)
        html_text = "<html><head><title>Test Paper</title></head></html>"
        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", return_value="https://example.com/paper"),
            patch("scholarposter.enrichment.pipeline.detect_content_type", return_value="text/html"),
            patch("scholarposter.enrichment.media.httpx.Client",
                  return_value=_mock_html_client(html_text)),
            patch("scholarposter.enrichment.pipeline.extract_og_tags", return_value={
                "title": "Test Paper",
                "description": "A great paper",
                "image": None,
            }),
            patch("scholarposter.enrichment.pipeline.extract_body_text", return_value="Full article text."),
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=[]),
        ):
            post = make_post(urls=["https://example.com/paper"])
            result = pipeline.enrich(post)
            assert len(result.links) == 1
            assert result.links[0].title == "Test Paper"
            assert result.links[0].body_text == "Full article text."

    def test_doi_detected_triggers_lookup(self, config, state):
        pipeline = EnrichmentPipeline(config=config, cache=state)
        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", return_value="https://doi.org/10.1000/test"),
            patch("scholarposter.enrichment.pipeline.detect_content_type", return_value="text/html"),
            patch("scholarposter.enrichment.media.httpx.Client",
                  return_value=_mock_html_client("<html></html>")),
            patch("scholarposter.enrichment.pipeline.extract_og_tags", return_value={"title": None, "description": None, "image": None}),
            patch("scholarposter.enrichment.pipeline.extract_body_text", return_value=None),
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=["10.1000/test"]),
            patch("scholarposter.enrichment.pipeline.lookup_doi", return_value={
                "title": "DOI Paper Title",
                "abstract": "Abstract text here.",
                "authors": ["Jane Researcher"],
            }),
        ):
            post = make_post(urls=["https://doi.org/10.1000/test"])
            result = pipeline.enrich(post)
            assert len(result.links) == 1
            assert result.links[0].doi == "10.1000/test"
            assert result.links[0].title == "DOI Paper Title"

    def test_stage_failure_does_not_abort(self, config, state):
        pipeline = EnrichmentPipeline(config=config, cache=state)
        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", side_effect=Exception("network error")),
        ):
            post = make_post(urls=["https://example.com/paper"])
            result = pipeline.enrich(post)
            # Should not raise; post still returned
            assert isinstance(result, UnifiedPost)

    def test_cached_doi_skips_api_lookup(self, config, state):
        pipeline = EnrichmentPipeline(config=config, cache=state)
        doi = "10.1000/cached"
        state.cache_set(f"doi:{doi}", {"title": "Cached Title", "abstract": "Cached abstract.", "authors": []}, ttl_days=7)
        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", return_value="https://doi.org/10.1000/cached"),
            patch("scholarposter.enrichment.pipeline.detect_content_type", return_value="text/html"),
            patch("scholarposter.enrichment.media.httpx.Client",
                  return_value=_mock_html_client("<html></html>")),
            patch("scholarposter.enrichment.pipeline.extract_og_tags", return_value={"title": None, "description": None, "image": None}),
            patch("scholarposter.enrichment.pipeline.extract_body_text", return_value=None),
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=[doi]),
            patch("scholarposter.enrichment.pipeline.lookup_doi") as mock_lookup,
        ):
            post = make_post(urls=["https://doi.org/10.1000/cached"])
            result = pipeline.enrich(post)
            mock_lookup.assert_not_called()
            assert result.links[0].title == "Cached Title"

    def test_pdf_url_uses_pdf_extractor(self, config, state):
        pipeline = EnrichmentPipeline(config=config, cache=state)
        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", return_value="https://example.com/paper.pdf"),
            patch("scholarposter.enrichment.pipeline.detect_content_type", return_value="application/pdf"),
            patch("scholarposter.enrichment.pipeline.download_media", return_value=b"%PDF-fake"),
            patch("scholarposter.enrichment.pipeline.extract_pdf_metadata", return_value={"title": "PDF Title", "description": "PDF Desc"}),
            patch("scholarposter.enrichment.pipeline.extract_pdf_text", return_value="PDF body text here"),
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=[]),
        ):
            post = make_post(urls=["https://example.com/paper.pdf"])
            result = pipeline.enrich(post)
            assert result.links[0].title == "PDF Title"
            assert result.links[0].body_text == "PDF body text here"


class TestThumbnailDownload:
    def test_thumbnail_bytes_set_when_og_image_present(self, config, state):
        """_enrich_html must download thumbnail bytes when OG image is present."""
        pipeline = EnrichmentPipeline(config=config, cache=state)
        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", side_effect=lambda u, **kw: u),
            patch("scholarposter.enrichment.pipeline.detect_content_type", return_value="text/html"),
            patch("scholarposter.enrichment.media.httpx.Client",
                  return_value=_mock_html_client("<html></html>")),
            patch("scholarposter.enrichment.pipeline.extract_og_tags", return_value={
                "title": "Paper", "description": None, "image": "https://example.com/thumb.jpg",
            }),
            patch("scholarposter.enrichment.pipeline.extract_body_text", return_value=None),
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=[]),
            patch("scholarposter.enrichment.pipeline.download_media", return_value=b"fake-image-bytes") as mock_dl,
        ):
            post = make_post(urls=["https://example.com/paper"])
            result = pipeline.enrich(post)
            assert result.links[0].thumbnail_bytes == b"fake-image-bytes"
            mock_dl.assert_called_once()

    def test_thumbnail_bytes_none_when_download_fails(self, config, state):
        """_enrich_html gracefully handles thumbnail download failure."""
        pipeline = EnrichmentPipeline(config=config, cache=state)
        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", side_effect=lambda u, **kw: u),
            patch("scholarposter.enrichment.pipeline.detect_content_type", return_value="text/html"),
            patch("scholarposter.enrichment.media.httpx.Client",
                  return_value=_mock_html_client("<html></html>")),
            patch("scholarposter.enrichment.pipeline.extract_og_tags", return_value={
                "title": "Paper", "description": None, "image": "https://example.com/thumb.jpg",
            }),
            patch("scholarposter.enrichment.pipeline.extract_body_text", return_value=None),
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=[]),
            patch("scholarposter.enrichment.pipeline.download_media", side_effect=Exception("timeout")),
        ):
            post = make_post(urls=["https://example.com/paper"])
            result = pipeline.enrich(post)
            assert result.links[0].thumbnail_bytes is None
            assert result.links[0].thumbnail_url == "https://example.com/thumb.jpg"


class TestDoiDedup:
    def test_enrich_doi_skips_detection_when_doi_already_set(self, config, state):
        """_enrich_doi skips detect_dois when link.doi is already set by HTML/PDF stage."""
        pipeline = EnrichmentPipeline(config=config, cache=state)
        link = LinkEnrichment(original_url="https://doi.org/10.1234/test", doi="10.1234/test")
        with (
            patch("scholarposter.enrichment.pipeline.detect_dois") as mock_detect,
            patch("scholarposter.enrichment.pipeline.lookup_doi", return_value={
                "title": "Test Title", "abstract": "Abstract", "authors": [],
            }),
        ):
            result = pipeline._enrich_doi(link, "some context")
            mock_detect.assert_not_called()
            assert result.title == "Test Title"

    def test_enrich_doi_calls_detection_when_doi_not_set(self, config, state):
        """_enrich_doi calls detect_dois when link.doi is None."""
        pipeline = EnrichmentPipeline(config=config, cache=state)
        link = LinkEnrichment(original_url="https://example.com/paper", resolved_url="https://example.com/paper")
        with (
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=["10.1234/found"]) as mock_detect,
            patch("scholarposter.enrichment.pipeline.lookup_doi", return_value={
                "title": "Found Title", "abstract": "Abstract", "authors": [],
            }),
        ):
            result = pipeline._enrich_doi(link, "contains 10.1234/found")
            mock_detect.assert_called_once()
            assert result.doi == "10.1234/found"


class TestUrlJoinResolution:
    def test_relative_og_image_resolved(self, state):
        """FR-21: OG image with relative path is resolved against page URL."""
        config = EnrichmentConfig(
            crossref=CrossrefConfig(enabled=False),
            summarization=SummarizationConfig(enabled=False),
        )
        pipeline = EnrichmentPipeline(config=config, cache=state)
        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", side_effect=lambda u, **kw: u),
            patch("scholarposter.enrichment.pipeline.detect_content_type", return_value="text/html"),
            patch("scholarposter.enrichment.media.httpx.Client",
                  return_value=_mock_html_client("<html></html>")),
            patch("scholarposter.enrichment.pipeline.extract_og_tags", return_value={
                "title": "Paper", "image": "/images/thumb.jpg",
            }),
            patch("scholarposter.enrichment.pipeline.extract_body_text", return_value=""),
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=[]),
            patch("scholarposter.enrichment.pipeline.download_media", return_value=b"thumb"),
        ):
            post = make_post(urls=["https://example.com/article/123"])
            result = pipeline.enrich(post)
            assert result.links[0].thumbnail_url == "https://example.com/images/thumb.jpg"

    def test_absolute_og_image_unchanged(self, state):
        """urljoin is a no-op for absolute URLs — no regression."""
        config = EnrichmentConfig(
            crossref=CrossrefConfig(enabled=False),
            summarization=SummarizationConfig(enabled=False),
        )
        pipeline = EnrichmentPipeline(config=config, cache=state)
        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", side_effect=lambda u, **kw: u),
            patch("scholarposter.enrichment.pipeline.detect_content_type", return_value="text/html"),
            patch("scholarposter.enrichment.media.httpx.Client",
                  return_value=_mock_html_client("<html></html>")),
            patch("scholarposter.enrichment.pipeline.extract_og_tags", return_value={
                "title": "Paper", "image": "https://cdn.example.com/thumb.jpg",
            }),
            patch("scholarposter.enrichment.pipeline.extract_body_text", return_value=""),
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=[]),
            patch("scholarposter.enrichment.pipeline.download_media", return_value=b"thumb"),
        ):
            post = make_post(urls=["https://example.com/article/123"])
            result = pipeline.enrich(post)
            assert result.links[0].thumbnail_url == "https://cdn.example.com/thumb.jpg"


class TestHtmlSizeGuard:
    def test_enrich_html_truncates_oversized_response(self, config, state):
        """HTML responses exceeding _MAX_HTML_BYTES are skipped without crashing."""
        pipeline = EnrichmentPipeline(config=config, cache=state)

        # One chunk just over the (patched) limit
        mock_client = _mock_html_client("x" * 1_001)

        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", side_effect=lambda u, **kw: u),
            patch("scholarposter.enrichment.pipeline.detect_content_type", return_value="text/html"),
            patch("scholarposter.enrichment.media.httpx.Client", return_value=mock_client),
            patch("scholarposter.enrichment.pipeline.extract_og_tags", return_value={}),
            patch("scholarposter.enrichment.pipeline.extract_body_text", return_value=None) as mock_body,
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=[]),
            patch("scholarposter.enrichment.pipeline._MAX_HTML_BYTES", 1_000),
            patch("scholarposter.enrichment.pipeline.logger") as mock_logger,
        ):
            post = make_post(urls=["https://example.com/paper"])
            # Must not raise, must return a link
            result = pipeline.enrich(post)
            assert len(result.links) == 1
            mock_body.assert_not_called()
            # Positive control: the sink sees the skip warning
            assert any("skipped" in c.args[0] for c in mock_logger.warning.call_args_list)


class TestInputCaps:
    """Slice 4: whole documents reach the summarizer."""

    _PDF_URL = "https://example.com/paper.pdf"

    def _run_pdf(self, config, state):
        pipeline = EnrichmentPipeline(config=config, cache=state)
        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", return_value=self._PDF_URL),
            patch("scholarposter.enrichment.pipeline.detect_content_type", return_value="application/pdf"),
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=[]),
            patch("scholarposter.enrichment.pipeline.download_media", return_value=b"%PDF-fake") as mock_dl,
            patch("scholarposter.enrichment.pipeline.extract_pdf_metadata", return_value={}),
            patch("scholarposter.enrichment.pipeline.extract_pdf_text", return_value="pdf text") as mock_text,
        ):
            pipeline.enrich(make_post(urls=[self._PDF_URL]))
        return mock_dl, mock_text

    def test_max_html_bytes_is_50mb(self):
        from scholarposter.enrichment.pipeline import _MAX_HTML_BYTES
        assert _MAX_HTML_BYTES == 50_000_000

    def test_6mb_html_reaches_extract_body_text_whole(self, config, state):
        pipeline = EnrichmentPipeline(config=config, cache=state)
        body = "x" * 6_000_000
        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", side_effect=lambda u, **kw: u),
            patch("scholarposter.enrichment.pipeline.detect_content_type", return_value="text/html"),
            patch("scholarposter.enrichment.media.httpx.Client", return_value=_mock_html_client(body)),
            patch("scholarposter.enrichment.pipeline.extract_og_tags", return_value={}),
            patch("scholarposter.enrichment.pipeline.extract_body_text", return_value=None) as mock_body,
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=[]),
            patch("scholarposter.enrichment.pipeline.logger") as mock_logger,
        ):
            pipeline.enrich(make_post(urls=["https://example.com/paper"]))
        mock_body.assert_called_once()
        assert len(mock_body.call_args.args[0]) == 6_000_000
        assert not any("skipped" in c.args[0] for c in mock_logger.warning.call_args_list)

    def test_page_reaches_parsers_as_bytes_so_declared_charset_applies(self, config, state):
        pipeline = EnrichmentPipeline(config=config, cache=state)
        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", side_effect=lambda u, **kw: u),
            patch("scholarposter.enrichment.pipeline.detect_content_type", return_value="text/html"),
            patch("scholarposter.enrichment.pipeline._fetch", return_value="Caf\xe9".encode("latin-1")),
            patch("scholarposter.enrichment.pipeline.extract_og_tags", return_value={}) as mock_og,
            patch("scholarposter.enrichment.pipeline.extract_body_text", return_value=None) as mock_body,
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=[]),
        ):
            pipeline.enrich(make_post(urls=["https://example.com/paper"]))
        assert mock_og.call_args.args[0] == "Caf\xe9".encode("latin-1")
        assert mock_body.call_args.args[0] == "Caf\xe9".encode("latin-1")

    def test_enrich_pdf_passes_caps_and_no_max_pages(self, config, state):
        mock_dl, mock_text = self._run_pdf(config, state)
        mock_dl.assert_called_once_with(self._PDF_URL, timeout=30, max_bytes=500_000_000,
                                       accept=("application/pdf", "application/octet-stream"))
        mock_text.assert_called_once_with(b"%PDF-fake")

    def test_enrich_pdf_http_client_timeout_is_30(self, config, state):
        """The real download_media runs; the httpx per-step timeout is 30 (the total deadline is 30 too)."""
        pipeline = EnrichmentPipeline(config=config, cache=state)
        mock_client = _mock_html_client("%PDF-fake", content_type="application/pdf")
        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", return_value=self._PDF_URL),
            patch("scholarposter.enrichment.pipeline.detect_content_type", return_value="application/pdf"),
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=[]),
            patch("scholarposter.enrichment.pipeline.extract_pdf_metadata", return_value={}),
            patch("scholarposter.enrichment.pipeline.extract_pdf_text", return_value=None),
            patch("scholarposter.enrichment.media.httpx.Client", return_value=mock_client) as mock_cls,
        ):
            pipeline.enrich(make_post(urls=[self._PDF_URL]))
        assert mock_cls.call_args.kwargs["timeout"] == 30

    def test_download_media_default_cap_stays_50mb(self):
        from scholarposter.enrichment.media import download_media
        over = _mock_html_client("ok")
        over.stream.return_value.__enter__.return_value.headers["content-length"] = "50000001"
        with patch("scholarposter.enrichment.media.httpx.Client", return_value=over):
            assert download_media("https://example.com/x.jpg") is None
        at = _mock_html_client("ok")
        at.stream.return_value.__enter__.return_value.headers["content-length"] = "50000000"
        with patch("scholarposter.enrichment.media.httpx.Client", return_value=at):
            assert download_media("https://example.com/x.jpg") == b"ok"


class TestLinkTypeClassification:
    """FR-15a: pipeline sets link_type based on content type."""

    def test_pdf_url_classified_as_file(self, config, state):
        pipeline = EnrichmentPipeline(config=config, cache=state)
        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", return_value="https://example.com/paper.pdf"),
            patch("scholarposter.enrichment.pipeline.detect_content_type", return_value="application/pdf"),
            patch("scholarposter.enrichment.pipeline.download_media", return_value=b"%PDF-fake"),
            patch("scholarposter.enrichment.pipeline.extract_pdf_metadata", return_value={"title": "T"}),
            patch("scholarposter.enrichment.pipeline.extract_pdf_text", return_value="text"),
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=[]),
        ):
            post = make_post(urls=["https://example.com/paper.pdf"])
            result = pipeline.enrich(post)
            assert result.links[0].link_type == LinkType.FILE

    def test_html_url_classified_as_webpage(self, config, state):
        pipeline = EnrichmentPipeline(config=config, cache=state)
        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", return_value="https://example.com/page"),
            patch("scholarposter.enrichment.pipeline.detect_content_type", return_value="text/html"),
            patch("scholarposter.enrichment.media.httpx.Client",
                  return_value=_mock_html_client("<html></html>")),
            patch("scholarposter.enrichment.pipeline.extract_og_tags", return_value={"title": None, "description": None, "image": None}),
            patch("scholarposter.enrichment.pipeline.extract_body_text", return_value=None),
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=[]),
        ):
            post = make_post(urls=["https://example.com/page"])
            result = pipeline.enrich(post)
            assert result.links[0].link_type == LinkType.WEBPAGE

    def test_unknown_content_type_defaults_to_webpage(self, config, state):
        pipeline = EnrichmentPipeline(config=config, cache=state)
        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", return_value="https://example.com/thing"),
            patch("scholarposter.enrichment.pipeline.detect_content_type", return_value="application/octet-stream"),
            patch("scholarposter.enrichment.media.httpx.Client",
                  return_value=_mock_html_client("<html></html>")),
            patch("scholarposter.enrichment.pipeline.extract_og_tags", return_value={"title": None, "description": None, "image": None}),
            patch("scholarposter.enrichment.pipeline.extract_body_text", return_value=None),
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=[]),
        ):
            post = make_post(urls=["https://example.com/thing"])
            result = pipeline.enrich(post)
            assert result.links[0].link_type == LinkType.WEBPAGE

    def test_classification_uses_resolved_url(self, config, state):
        """FR-15a: classification must use resolved URL, not original."""
        pipeline = EnrichmentPipeline(config=config, cache=state)
        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", return_value="https://example.com/paper.pdf"),
            patch("scholarposter.enrichment.pipeline.detect_content_type", return_value=None),
            patch("scholarposter.enrichment.pipeline.download_media", return_value=b"%PDF-fake"),
            patch("scholarposter.enrichment.pipeline.extract_pdf_metadata", return_value={}),
            patch("scholarposter.enrichment.pipeline.extract_pdf_text", return_value=None),
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=[]),
        ):
            post = make_post(urls=["https://t.co/shortlink"])
            result = pipeline.enrich(post)
            assert result.links[0].link_type == LinkType.FILE


class TestCrossrefFieldSeparation:
    """FR-20b: Crossref data stored in dedicated fields."""

    def test_crossref_title_stored_separately(self, config, state):
        pipeline = EnrichmentPipeline(config=config, cache=state)
        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", return_value="https://doi.org/10.1000/test"),
            patch("scholarposter.enrichment.pipeline.detect_content_type", return_value="text/html"),
            patch("scholarposter.enrichment.media.httpx.Client",
                  return_value=_mock_html_client("<html><head><title>OG Title</title></head></html>")),
            patch("scholarposter.enrichment.pipeline.extract_og_tags", return_value={
                "title": "OG Title", "description": "OG Desc", "image": None}),
            patch("scholarposter.enrichment.pipeline.extract_body_text", return_value=None),
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=["10.1000/test"]),
            patch("scholarposter.enrichment.pipeline.lookup_doi", return_value={
                "title": "Crossref Title", "abstract": "Crossref Abstract"}),
        ):
            post = make_post(urls=["https://doi.org/10.1000/test"])
            result = pipeline.enrich(post)
            link = result.links[0]
            assert link.crossref_title == "Crossref Title"
            assert link.crossref_abstract == "Crossref Abstract"
            assert link.title == "OG Title"
            assert link.description == "OG Desc"

    def test_crossref_fills_title_when_og_missing(self, config, state):
        pipeline = EnrichmentPipeline(config=config, cache=state)
        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", return_value="https://doi.org/10.1000/test"),
            patch("scholarposter.enrichment.pipeline.detect_content_type", return_value="text/html"),
            patch("scholarposter.enrichment.media.httpx.Client",
                  return_value=_mock_html_client("<html></html>")),
            patch("scholarposter.enrichment.pipeline.extract_og_tags", return_value={
                "title": None, "description": None, "image": None}),
            patch("scholarposter.enrichment.pipeline.extract_body_text", return_value=None),
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=["10.1000/test"]),
            patch("scholarposter.enrichment.pipeline.lookup_doi", return_value={
                "title": "Crossref Title", "abstract": "Crossref Abstract"}),
        ):
            post = make_post(urls=["https://doi.org/10.1000/test"])
            result = pipeline.enrich(post)
            link = result.links[0]
            assert link.crossref_title == "Crossref Title"
            assert link.title == "Crossref Title"
            assert link.crossref_abstract == "Crossref Abstract"
            assert link.description == "Crossref Abstract"


# ─── WU-2: Progressive Enrichment Gating + Audit Metadata ────────────────────

def _make_progressive_config(enabled: bool = True) -> EnrichmentConfig:
    """Build an EnrichmentConfig with progressive gating configured."""
    return EnrichmentConfig(
        crossref=CrossrefConfig(enabled=True, etiquette_email="test@example.com"),
        summarization=SummarizationConfig(enabled=False),
        url_unshorten=UrlUnshortenConfig(enabled=False),
        progressive=ProgressiveEnrichmentConfig(enabled=enabled),
    )


class TestStage25ProgressiveGating:
    """US-013: Stage 2.5 PDF pre-check — skip _enrich_pdf() when Crossref has sufficient abstract."""

    def test_skips_pdf_when_abstract_sufficient_and_progressive_enabled(self, state):
        """PDF download must NOT happen when crossref_abstract >= 20 chars and progressive.enabled."""
        cfg = _make_progressive_config(enabled=True)
        pipeline = EnrichmentPipeline(config=cfg, cache=state)
        long_abstract = "A" * 25  # >= 20 chars

        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", return_value="https://example.com/paper.pdf"),
            patch("scholarposter.enrichment.pipeline.detect_content_type", return_value="application/pdf"),
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=["10.1000/test"]),
            patch("scholarposter.enrichment.pipeline.lookup_doi", return_value={
                "title": "PDF Title", "abstract": long_abstract,
            }),
            patch("scholarposter.enrichment.pipeline.download_media") as mock_dl,
        ):
            post = make_post(urls=["https://example.com/paper.pdf"])
            result = pipeline.enrich(post)
            mock_dl.assert_not_called()  # PDF was NOT downloaded
            link = result.links[0]
            assert link.crossref_abstract == long_abstract
            assert "stage_2.5_skip" in link.enrichment_path

    def test_does_not_skip_pdf_when_progressive_disabled(self, state):
        """When progressive.enabled=False, PDF is always downloaded regardless of abstract."""
        cfg = _make_progressive_config(enabled=False)
        pipeline = EnrichmentPipeline(config=cfg, cache=state)
        long_abstract = "A" * 25

        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", return_value="https://example.com/paper.pdf"),
            patch("scholarposter.enrichment.pipeline.detect_content_type", return_value="application/pdf"),
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=["10.1000/test"]),
            patch("scholarposter.enrichment.pipeline.lookup_doi", return_value={
                "title": "PDF Title", "abstract": long_abstract,
            }),
            patch("scholarposter.enrichment.pipeline.download_media", return_value=b"%PDF-fake") as mock_dl,
            patch("scholarposter.enrichment.pipeline.extract_pdf_metadata", return_value={}),
            patch("scholarposter.enrichment.pipeline.extract_pdf_text", return_value="pdf text"),
        ):
            post = make_post(urls=["https://example.com/paper.pdf"])
            result = pipeline.enrich(post)
            mock_dl.assert_called_once()  # PDF WAS downloaded
            assert "stage_2.5_skip" not in result.links[0].enrichment_path

    def test_does_not_skip_pdf_when_abstract_too_short(self, state):
        """When crossref_abstract < 20 chars, PDF is downloaded even if progressive enabled."""
        cfg = _make_progressive_config(enabled=True)
        pipeline = EnrichmentPipeline(config=cfg, cache=state)
        short_abstract = "Too short"  # < 20 chars

        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", return_value="https://example.com/paper.pdf"),
            patch("scholarposter.enrichment.pipeline.detect_content_type", return_value="application/pdf"),
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=["10.1000/test"]),
            patch("scholarposter.enrichment.pipeline.lookup_doi", return_value={
                "title": "PDF Title", "abstract": short_abstract,
            }),
            patch("scholarposter.enrichment.pipeline.download_media", return_value=b"%PDF-fake") as mock_dl,
            patch("scholarposter.enrichment.pipeline.extract_pdf_metadata", return_value={}),
            patch("scholarposter.enrichment.pipeline.extract_pdf_text", return_value="pdf text"),
        ):
            post = make_post(urls=["https://example.com/paper.pdf"])
            result = pipeline.enrich(post)
            mock_dl.assert_called_once()  # PDF WAS downloaded
            assert "stage_2.5_skip" not in result.links[0].enrichment_path

    def test_does_not_skip_pdf_when_no_doi_found(self, state):
        """When DOI cannot be found, abstract is not available; PDF must be downloaded."""
        cfg = _make_progressive_config(enabled=True)
        pipeline = EnrichmentPipeline(config=cfg, cache=state)

        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", return_value="https://example.com/paper.pdf"),
            patch("scholarposter.enrichment.pipeline.detect_content_type", return_value="application/pdf"),
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=[]),
            patch("scholarposter.enrichment.pipeline.download_media", return_value=b"%PDF-fake") as mock_dl,
            patch("scholarposter.enrichment.pipeline.extract_pdf_metadata", return_value={}),
            patch("scholarposter.enrichment.pipeline.extract_pdf_text", return_value="pdf text"),
        ):
            post = make_post(urls=["https://example.com/paper.pdf"])
            result = pipeline.enrich(post)
            mock_dl.assert_called_once()

    def test_stage_25_only_applies_to_pdf_not_html(self, state):
        """Stage 2.5 must not be triggered for HTML URLs."""
        cfg = _make_progressive_config(enabled=True)
        pipeline = EnrichmentPipeline(config=cfg, cache=state)

        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", return_value="https://example.com/paper"),
            patch("scholarposter.enrichment.pipeline.detect_content_type", return_value="text/html"),
            patch("scholarposter.enrichment.media.httpx.Client",
                  return_value=_mock_html_client("<html></html>")),
            patch("scholarposter.enrichment.pipeline.extract_og_tags", return_value={
                "title": "HTML Paper", "description": None, "image": None}),
            patch("scholarposter.enrichment.pipeline.extract_body_text", return_value="html body"),
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=[]),
        ):
            post = make_post(urls=["https://example.com/paper"])
            result = pipeline.enrich(post)
            assert "stage_2.5_skip" not in result.links[0].enrichment_path


class TestStage5GuardAmendment:
    """FR-76: Stage 5 guard uses body_text OR crossref_abstract."""

    def test_summarizes_when_only_crossref_abstract_available(self, state):
        """Summarization must run when body_text is None but crossref_abstract is set."""
        cfg = EnrichmentConfig(
            crossref=CrossrefConfig(enabled=True, etiquette_email="test@example.com"),
            summarization=SummarizationConfig(enabled=True, backends=["extractive"]),
            url_unshorten=UrlUnshortenConfig(enabled=False),
        )
        pipeline = EnrichmentPipeline(config=cfg, cache=state)

        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", return_value="https://example.com/p"),
            patch("scholarposter.enrichment.pipeline.detect_content_type", return_value="text/html"),
            patch("scholarposter.enrichment.media.httpx.Client",
                  return_value=_mock_html_client("<html></html>")),
            patch("scholarposter.enrichment.pipeline.extract_og_tags", return_value={
                "title": None, "description": None, "image": None}),
            patch("scholarposter.enrichment.pipeline.extract_body_text", return_value=None),
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=["10.9999/x"]),
            patch("scholarposter.enrichment.pipeline.lookup_doi", return_value={
                "title": "Title", "abstract": "A long abstract that summarizer can use."}),
            patch("scholarposter.enrichment.pipeline.summarize",
                  return_value=("Summary from abstract.", "extractive", None)) as mock_summ,
        ):
            post = make_post(urls=["https://example.com/p"])
            result = pipeline.enrich(post)
            mock_summ.assert_called_once()
            # text_input to summarize() should be crossref_abstract, not body_text
            call_kwargs = mock_summ.call_args
            assert call_kwargs[1]["text"] != ""
            assert "stage_5_summarize" in result.links[0].enrichment_path

    def test_does_not_summarize_when_both_body_text_and_abstract_absent(self, state):
        """No summarization when both body_text and crossref_abstract are None."""
        cfg = EnrichmentConfig(
            crossref=CrossrefConfig(enabled=True),
            summarization=SummarizationConfig(enabled=True),
            url_unshorten=UrlUnshortenConfig(enabled=False),
        )
        pipeline = EnrichmentPipeline(config=cfg, cache=state)

        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", return_value="https://example.com/p"),
            patch("scholarposter.enrichment.pipeline.detect_content_type", return_value="text/html"),
            patch("scholarposter.enrichment.media.httpx.Client",
                  return_value=_mock_html_client("<html></html>")),
            patch("scholarposter.enrichment.pipeline.extract_og_tags", return_value={
                "title": None, "description": None, "image": None}),
            patch("scholarposter.enrichment.pipeline.extract_body_text", return_value=None),
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=[]),
            patch("scholarposter.enrichment.pipeline.summarize") as mock_summ,
        ):
            post = make_post(urls=["https://example.com/p"])
            pipeline.enrich(post)
            mock_summ.assert_not_called()


class TestDownSetPersistence:
    """The pipeline owns the per-run down set and passes it to summarize()."""

    def test_a_backend_down_on_the_first_url_is_skipped_on_the_second(self, state):
        from scholarposter.agy_client import BackendDown
        cfg = EnrichmentConfig(
            crossref=CrossrefConfig(enabled=False),
            summarization=SummarizationConfig(enabled=True, backends=["lemonade", "extractive"]),
            url_unshorten=UrlUnshortenConfig(enabled=False),
        )
        pipeline = EnrichmentPipeline(config=cfg, cache=state)
        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", side_effect=lambda u, *a, **k: u),
            patch("scholarposter.enrichment.pipeline.detect_content_type", return_value="text/html"),
            patch("scholarposter.enrichment.media.httpx.Client",
                  return_value=_mock_html_client("<html></html>")),
            patch("scholarposter.enrichment.pipeline.extract_og_tags", return_value={}),
            patch("scholarposter.enrichment.pipeline.extract_body_text", return_value="body"),
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=[]),
            patch("scholarposter.enrichment.summarizer.summarize_lemonade",
                  side_effect=BackendDown("ConnectError")) as lem,
            patch("scholarposter.enrichment.summarizer.summarize_extractive",
                  return_value="ext summary") as ext,
        ):
            result = pipeline.enrich(make_post(urls=["https://example.com/p1", "https://example.com/p2"]))
        assert [l.llm_backend_used for l in result.links] == ["extractive", "extractive"]
        assert lem.call_count == 1
        assert ext.call_count == 2
        assert pipeline._down == {"lemonade"}

    def test_a_new_pipeline_starts_with_an_empty_set(self, config, state):
        assert EnrichmentPipeline(config=config, cache=state)._down == set()


class TestEnrichmentMetadataFields:
    """enrichment_path and llm_backend_used are populated by the pipeline."""

    def test_enrichment_path_records_crossref_stage(self, state):
        """'stage_4_crossref' must appear in enrichment_path when Crossref is queried."""
        cfg = EnrichmentConfig(
            crossref=CrossrefConfig(enabled=True, etiquette_email="test@example.com"),
            summarization=SummarizationConfig(enabled=False),
            url_unshorten=UrlUnshortenConfig(enabled=False),
        )
        pipeline = EnrichmentPipeline(config=cfg, cache=state)

        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", return_value="https://example.com/p"),
            patch("scholarposter.enrichment.pipeline.detect_content_type", return_value="text/html"),
            patch("scholarposter.enrichment.media.httpx.Client",
                  return_value=_mock_html_client("<html></html>")),
            patch("scholarposter.enrichment.pipeline.extract_og_tags", return_value={
                "title": None, "description": None, "image": None}),
            patch("scholarposter.enrichment.pipeline.extract_body_text", return_value=None),
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=["10.1/x"]),
            patch("scholarposter.enrichment.pipeline.lookup_doi", return_value={
                "title": "T", "abstract": "Abstract text."}),
        ):
            post = make_post(urls=["https://example.com/p"])
            result = pipeline.enrich(post)
            assert "stage_4_crossref" in result.links[0].enrichment_path

    def test_llm_usage_populated_after_summarization(self, state):
        """link.llm_tokens/cost must be set after Stage 5 if usage info available."""
        from scholarposter.agy_client import AgyUsage
        cfg = EnrichmentConfig(
            crossref=CrossrefConfig(enabled=False),
            summarization=SummarizationConfig(enabled=True, backends=["agy", "lemonade", "ollama", "extractive"]),
            url_unshorten=UrlUnshortenConfig(enabled=False),
        )
        pipeline = EnrichmentPipeline(config=cfg, cache=state)
        usage = AgyUsage(tokens_used=123, cost_usd=0.00045, cost_currency="USD",
                           is_estimated=False, cost_is_estimated=True)

        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", return_value="https://example.com/p"),
            patch("scholarposter.enrichment.pipeline.detect_content_type", return_value="text/html"),
            patch("scholarposter.enrichment.media.httpx.Client",
                  return_value=_mock_html_client("<html></html>")),
            patch("scholarposter.enrichment.pipeline.extract_og_tags", return_value={}),
            patch("scholarposter.enrichment.pipeline.extract_body_text", return_value="body"),
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=[]),
            patch("scholarposter.enrichment.pipeline.summarize",
                  return_value=("A summary.", "agy", usage)),
        ):
            post = make_post(urls=["https://example.com/p"])
            result = pipeline.enrich(post)
            link = result.links[0]
            assert link.llm_backend_used == "agy"
            assert link.llm_tokens == 123
            assert link.llm_cost_usd == 0.00045
            assert link.llm_cost_currency == "USD"
            assert link.llm_usage_is_estimated is False
            assert link.llm_cost_is_estimated is True

    def test_llm_backend_used_populated_after_summarization(self, state):
        """link.llm_backend_used must be set to the backend name after Stage 5."""
        cfg = EnrichmentConfig(
            crossref=CrossrefConfig(enabled=False),
            summarization=SummarizationConfig(enabled=True, backends=["extractive"]),
            url_unshorten=UrlUnshortenConfig(enabled=False),
        )
        pipeline = EnrichmentPipeline(config=cfg, cache=state)

        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", return_value="https://example.com/p"),
            patch("scholarposter.enrichment.pipeline.detect_content_type", return_value="text/html"),
            patch("scholarposter.enrichment.media.httpx.Client",
                  return_value=_mock_html_client("<html></html>")),
            patch("scholarposter.enrichment.pipeline.extract_og_tags", return_value={
                "title": None, "description": None, "image": None}),
            patch("scholarposter.enrichment.pipeline.extract_body_text", return_value="Full body text here."),
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=[]),
            patch("scholarposter.enrichment.pipeline.summarize",
                  return_value=("A summary.", "extractive", None)),
        ):
            post = make_post(urls=["https://example.com/p"])
            result = pipeline.enrich(post)
            link = result.links[0]
            assert link.llm_backend_used == "extractive"

    def test_llm_backend_used_none_when_summarization_disabled(self, config, state):
        """link.llm_backend_used stays None when summarization is disabled."""
        pipeline = EnrichmentPipeline(config=config, cache=state)

        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", return_value="https://example.com/p"),
            patch("scholarposter.enrichment.pipeline.detect_content_type", return_value="text/html"),
            patch("scholarposter.enrichment.media.httpx.Client",
                  return_value=_mock_html_client("<html></html>")),
            patch("scholarposter.enrichment.pipeline.extract_og_tags", return_value={
                "title": None, "description": None, "image": None}),
            patch("scholarposter.enrichment.pipeline.extract_body_text", return_value="body"),
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=[]),
        ):
            post = make_post(urls=["https://example.com/p"])
            result = pipeline.enrich(post)
            assert result.links[0].llm_backend_used is None

    def test_enrichment_path_default_empty_on_new_link(self):
        """LinkEnrichment.enrichment_path is [] by default."""
        link = LinkEnrichment(original_url="https://example.com")
        assert link.enrichment_path == []


class TestHttpErrorGuard:
    """Discriminating: HTTP 4xx/5xx response bodies must not leak into description or summary."""

    def _mock_error_client(self, status_code: int, body: str = "403 Forbidden"):
        return _mock_html_client(body, status=status_code)

    def test_403_response_body_not_stored_as_description(self, config, state):
        """Discriminating: OLD stores 403 body as og_description; NEW skips enrichment on HTTP error."""
        pipeline = EnrichmentPipeline(config=config, cache=state)
        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", side_effect=lambda u, **kw: u),
            patch("scholarposter.enrichment.pipeline.detect_content_type", return_value="text/html"),
            patch("scholarposter.enrichment.media.httpx.Client",
                  return_value=self._mock_error_client(403, "<p>403 Forbidden</p>")),
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=[]),
        ):
            post = make_post(urls=["https://restricted.example.com/paper"])
            result = pipeline.enrich(post)
        link = result.links[0]
        assert link.description is None or "403" not in (link.description or "")
        assert link.body_text is None or "403" not in (link.body_text or "")

    def test_500_response_body_not_stored(self, config, state):
        """HTTP 500 error body must not be used as page content."""
        pipeline = EnrichmentPipeline(config=config, cache=state)
        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", side_effect=lambda u, **kw: u),
            patch("scholarposter.enrichment.pipeline.detect_content_type", return_value="text/html"),
            patch("scholarposter.enrichment.media.httpx.Client",
                  return_value=self._mock_error_client(500, "<p>Internal Server Error</p>")),
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=[]),
        ):
            post = make_post(urls=["https://example.com/paper"])
            result = pipeline.enrich(post)
        link = result.links[0]
        assert link.description is None or "Internal Server Error" not in (link.description or "")
        assert link.body_text is None or "Internal Server Error" not in (link.body_text or "")


def _serve(handler):
    real = httpx.Client
    return patch(
        "scholarposter.enrichment.media.httpx.Client",
        side_effect=lambda **kw: real(transport=httpx.MockTransport(handler), **kw),
    )


class TestBoundedFetch:
    def test_slow_stream_aborts_at_deadline(self):
        """A drip that outlasts the total deadline stops; later chunks are never read."""
        from scholarposter.enrichment.media import download_media

        reads = []

        def body():
            for i in range(10):
                reads.append(i)
                yield b"x"

        def clock():
            # monotonic: 0 until chunk 2 has been read, then past the 30 s deadline
            return 100.0 if len(reads) >= 2 else 0.0

        handler = lambda request: httpx.Response(200, content=body())  # noqa: E731
        with _serve(handler), patch("time.monotonic", side_effect=clock):
            assert download_media("https://example.com/slow", timeout=30) is None
        assert reads == [0, 1]

    def test_non_html_get_body_not_extracted(self, config, state):
        """An image/png GET must not reach extract_body_text."""
        pipeline = EnrichmentPipeline(config=config, cache=state)
        with (
            patch("scholarposter.enrichment.pipeline.unshorten_url", side_effect=lambda u, **kw: u),
            patch("scholarposter.enrichment.pipeline.detect_content_type", return_value="text/html"),
            patch("scholarposter.enrichment.media.httpx.Client",
                  return_value=_mock_html_client("PNGDATA", content_type="image/png")),
            patch("scholarposter.enrichment.pipeline.extract_og_tags", return_value={}),
            patch("scholarposter.enrichment.pipeline.extract_body_text", return_value="x") as mock_body,
            patch("scholarposter.enrichment.pipeline.detect_dois", return_value=[]),
        ):
            pipeline.enrich(make_post(urls=["https://example.com/pic"]))
        mock_body.assert_not_called()


_CTX_DATA = {"title": "Ctx Paper", "abstract": "Abstract.", "authors": []}


def _plain_page_patches():
    """Patches that make a plain https://example.com link fetch nothing over the network."""
    return (
        patch("scholarposter.enrichment.pipeline.unshorten_url", side_effect=lambda u, **kw: u),
        patch("scholarposter.enrichment.pipeline.detect_content_type", return_value="text/html"),
        patch("scholarposter.enrichment.media.httpx.Client", return_value=_mock_html_client("<html></html>")),
        patch("scholarposter.enrichment.pipeline.extract_og_tags", return_value={}),
        patch("scholarposter.enrichment.pipeline.extract_body_text", return_value=None),
    )


class TestContextDoi:
    def test_context_doi_single_link(self, config, state):
        """The DOI in the post text tags a lone link, never several links."""
        pipeline = EnrichmentPipeline(config=config, cache=state)
        text = "New paper 10.1000/ctx is out"
        p = _plain_page_patches()
        with p[0], p[1], p[2], p[3], p[4], patch(
            "scholarposter.enrichment.pipeline.lookup_doi", return_value=_CTX_DATA
        ):
            many = pipeline.enrich(make_post(
                urls=[f"https://example.com/{i}" for i in range(3)], text=text))
            one = pipeline.enrich(make_post(urls=["https://example.com/0"], text=text))
        assert [link.doi for link in many.links] == [None, None, None]
        assert one.links[0].doi == "10.1000/ctx"

    def test_failed_lookup_cached(self, config, state):
        """A 404 (lookup_doi returns None) is cached; a transient error is not."""
        pipeline = EnrichmentPipeline(config=config, cache=state)
        post = make_post(urls=["https://doi.org/10.1000/gone"])
        p = _plain_page_patches()
        with p[0], p[1], p[2], p[3], p[4], patch(
            "scholarposter.enrichment.pipeline.lookup_doi", return_value=None
        ) as lookup:
            pipeline.enrich(post)
            pipeline.enrich(post)
        assert lookup.call_count == 1
        assert state.cache_get("doi:10.1000/gone") == {"missing": True}

        post = make_post(urls=["https://doi.org/10.1000/flaky"])
        with p[0], p[1], p[2], p[3], p[4], patch(
            "scholarposter.enrichment.pipeline.lookup_doi", side_effect=httpx.ConnectError("down")
        ) as lookup:
            pipeline.enrich(post)
            pipeline.enrich(post)
        assert lookup.call_count == 2
