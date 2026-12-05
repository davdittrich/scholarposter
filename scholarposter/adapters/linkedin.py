"""LinkedIn adapter for scholarposter using the Community Management API."""
from __future__ import annotations

import re
from typing import Any, Optional
from urllib.parse import urlparse

import httpx
from loguru import logger

from scholarposter.adapters.base import BaseAdapter
from scholarposter.config import MediaConfig
from scholarposter.enrichment.media import download_media, generate_card_thumbnail
from scholarposter.models import PostResult, PostStatus, UnifiedPost

_API_BASE = "https://api.linkedin.com"
_LI_VERSION = "202603"
_LI_MAX_CHARS = 3000
# LinkedIn parses commentary as "little text"; an unescaped one of these cuts the post body there. `#` stays plain so hashtags link.
_LITTLE_TEXT_RESERVED = re.compile(r"[|{}@\[\]()<>\\*_~]")


class LinkedInAdapter(BaseAdapter):
    def __init__(
        self,
        access_token: str,
        owner_urn: str,
        media_config: Optional[MediaConfig] = None,
        enrichment_cfg: Optional["EnrichmentConfig"] = None,
    ):
        self._token = access_token
        self._owner = owner_urn
        self._media_cfg: MediaConfig = media_config or MediaConfig()
        from scholarposter.config import EnrichmentConfig as _EC
        self._enrichment_cfg = enrichment_cfg or _EC()

    @property
    def platform_name(self) -> str:
        return "linkedin"

    @property
    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
            "LinkedIn-Version": _LI_VERSION,
            "X-Restli-Protocol-Version": "2.0.0",
        }

    def post(self, unified_post: UnifiedPost, dry_run: bool = False) -> PostResult:
        """Post to LinkedIn using the Community Management API."""
        if dry_run:
            return PostResult(platform=self.platform_name, status=PostStatus.POSTED)

        # Upload images if present (gated on media.enabled)
        image_urn: Optional[str] = None
        if unified_post.media and self._media_cfg.enabled:
            att = unified_post.media[0]  # LinkedIn supports 1 image per post in text posts
            try:
                img_bytes = download_media(att.url)
                if img_bytes:
                    image_urn = self._upload_image(img_bytes)
            except Exception as e:
                if expired := self._upload_401(e):
                    return expired
                logger.warning(f"LinkedIn image upload failed: {e}")

        # LinkedIn requires an article thumbnail: without one the post goes out text-only.
        article_thumbnail_urn: Optional[str] = None
        if not image_urn and unified_post.links and self._media_cfg.enabled:
            _best = max(unified_post.links, key=lambda item: item.enrichment_rank)
            if self._enrichment_cfg.thumbnail_fallback.enabled and not _best.thumbnail_bytes:
                try:
                    _subtitle = urlparse(_best.resolved_url or _best.original_url).netloc
                    _best = _best.model_copy(update={
                        "thumbnail_bytes": generate_card_thumbnail(
                            _best.card_title or "", _subtitle, self._enrichment_cfg.thumbnail_fallback
                        )
                    })
                except Exception:
                    logger.warning("Thumbnail fallback generation failed; posting text-only")
            if _best.thumbnail_bytes:
                try:
                    article_thumbnail_urn = self._upload_image(_best.thumbnail_bytes)
                except (httpx.HTTPError, ValueError) as e:
                    if expired := self._upload_401(e):
                        return expired
                    return PostResult(
                        platform=self.platform_name,
                        status=PostStatus.FAILED,
                        error=f"LinkedIn article thumbnail upload failed: {e}",
                    )

        # Build post payload
        payload = self._build_payload(unified_post, image_urn, article_thumbnail_urn)

        try:
            with httpx.Client(timeout=30) as client:
                resp = client.post(
                    f"{_API_BASE}/rest/posts",
                    headers=self._headers,
                    json=payload,
                )
        except httpx.RequestError as e:
            # Only a failed connect proves nothing was posted; a read timeout may follow a created post.
            return PostResult(
                platform=self.platform_name,
                status=PostStatus.FAILED,
                error=str(e),
                retryable=isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout)),
            )
        except Exception as e:
            return PostResult(
                platform=self.platform_name,
                status=PostStatus.FAILED,
                error=str(e),
            )

        if resp.status_code == 401:
            return self._auth_expired_result()
        if resp.status_code not in (200, 201):
            return PostResult(
                platform=self.platform_name,
                status=PostStatus.FAILED,
                error=f"HTTP {resp.status_code}: {resp.text[:200]}",
                retryable=resp.status_code == 429,
            )

        post_id = resp.headers.get("x-restli-id", "")
        post_url = f"https://www.linkedin.com/feed/update/{post_id}" if post_id else None
        return PostResult(
            platform=self.platform_name,
            status=PostStatus.POSTED,
            post_url=post_url,
        )

    def _auth_expired_result(self) -> PostResult:
        return PostResult(
            platform=self.platform_name,
            status=PostStatus.SKIPPED,
            error="LinkedIn token rejected (HTTP 401). Run: scholarposter auth linkedin",
            auth_expired=True,
        )

    def _upload_401(self, e: Exception) -> Optional[PostResult]:
        """The auth-expired result when an upload step failed with HTTP 401, else None."""
        if isinstance(e, httpx.HTTPStatusError) and e.response.status_code == 401:
            return self._auth_expired_result()
        return None

    def _upload_image(self, img_bytes: bytes) -> Optional[str]:
        """Register and upload an image, return the image URN."""
        with httpx.Client(timeout=30) as client:
            # Step 1: Initialize upload
            init_resp = client.post(
                f"{_API_BASE}/rest/images?action=initializeUpload",
                headers=self._headers,
                json={"initializeUploadRequest": {"owner": self._owner}},
            )
            init_resp.raise_for_status()
            data = init_resp.json()["value"]
            upload_url = data["uploadUrl"]
            image_urn = data["image"]

            # Validate upload URL domain before sending Bearer token
            parsed = urlparse(upload_url)
            if not parsed.hostname or not parsed.hostname.endswith(('.linkedin.com', '.licdn.com')):
                raise ValueError(f"Unexpected upload domain: {parsed.hostname}")

            # Step 2: Upload binary
            upload_headers = {
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/octet-stream",
            }
            put_resp = client.put(upload_url, headers=upload_headers, content=img_bytes)
            put_resp.raise_for_status()

        return image_urn

    def _build_payload(
        self,
        post: UnifiedPost,
        image_urn: Optional[str],
        article_thumbnail_urn: Optional[str] = None,
    ) -> dict[str, Any]:
        """Build the LinkedIn Community Management API post payload."""
        # Escape first, then cut: the limit counts the escaped text. An odd run of trailing backslashes is a cut escape.
        text = _LITTLE_TEXT_RESERVED.sub(r"\\\g<0>", post.text)
        if len(text) > _LI_MAX_CHARS:
            text = text[:_LI_MAX_CHARS - 1]
            if (len(text) - len(text.rstrip("\\"))) % 2:
                text = text[:-1]
            text += "…"
        payload: dict[str, Any] = {
            "author": self._owner,
            "commentary": text,
            "visibility": "PUBLIC",
            "distribution": {
                "feedDistribution": "MAIN_FEED",
                "targetEntities": [],
                "thirdPartyDistributionChannels": [],
            },
            "lifecycleState": "PUBLISHED",
            "isReshareDisabledByAuthor": False,
        }

        if image_urn:
            payload["content"] = {
                "media": {
                    "altText": post.media[0].alt_text or "",
                    "id": image_urn,
                }
            }
        elif post.links and article_thumbnail_urn:
            link = max(post.links, key=lambda item: item.enrichment_rank)
            url = link.resolved_url or link.original_url
            article: dict[str, Any] = {"source": url}
            card_title = link.card_title
            card_desc = link.card_description
            article["title"] = card_title or urlparse(url).netloc
            if card_desc:
                article["description"] = card_desc
            article["thumbnail"] = article_thumbnail_urn
            payload["content"] = {"article": article}

        return payload
