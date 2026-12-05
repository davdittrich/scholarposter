# enrichment

## Overview
Turns the URLs in a `UnifiedPost` into `LinkEnrichment` objects: unshortening, content-type detection, HTML or PDF extraction, DOI lookup through Crossref, and summarization with a backend fallback chain.

## Interface
- [pipeline.py:EnrichmentPipeline] - `__init__(config: EnrichmentConfig, cache: StateManager)`; `enrich(post) -> UnifiedPost` (returns a copy with `links` set). Entry point for callers.
- [url.py:unshorten_url], [url.py:detect_content_type], [url.py:classify_link_type] - `classify_link_type` returns `"file"` or `"webpage"`.
- [html.py:extract_og_tags], [html.py:extract_body_text] - OG metadata and trafilatura text as Markdown (headings keep their `#` markers).
- [pdf.py:extract_pdf_metadata], [pdf.py:extract_pdf_text] - PyMuPDF metadata; `extract_pdf_text` reads all pages unless `max_pages` is set.
- [doi.py:detect_dois], [doi.py:lookup_doi] - `lookup_doi(doi, etiquette_email="", timeout=5) -> Optional[dict]` with keys title, abstract, authors and, only when `issued` or `published-print` has a year, year [doi.py:lookup_doi].
- [media.py:resize_image], [media.py:convert_to_jpeg], [media.py:download_media], [media.py:generate_card_thumbnail].
- [summarizer.py:summarize] - `(text, backends, max_chars, prompt, config, down=None) -> (text | None, backend_name | None, AgyUsage | None)`. `down` is a `set[str]` the caller owns; `EnrichmentPipeline` holds one as `self._down` for its lifetime.
- [summarizer.py:summarize_lemonade], [summarizer.py:summarize_ollama], [summarizer.py:summarize_extractive]. The agy backend is [../agy_client.py:summarize_via_agy].

## Invariants
- Stage order in `_enrich_url`: 1 unshorten, 2 content type, 2.5 progressive PDF pre-check, 3 HTML or PDF, 3.5 DOI from URL, 4 Crossref, 5 summarize. Stage names go into `enrichment_path`, with gaps: stage 2 appends none; stage 1 appends only when `url_unshorten.enabled`; `stage_4_crossref` appends whenever `link.doi` is set after the lookup, even if Crossref returned nothing [pipeline.py:EnrichmentPipeline._enrich_url].
- Stage 2.5 runs only for PDF links with `crossref.enabled`; it skips the PDF download and records `stage_2.5_skip` only if a DOI is detected in the URL, Crossref returns a non-empty result, `progressive.enabled` is set and `len(crossref_abstract) >= _PROGRESSIVE_MIN_ABSTRACT_CHARS` (20) [pipeline.py:EnrichmentPipeline._stage_25_progressive_precheck].
- Stage 4 is skipped when `stage_2.5_crossref` is already in the path [pipeline.py:EnrichmentPipeline._enrich_url].
- Summarization input is `body_text`, else `crossref_abstract` [pipeline.py:EnrichmentPipeline._enrich_url].
- HTML larger than `_MAX_HTML_BYTES` (50,000,000) is truncated; HTTP status >= 400 skips the page [pipeline.py:EnrichmentPipeline._enrich_html].
- Backend order is the `backends` list; the first non-empty result wins and `[]` returns `(None, None, None)` [summarizer.py:summarize].
- Summarizer input has no global cut. `_summarize_long` splits a text over the per-call budget with `_split` (Markdown headings, paragraphs, sentence ends, then bytes), summarizes each chunk with `_CHUNK_PROMPT`, reduces the joined summaries in rounds until they fit, and makes one last call with the user prompt. The budget is `ctx - prompt_bytes` for Lemonade and Ollama (the longest prompt sent) and `_MAX_CHUNK_BYTES` (1,000,000) for `agy`; `max_bytes <= 0` raises `BackendDown`. A failed call or a reduce round that does not shrink fails the backend for that link; a timeout in a multi-chunk run does the same without marking the backend down. `extractive` gets the first `_MAX_CHUNK_BYTES` bytes. Output is cut to `max_chars` [summarizer.py:summarize] [summarizer.py:_summarize_long].
- `summarize_extractive` uses KL (sumy) only to reduce documents over 150 sentences; the final pass is LSA [summarizer.py:summarize_extractive].
- `summarize_extractive` returns `""` for fewer than `_MIN_SENTENCES` (3) sentences [summarizer.py:summarize_extractive].
- `lookup_doi`, `summarize_lemonade`, `summarize_ollama`, `download_media` and `unshorten_url` return `None` or the original URL on error instead of raising (a failed Lemonade, Ollama or `agy` call and missing nltk data for the extractive backend each log `Summarizer: <backend> failed: <reason>` at WARNING through `_fail`), with limits: `summarize_lemonade` and `summarize_ollama` raise `BackendDown` for any `httpx.TransportError` (`timeout=True` for a timeout), and `summarize_via_agy` raises it for a missing CLI or a timeout. `summarize` catches it, logs the reason once, adds the backend to `down` and skips that backend for the rest of the run; `extractive` is never skipped. Further limits: `unshorten_url` catches only `TimeoutException`, `HTTPError` and `TransportError`, so e.g. `httpx.InvalidURL` raises and `_enrich_url` returns the link at once. `summarize` does not wrap `summarize_extractive`; a sumy parser error propagates to the Stage 5 `except` in the pipeline. `resize_image` and `convert_to_jpeg` raise on bad image bytes [doi.py] [summarizer.py] [media.py] [url.py].
- `download_media` and `_enrich_html` share one streamed fetch, `_fetch`: one GET, no HEAD. It returns `None` on an HTTP error status, on a `Content-Type` outside the caller's accept list, on a declared or counted body over `max_bytes`, and when the total time passes `timeout`. It stops reading at the first miss, so memory stays near `max_bytes` even for an endless body. `max_bytes` is 50,000,000 by default; `_enrich_html` uses `_MAX_HTML_BYTES` (50,000,000) and `_enrich_pdf` uses `_MAX_PDF_BYTES` (500,000,000). `timeout` is also the total deadline, checked between chunks; a single read that blocks stays bound by the httpx per-read `timeout`. Accept lists: HTML `text/html` and `application/xhtml+xml`; PDF `application/pdf` and `application/octet-stream`; thumbnails `image/*`. A missing `Content-Type` counts as a miss when a list is set. `_enrich_html` decodes the body as UTF-8 and ignores the declared charset [media.py:_fetch] [media.py:download_media] [pipeline.py:EnrichmentPipeline._enrich_html] [pipeline.py:EnrichmentPipeline._enrich_pdf].
- `resize_image` calls `Image.draft` (JPEG decodes at reduced scale) and `thumbnail` before it converts to RGB. Palette modes convert first. Pillow's default `MAX_IMAGE_PIXELS` stays: an oversized image raises `DecompressionBombError` from `Image.open` [media.py:resize_image]. `unshorten_url` falls back to a streamed GET on HTTP 405 and never reads the body [url.py:unshorten_url].
- `classify_link_type` returns `"file"` for a MIME type in `_FILE_MIME_ALLOWLIST` (or any `application/vnd.openxmlformats-officedocument.*`), else for a URL extension in `_FILE_EXTENSIONS` (.pdf .doc .docx .ppt .pptx .xls .xlsx); otherwise `"webpage"` [url.py].
- Stage 5 sets `llm_backend_used` with the summary. When the backend returns usage (agy), it also sets `llm_tokens`, `llm_cost_usd`, `llm_usage_is_estimated`, `llm_cost_currency`, `llm_cost_is_estimated` [pipeline.py:EnrichmentPipeline._enrich_url].
- `unshorten_url` does no private-IP filtering (stated in its docstring) [url.py:unshorten_url].
- A stage failure is logged and the pipeline continues, except a failed unshorten, which returns the link at once [pipeline.py:EnrichmentPipeline._enrich_url].

## Side Effects
- HTTP: HEAD/GET to link targets, `https://api.crossref.org/works/{doi}`, Lemonade (`/v1/chat/completions`, `/v1/models`) and Ollama (`/api/generate`) hosts [url.py] [doi.py] [summarizer.py] [pipeline.py].
- Runs the `lemonade` CLI (`list --downloaded`, `load <model> --ctx-size <n>`) through `subprocess.run` and polls `/v1/models` [summarizer.py:_get_downloaded_models] [summarizer.py:_load_lemonade_model].
- `_enrich_html` downloads the `og:image` URL with `download_media(timeout=10, accept=("image/",))` and sets `thumbnail_url` and `thumbnail_bytes` [pipeline.py:EnrichmentPipeline._enrich_html]. `_enrich_pdf` calls `download_media(timeout=30, max_bytes=_MAX_PDF_BYTES, accept=_PDF_TYPES)` and `extract_pdf_text` with no page limit [pipeline.py:EnrichmentPipeline._enrich_pdf].
- Module-global `_cached_lemonade_model` is set on the first successful model discovery or load and never reset in the process; a failed load leaves it unset [summarizer.py:_ensure_lemonade_model].
- Reads and writes the DOI cache with key `doi:{doi}` (written with `ttl_days=crossref.cache_ttl_days`) through [../state.py:StateManager.cache_get] and `cache_set` [pipeline.py].
- The agy path runs the `agy` CLI [../agy_client.py:summarize_via_agy].

## Verification
- Run: `source .venv/bin/activate && pytest`
