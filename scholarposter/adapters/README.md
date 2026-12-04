# adapters

## Overview
Platform adapters that publish a `UnifiedPost` to one target network and return a `PostResult`. Each adapter subclasses the `BaseAdapter` ABC.

## Interface
- [base.py:BaseAdapter] - abstract `platform_name` property and `post(unified_post, dry_run=False) -> PostResult`.
- [bluesky.py:BlueskyAdapter] - `__init__(client, hashtag_rules=None, media_config=None, include_source_link=True)`; `platform_name == "bluesky"`; `post()` threads chunks; private `_build_image_embed`, `_build_link_embed`. `post()` first applies `apply_hashtag_rules` to the text [bluesky.py:BlueskyAdapter.post].
- [bluesky.py:chunk_text], [bluesky.py:parse_mentions], [bluesky.py:parse_urls], [bluesky.py:parse_tags] - text splitting and byte-indexed facet parsing.
- [bluesky.py:MAX_GRAPHEMES] = 300.
- [linkedin.py:LinkedInAdapter] - `__init__(access_token, owner_urn, media_config=None, enrichment_cfg=None)`; `platform_name == "linkedin"`; `post()`; private `_upload_image`, `_build_payload`, `_headers`.
- [linkedin.py:_LI_VERSION] = `"202603"`, [linkedin.py:_LI_MAX_CHARS] = 3000.

## Invariants
- `dry_run=True` returns a `PostResult` with status `PostStatus.POSTED` before any network call [bluesky.py:BlueskyAdapter.post] [linkedin.py:LinkedInAdapter.post].
- Bluesky: chunks hold at most `MAX_GRAPHEMES` graphemes. `chunk_text` reserves 6 graphemes for the thread suffix and splits on spaces. It cuts inside a word when one word exceeds the limit (force-added, then sliced) or when the suffix does not fit (100 or more chunks: " 100/100" is 8 graphemes) [bluesky.py:chunk_text].
- Bluesky: facet offsets are UTF-8 byte offsets (the regexes are `bytes` patterns) [bluesky.py:_MENTION_RE].
- Bluesky: at most 10 mentions per chunk resolve to facets; an unresolvable mention stays plain text; a 0.2 s sleep follows every resolve attempt [bluesky.py:_build_facets].
- Bluesky: brand symbol and source symbol attach to the last chunk only when they fit in `MAX_GRAPHEMES` [bluesky.py:_append_brand]. The brand symbol links to `_BRAND_URL`; the source symbol links to `unified_post.source_url` and exists only when `include_source_link` is true [bluesky.py:BlueskyAdapter.post].
- Bluesky: if a chunk fails after earlier chunks posted, the adapter deletes the posted chunks and returns `PostStatus.FAILED`. Failed deletions go into the error text [bluesky.py:_delete_bluesky_post]. The rollback `try` covers only `create_record`; an exception from `_build_facets` or the embed builders propagates to the caller [bluesky.py:BlueskyAdapter.post].
- LinkedIn: a post with links and no image fails fast when `media.enabled` is false or no thumbnail bytes exist. It first tries `generate_card_thumbnail` if `thumbnail_fallback.enabled` [linkedin.py:LinkedInAdapter.post].
- Bluesky: link cards come from `_select_best_link`. When chunk 0 carries an image, the best link is promoted to the next chunk. `_build_link_embed` returns `None` when `media.enabled` is false [bluesky.py:_select_best_link] [bluesky.py:BlueskyAdapter._build_link_embed].
- LinkedIn: a failed article-thumbnail upload (`httpx.HTTPError` or `ValueError`) returns `FAILED` with `retryable` unset. A failed first-image upload only logs a warning and the post continues [linkedin.py:LinkedInAdapter.post].
- LinkedIn: the upload URL host must end in `.linkedin.com` or `.licdn.com` before the bearer token goes out; otherwise `ValueError` [linkedin.py:LinkedInAdapter._upload_image].
- LinkedIn: commentary text longer than `_LI_MAX_CHARS` is cut and ends with `…` [linkedin.py:LinkedInAdapter._build_payload].
- LinkedIn: `retryable=True` is set for `httpx.RequestError` and HTTP 429, 500, 502, 503 [linkedin.py:LinkedInAdapter.post].

## Side Effects
- Bluesky: `com.atproto.repo.create_record`, `delete_record` (rollback), `upload_blob`, and `identity.resolve_handle` calls via the injected client [bluesky.py].
- Bluesky: image download through `download_media` and resize through `resize_image` [bluesky.py].
- LinkedIn: image download through `download_media`; `generate_card_thumbnail` renders a fallback card thumbnail. LinkedIn never calls `resize_image` [linkedin.py].
- LinkedIn: HTTPS calls to `https://api.linkedin.com` (`/rest/posts`, `/rest/images?action=initializeUpload`) and a PUT to the returned upload URL [linkedin.py].

## Verification
- Run: `source .venv/bin/activate && pytest`
