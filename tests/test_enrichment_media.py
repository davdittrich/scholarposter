"""Tests for enrichment/media.py - image resize, convert, download."""
from __future__ import annotations

import io
from unittest.mock import MagicMock, patch

import httpx
import pytest
from PIL import Image

from scholarposter.enrichment.media import (
    resize_image,
    download_media,
)


def make_jpeg_bytes(width: int = 100, height: int = 100, quality: int = 85) -> bytes:
    """Create a minimal JPEG image in memory."""
    img = Image.new("RGB", (width, height), color=(0, 128, 255))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def make_png_bytes(width: int = 100, height: int = 100) -> bytes:
    """Create a minimal PNG image in memory."""
    img = Image.new("RGB", (width, height), color=(128, 0, 128))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class TestResizeImage:
    def test_returns_bytes(self) -> None:
        img_bytes = make_jpeg_bytes()
        result = resize_image(img_bytes, max_size_kb=100, max_dims=(512, 512))
        assert isinstance(result, bytes)
        assert len(result) > 0

    def test_output_within_max_size_kb(self) -> None:
        img_bytes = make_jpeg_bytes(800, 800, quality=95)
        result = resize_image(img_bytes, max_size_kb=10, max_dims=(512, 512))
        assert len(result) <= 10 * 1024

    def test_small_image_unchanged_size(self) -> None:
        img_bytes = make_jpeg_bytes(50, 50, quality=50)
        result = resize_image(img_bytes, max_size_kb=100, max_dims=(512, 512))
        img = Image.open(io.BytesIO(result))
        assert img.format == "JPEG"

    def test_resizes_dimensions_if_too_large(self) -> None:
        img_bytes = make_jpeg_bytes(1000, 1000)
        result = resize_image(img_bytes, max_size_kb=500, max_dims=(200, 200))
        img = Image.open(io.BytesIO(result))
        assert img.width <= 200
        assert img.height <= 200

    def test_invalid_bytes_raises(self) -> None:
        with pytest.raises(Exception):
            resize_image(b"not an image", max_size_kb=100, max_dims=(512, 512))


def _serve(handler):
    """Patch media.httpx.Client so every request goes to `handler` (httpx.MockTransport)."""
    real = httpx.Client
    return patch(
        "scholarposter.enrichment.media.httpx.Client",
        side_effect=lambda **kw: real(transport=httpx.MockTransport(handler), **kw),
    )


def _ok(body, **headers):
    return lambda request: httpx.Response(200, headers=headers, content=body)


class TestDownloadMedia:
    def test_returns_bytes_on_success(self) -> None:
        with _serve(_ok(b"media data")):
            result = download_media("https://example.com/image.jpg", timeout=10)
        assert result == b"media data"

    def test_returns_none_on_timeout(self) -> None:
        with patch("scholarposter.enrichment.media.httpx.Client", side_effect=httpx.TimeoutException("timeout")):
            result = download_media("https://example.com/image.jpg", timeout=10)
        assert result is None

    def test_returns_none_on_http_error(self) -> None:
        with patch("scholarposter.enrichment.media.httpx.Client", side_effect=httpx.HTTPError("error")):
            result = download_media("https://example.com/image.jpg", timeout=10)
        assert result is None

    def test_returns_none_on_error_status(self) -> None:
        with _serve(lambda request: httpx.Response(404, content=b"gone")):
            assert download_media("https://example.com/x.jpg") is None

    def test_returns_none_when_content_length_exceeds_max(self) -> None:
        def handler(request):
            assert request.method == "GET"  # no HEAD pre-check
            return httpx.Response(200, headers={"content-length": "999999999"}, content=b"x")

        with _serve(handler):
            assert download_media("https://example.com/huge.pdf", max_bytes=1000) is None

    def test_returns_none_when_body_exceeds_max(self) -> None:
        with _serve(_ok(b"x" * 2000)):
            assert download_media("https://example.com/data", max_bytes=1000) is None

    def test_proceeds_when_no_content_length(self) -> None:
        with _serve(_ok(b"small data")):
            assert download_media("https://example.com/data", max_bytes=50_000_000) == b"small data"

    def test_returns_none_on_content_type_miss(self) -> None:
        with _serve(_ok(b"<html/>", **{"content-type": "text/html; charset=utf-8"})):
            assert download_media("https://example.com/a.jpg", accept=("image/",)) is None
            assert download_media("https://example.com/a", accept=("text/html",)) == b"<html/>"

    def test_missing_content_type_misses_when_accept_set(self) -> None:
        with _serve(_ok(b"data")):
            assert download_media("https://example.com/a.jpg", accept=("image/",)) is None

    def test_download_media_stream_stops_at_cap(self) -> None:
        """No Content-Length: the cap must stop the read, not run after it."""
        consumed = []

        def body():
            for _ in range(1000):
                consumed.append(1)
                yield b"x" * 1000

        with _serve(lambda request: httpx.Response(200, content=body())):
            assert download_media("https://example.com/data", max_bytes=5000) is None
        assert len(consumed) * 1000 <= 5000 + 2 * 1000


class TestFetchRedirects:
    def test_redirect_chain_over_five_hops_returns_none(self) -> None:
        """Six hops exceed max_redirects=5; the old client followed up to 20."""
        def handler(request):
            n = int(request.url.path.strip("/") or 0)
            if n < 6:
                return httpx.Response(302, headers={"location": f"https://example.com/{n + 1}"})
            return httpx.Response(200, content=b"end")

        with _serve(handler):
            assert download_media("https://example.com/0") is None

    def test_redirect_chain_within_limit_returns_body(self) -> None:
        def handler(request):
            n = int(request.url.path.strip("/") or 0)
            if n < 5:
                return httpx.Response(302, headers={"location": f"https://example.com/{n + 1}"})
            return httpx.Response(200, content=b"end")

        with _serve(handler):
            assert download_media("https://example.com/0") == b"end"


def _cmyk_jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("CMYK", (64, 64), (0, 0, 0, 0)).save(buf, format="JPEG")
    return buf.getvalue()


class TestImageBomb:
    def test_image_bomb_refused(self) -> None:
        """64M pixels sits under Pillow's own warn level; our cap must refuse it before decode."""
        buf = io.BytesIO()
        Image.new("1", (8000, 8000)).save(buf, format="PNG")
        real_open = Image.open
        spy = {}

        def spy_open(*a, **kw):
            real = real_open(*a, **kw)
            spy["img"] = MagicMock(wraps=real, width=real.width, height=real.height)
            return spy["img"]

        with patch("scholarposter.enrichment.media.Image.open", side_effect=spy_open):
            with pytest.raises(Image.DecompressionBombError):
                resize_image(buf.getvalue(), max_size_kb=100, max_dims=(10, 10))
        names = [c[0] for c in spy["img"].method_calls]
        assert "load" not in names and "convert" not in names and "thumbnail" not in names

    def test_pixel_cap_boundary(self) -> None:
        """Exactly the cap resizes; one pixel more raises. No global Pillow setting."""
        from scholarposter.enrichment import media

        with patch.object(media, "_MAX_IMAGE_PIXELS", 100 * 100):
            assert resize_image(make_png_bytes(100, 100), 100, (10, 10))
            with pytest.raises(Image.DecompressionBombError):
                resize_image(make_png_bytes(101, 100), 100, (10, 10))
        assert media._MAX_IMAGE_PIXELS == 50_000_000

    def test_draft_and_thumbnail_run_before_convert(self) -> None:
        """convert() must see the reduced image, never the full-size one."""
        real_open = Image.open
        spy = {}

        def spy_open(*a, **kw):
            real = real_open(*a, **kw)
            spy["img"] = MagicMock(wraps=real, width=real.width, height=real.height)
            return spy["img"]

        with patch("scholarposter.enrichment.media.Image.open", side_effect=spy_open):
            resize_image(_cmyk_jpeg(), max_size_kb=100, max_dims=(16, 16))
        names = [c[0] for c in spy["img"].method_calls]
        assert "draft" in names
        assert names.index("draft") < names.index("convert")
        assert names.index("thumbnail") < names.index("convert")


class TestGenerateCardThumbnail:
    """T-49, T-50, T-51: generate_card_thumbnail() returns valid JPEG cards."""

    def _cfg(self):
        from scholarposter.config import ThumbnailFallbackConfig
        return ThumbnailFallbackConfig()

    def test_returns_valid_jpeg_correct_size(self):
        """T-49: generate_card_thumbnail returns valid JPEG at configured size."""
        from io import BytesIO
        from PIL import Image
        from scholarposter.enrichment.media import generate_card_thumbnail
        data = generate_card_thumbnail("Test Title", "example.com", self._cfg())
        img = Image.open(BytesIO(data))
        assert img.format == "JPEG"
        assert img.size == (1200, 627)

    def test_long_title_word_wraps_no_exception(self):
        """T-50: title longer than card width word-wraps; no IndexError or overflow."""
        from scholarposter.enrichment.media import generate_card_thumbnail
        long_title = "A Very Long Title That Should Definitely Exceed The Card Width And Trigger Word Wrapping Behavior"
        data = generate_card_thumbnail(long_title, "example.com", self._cfg())
        assert len(data) > 0

    def test_empty_title_and_subtitle_no_exception(self):
        """T-51: empty title and subtitle complete without exception; valid JPEG."""
        from io import BytesIO
        from PIL import Image
        from scholarposter.enrichment.media import generate_card_thumbnail
        data = generate_card_thumbnail("", "", self._cfg())
        img = Image.open(BytesIO(data))
        assert img.format == "JPEG"
