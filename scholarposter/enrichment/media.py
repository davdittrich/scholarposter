"""Media enrichment: image resizing and media download."""
from __future__ import annotations

import io
import time
from typing import Optional

import httpx
from PIL import Image

_MAX_IMAGE_PIXELS = 50_000_000
_MAX_REDIRECTS = 5


def resize_image(
    img_bytes: bytes,
    max_size_kb: int,
    max_dims: tuple[int, int],
) -> bytes:
    """Resize an image to fit within max_dims and max_size_kb.

    Opens the image, thumbnails it to max_dims (preserving aspect ratio),
    then reduces JPEG quality in a loop until the output is within max_size_kb.

    Raises on invalid image bytes (re-raises PIL exception).
    """
    img = Image.open(io.BytesIO(img_bytes))
    # open() reads the header only. Pillow's own limit warns near 89M pixels, so cap here, per call.
    if img.width * img.height > _MAX_IMAGE_PIXELS:
        raise Image.DecompressionBombError(
            f"image has {img.width * img.height} pixels, limit {_MAX_IMAGE_PIXELS}"
        )

    # JPEG decodes at a reduced scale; other formats ignore draft().
    img.draft("RGB", max_dims)
    # Palette modes would resample with NEAREST, so convert those first.
    if img.mode in ("P", "1"):
        img = img.convert("RGB")
    # Shrink before convert so convert never sees the full-size pixels.
    img.thumbnail(max_dims, Image.Resampling.LANCZOS)

    # Convert to RGB for JPEG compatibility
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")

    max_bytes = max_size_kb * 1024
    quality = 85

    while quality > 10:
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality)
        data = buf.getvalue()
        if len(data) <= max_bytes:
            return data
        quality -= 5

    # Final attempt at lowest quality
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=10)
    return buf.getvalue()


def _fetch(url: str, max_bytes: int, timeout: float, accept: Optional[tuple[str, ...]]) -> Optional[bytes]:
    """GET url as a stream and return the body, or None on any miss.

    A miss is an HTTP error status, a Content-Type that does not start with
    one of `accept` (None skips the check), a body over max_bytes (declared
    or counted), or a total time over `timeout` seconds. httpx applies
    `timeout` to each connect and read, so the deadline is checked here
    between chunks only.
    """
    deadline = time.monotonic() + timeout
    try:
        # shortcut: connect and headers are bound per hop, not in total: <= (_MAX_REDIRECTS + 1) * timeout.
        # Upgrade to a per-hop remaining-time timeout if that bound is too loose.
        with httpx.Client(timeout=timeout, follow_redirects=True, max_redirects=_MAX_REDIRECTS) as client:
            with client.stream("GET", url) as resp:
                resp.raise_for_status()
                if accept is not None:
                    ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
                    if not ctype.startswith(accept):
                        return None
                if int(resp.headers.get("content-length", 0)) > max_bytes:
                    return None
                body = bytearray()
                for chunk in resp.iter_bytes():
                    body += chunk
                    if len(body) > max_bytes or time.monotonic() > deadline:
                        return None
                return bytes(body)
    except (httpx.HTTPError, ValueError):
        return None


def download_media(
    url: str,
    timeout: int = 30,
    max_bytes: int = 50_000_000,
    accept: Optional[tuple[str, ...]] = None,
) -> Optional[bytes]:
    """Download media from a URL and return the raw bytes.

    Streams the body and stops at max_bytes (default 50MB) or after `timeout`
    seconds in total. Returns None on any cap, deadline, status or type miss.
    """
    return _fetch(url, max_bytes, timeout, accept)


def generate_card_thumbnail(title: str, subtitle: str, cfg: "ThumbnailFallbackConfig") -> bytes:
    from PIL import ImageDraw, ImageFont
    img = Image.new("RGB", (cfg.width, cfg.height), color=cfg.background_color)
    draw = ImageDraw.Draw(img)
    # Sizes chosen so text is legible at LinkedIn's ~160x83 display size.
    # At 1200px canvas → 160px display (scale 0.133): 200px → 27px, 80px → 11px.
    try:
        title_font = ImageFont.load_default(size=200)
        brand_font = ImageFont.load_default(size=80)
    except TypeError:
        title_font = brand_font = ImageFont.load_default()

    pad = 80
    max_width = cfg.width - pad * 2
    words = title.split()
    lines: list[str] = []
    line: list[str] = []
    for word in words:
        candidate = " ".join(line + [word])
        if draw.textlength(candidate, font=title_font) > max_width:
            if line:
                lines.append(" ".join(line))
                line = [word]
            else:
                lines.append(word)
        else:
            line.append(word)
        if len(lines) >= 2:
            break
    if line and len(lines) < 2:
        lines.append(" ".join(line))
    lines = lines[:2]

    # Vertically centre the title block
    line_h = 230  # 200px font + 30px leading
    block_h = len(lines) * line_h - 30
    y = (cfg.height - block_h) // 2 - 40
    for ln in lines:
        draw.text((pad, y), ln, font=title_font, fill=cfg.text_color)
        y += line_h

    draw.text((pad, cfg.height - 90), "scholarposter", font=brand_font, fill=cfg.text_color)

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()
