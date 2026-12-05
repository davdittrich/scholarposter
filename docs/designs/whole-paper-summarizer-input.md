# Whole-paper summarization by chunking, length control and failure handling (part C)

*   **Author:** Dennis Alexis Valin Dittrich
*   **Status:** Draft for approval. The owner decided the open questions on 2026-12-05. Review rounds 1 to 3 are in `review-wpsi/`, `review-wpsi-r2/` and `review-wpsi-r3/`.
*   **Date:** 2026-12-05
*   **Depends on:** `docs/designs/lfm3-agy-summarizer.md` (parts A and B) is merged first. This design corrects its `agy` timeout (30 s to 90 s, as `config.py` sets) and its 50,000-byte statements.

Terms.
*   **Link**: one URL that the pipeline enriches.
*   **Run**: the life of one `EnrichmentPipeline` (the CLI creates one per command).
*   **Chain**: the `backends` list in config order (default Lemonade, Ollama, `agy`, `extractive`).
*   **`agy`**: the cloud CLI (Google Antigravity). `AgyUsage` is its per-call token record.
*   **`ctx`**: `ctx_size` for Lemonade and `num_ctx` for Ollama, in tokens.
*   **Chunk**: one part of the text that fits one model call. **Chunk summary**: the model's summary of one chunk.
*   **Map**: summarize every chunk. **Reduce round**: split the joined chunk summaries and summarize each part again.
*   **`_fail`**: the helper in `summarizer.py` that logs one failure reason. **`_head`**: the helper that cuts text to a byte limit at a character boundary.
*   `max_chars` is the summary limit in characters.

--------------------------------------------------------------------------------

## Overview

Today only the first 50,000 bytes of a text, and the first 20 pages of a PDF, reach the model, so a summary of a paper ignores most of the paper. This design removes that limit for the model backends. The summarizer splits a long text into chunks, summarizes each chunk in detail, joins the chunk summaries and summarizes the join into the final summary. It also cuts an over-long summary at a word boundary, and it skips a down backend for the rest of a run.

There is no measurement phase. The owner does not want a performance study. Tests use fake backends only; no test calls a live model.

## The Problem

*   **The summary sees only the start of a long text.** `summarize()` cuts the text at `_MAX_STDIN_BYTES` (50,000 bytes). `_enrich_pdf` reads 20 pages. Later sections never reach the model.
*   **A model reads only as much as its context holds.** Lemonade and Ollama clamp the input to `ctx * 2 - prompt_bytes` bytes (`_BYTES_PER_TOKEN = 2` is the worst case for math-heavy or non-English text). A larger text cannot go in as one call.
*   **Summaries over `max_chars` are cut in the middle of a word.** `summarize()` ends with `result[:max_chars]`. `summarize_extractive` cuts at `max_chars - 1` and adds `…`, also mid-word. The pipeline then cuts the card description to 150 graphemes (`models.py`, `_CARD_DESC_MAX_CHARS`). For a `max_chars` above 150 that cut can still split a word.
*   **A failed backend is retried for every link.** A hung local server costs its full timeout per link.
*   **HTML loses its headings.** `extract_body_text` asks `trafilatura` for plain text, so a split cannot use headings on web pages.

## Goals

*   No limit on the text length passed to a model backend, within the download caps below: the whole document is summarized.
*   Each model backend (Lemonade, Ollama, `agy`) gets one chunk per call. A chunk fits the backend's context with room for the reply (`agy`: a constant).
*   A summary of more than `max_chars` characters ends at a word boundary, with `…`, and has at most `max_chars` characters. This holds for every backend, `extractive` included.
*   A backend that is down is skipped for the rest of a run. A timeout inside a long document fails that link only (see Risks).
*   Web pages keep their headings, so the split can use them.
*   The docs and the cloud warning say that the whole text goes to `agy` when `agy` runs.
*   Input caps outside the summarizer rise: 50 MB HTML, no PDF page limit, 500 MB PDF download.
*   No new config key.

## Non-Goals

*   A new document converter. `pymupdf4llm` returns Markdown for PDFs and `trafilatura` handles web pages.
*   A model whitelist, a backend registry or a change to the chain order (parts A and B own them).
*   A change of the user's `prompt` or `max_chars` settings. They apply to the final summary only.
*   Streaming a download, a liveness probe, or reusing chunk summaries across backends.

## Design

### Chunked summary

One function owns the method: `_summarize_long(text, call, max_bytes, prompt)`. `call(text, prompt)` is one model call and returns a string or `None`. The `agy` `call` that `summarize()` builds adds each reply's usage to a list that `summarize()` owns. `summarize()` builds `call` for each backend, so Lemonade, Ollama and `agy` share one implementation and `summarize()` stays the only entry point.

1.  **Budget.**
    *   Lemonade and Ollama: `max_bytes = ctx - prompt_bytes`. This is `ctx * _BYTES_PER_TOKEN` minus half of that for the reply, minus the prompt. `_BYTES_PER_TOKEN` is 2. `prompt_bytes` is the UTF-8 length of the longest prompt sent (the user's prompt, or `_CHUNK_PROMPT` plus the reduce hint). The loaded context is assumed equal to the configured one.
    *   `agy`: `max_bytes = _MAX_CHUNK_BYTES`, a constant of 1,000,000 bytes (about 500,000 tokens at the worst case, half of the 1M-token window of the default Gemini model).
    *   If `max_bytes <= 0`, it is a config error: `summarize()` raises `BackendDown` and the backend is skipped for the run.
    *   `_MAX_STDIN_BYTES` and the global cut in `summarize()` are removed.
2.  **One chunk.** A text that fits `max_bytes` goes to `call` with the user's `prompt`, as today.
3.  **Split.** `_split(text, max_bytes)` splits at Markdown headings and merges neighbouring sections up to `max_bytes`. A section over `max_bytes` splits at paragraph breaks, then at sentence ends. A sentence end is `.`, `!` or `?` followed by white space, or `。`, `！` or `？` (no space needed). A piece over `max_bytes` that has no sentence end (a table, base64 text) is cut at the byte limit. The cut encodes the piece once and takes linear time. Sizes are UTF-8 bytes and include the separators. `_split` terminates for every input. A text without headings splits at paragraphs.
4.  **Map.** Each chunk goes to `call` with `_CHUNK_PROMPT`, an internal constant in `summarizer.py`: summarize this part of a document in detail and keep every claim, number, method and result. Calls run one by one.
5.  **Reduce.** The chunk summaries join with blank lines.
    *   If the join fits `max_bytes`, one last call with the user's `prompt` gives the final summary.
    *   If it does not fit, a reduce round starts: `_split` splits the join, each part goes to `call` with `_CHUNK_PROMPT` plus "at most half the length of the input", and the new summaries join. Rounds repeat until the join fits.
    *   A round whose join is not strictly shorter than the previous join stops the loop and fails the backend. Otherwise the loop could not end.
6.  **Failure.** If any call returns `None`, `_summarize_long` returns `None`. The backend gives no summary for this link and the chain continues. The next backend starts at chunk 1; no partial summary is reused.
7.  **`extractive`.** It gets the text cut to `_MAX_CHUNK_BYTES` with `_head`, so `sumy` never parses more than 1 MB. This is a limit for the last-resort backend only. `summarize_extractive` first strips Markdown: heading markers, `**` and `__`, links to their text, and table rows. `sumy` never sees these markers.

### `agy` call

`summarize_via_agy` runs `agy --add-dir <tmpdir> --sandbox --mode plan [--model <model>] --print "" --input-format stream-json --output-format stream-json` with `cwd=tmpdir`. Only the prompt moves: it goes to stdin as one line, `{"event":"user","message":{"content":"<prompt>\n\n<text>"}}`, through `subprocess.run(..., input=line)`. The line holds the paper text, so no log carries it.

*   The reply is a stream of JSON events. The result is the last event with `"event":"result"`. Its `result.status` must be `SUCCESS` and `result.response` must be non-empty; otherwise the call returns `(None, None, reason)` as today.
*   Tokens come from `result.usage.total_tokens`. If that field is missing, the estimate `(len(prompt) + len(response)) // 4` stays and `is_estimated` is true. The `agy` `call` adds each reply's usage to `usage`: `tokens_used` sums, `is_estimated` is true if any call was estimated, and the cost stays `None`.
*   The `_LENGTH_NOTE` strip stays; it removes only a trailing "(N characters)" note, so chunk summaries are unaffected.
*   A missing CLI and a timeout raise `BackendDown` (next section). Every other failure returns the 3-tuple, as today.
*   The cloud WARNING logs once per `summarize()` call, not once per chunk.
*   The call format was tested once against the installed `agy` on 2026-12-05. The plan adds a manual check that records `agy --version` and the output.

### Input changes outside the summarizer

*   `extract_pdf_text(pdf_bytes, max_pages)` takes `Optional[int] = None`. `None` reads all pages (the `min(max_pages, page_count)` line gets an explicit `None` branch). `_enrich_pdf` stops passing `max_pages=20`.
*   `extract_body_text` asks `trafilatura` for `output_format="markdown"`, so headings survive. Its only caller is `pipeline.py` (`_enrich_html`); `body_text` is not written to the CLI dump.
*   `_MAX_HTML_BYTES` rises from 5,000,000 to 50,000,000 bytes.
*   The PDF download limit rises from 50,000,000 to 500,000,000 bytes. `download_media` keeps its 50,000,000-byte default, because `_enrich_html` and both adapters use it for images. `_enrich_pdf` passes `max_bytes=_MAX_PDF_BYTES` (500,000,000).
*   The `timeout=30` stays. `httpx` applies it to each connect, read and write step, not to the whole download, so a download of any size succeeds while bytes keep arriving.
*   The limits cap the body size, not memory: `download_media` reads the whole body before it checks the size, and the `Content-Length` check is skipped when the header is absent. A server that sends an endless body without `Content-Length` is not stopped by the cap.

### Length control

`_cut(result, max_chars)` replaces `result[:max_chars]` in `summarize()` and replaces the cut in `summarize_extractive`.

1.  If `max_chars < 1`, return `""`. If `len(result) <= max_chars`, return the text unchanged.
2.  Let `i` be the last space (`" "`) at an index of at most `max_chars - 1`. Use the word-boundary cut only when `result[:i].rstrip()` is not empty; then return `result[:i].rstrip() + "…"`.
3.  Otherwise return `result[:max_chars - 1] + "…"`.

The result has at most `max_chars` characters. Only `" "` is a word boundary; newlines, tabs and languages written without spaces fall into step 3. `_cut` is idempotent, because `extractive` and `summarize()` both call it.

### Per-run failure skip

`summarize()` takes `down: set[str] | None = None`. A backend in the set is skipped. `EnrichmentPipeline` holds the set as `self._down` and `_enrich_url` passes it, so there is no module global and no test reset.

`BackendDown(reason, timeout=False)` lives in `agy_client.py` (`summarizer.py` already imports from there and re-exports it). All three model backends raise it:
*   Lemonade and Ollama raise it for any `httpx.TransportError`. A timeout subclass (`ConnectTimeout`, `ReadTimeout`) sets `timeout=True`.
*   `summarize_via_agy` raises it when the CLI is missing (`timeout=False`) or the call times out (`timeout=True`).

`summarize()` catches it, logs the reason once through `_fail`, adds the backend to `down` and moves on. It never reaches the pipeline's handler around `summarize()`.

The timeout rule: `_summarize_long` catches a `BackendDown` with `timeout=True` only when it made more than one map call. It then returns `None` (this backend gives no summary for this link). Every other `BackendDown` propagates. "Single call" means the text split into one chunk.

A bad input (an empty reply, an HTTP 400, "no model available") does not mark a backend down. `extractive` never enters the set. With `model=""` a dead Lemonade server reads as "no model available".

Timeouts apply per call, not per paper. The defaults are Lemonade 60 s, Ollama 30 s and `agy` 90 s (`config.py`).

## Risks & Mitigations

| Risk | Effect | Mitigation |
|---|---|---|
| A long paper needs many calls | A large PDF can take thousands of calls at 30 to 90 s each, and a cron job can overlap the next | Accepted by the owner. Each call keeps its own timeout |
| The whole text goes to cloud `agy` when local backends fail, including after a failed reduce round | More text leaves the machine, and `agy` call count and quota grow with the text size | Docs and the cloud warning say so. A user removes `agy` from `backends` to stay local |
| Chunk summaries lose a claim that spans sections | A weaker final summary | The last call sees all chunk summaries. The chunk prompt keeps claims, numbers and methods |
| The reduce round does not shrink | The reduce loop could not end | The prompt asks for half the length. A round that is not strictly shorter fails the backend |
| A timeout inside a multi-chunk run fails the link only | A hung local server still costs one timeout per long link | Accepted by the owner. The first timeout of a hung server is not enough to mark it down |
| A slow single call times out | A healthy backend can be marked down for the run | Accepted by the owner. A single call is a short text |
| The loaded model context is smaller than the configured one | The model may truncate a chunk silently | The budget keeps half of the context free. The user must load the model with the configured context; `docs/summarization.md` says so |
| A 500 MB PDF or a 50 MB HTML page | `download_media` and the parser hold the whole body in memory; an endless body without `Content-Length` is not stopped | The limits are the owner's. Streaming is out of scope |
| `extractive` input is capped at 1 MB | The last-resort backend does not see the whole text | Model backends see the whole text. `extractive` sees the first 1 MB |
| The `agy` stream-json format changes | `agy` calls fail with a bad status or an empty reply | The call checks `result.status`; the failure continues the chain |
| A failed link redoes its chunks on the next backend | More calls | Accepted. No partial reuse across backends |

## Alternatives Considered

### Alternative A: Raise the byte cap and the context size

*   **Pros**: One call per paper.
*   **Cons**: A large context needs more memory, and a text longer than any context still does not fit.
*   **Reason for Rejection**: It keeps an input limit, which breaks the first Goal.

### Alternative B: Section-aware excerpt of 50 KB

*   **Pros**: Small context.
*   **Cons**: Later sections never reach the model.
*   **Reason for Rejection**: The summary still ignores most of the paper, which breaks the first Goal.

### Alternative C: Retry the whole paper with a shorter-summary instruction

*   **Pros**: Simple to describe.
*   **Cons**: Pays the full prefill twice.
*   **Reason for Rejection**: `_cut` gives a word-boundary cut with no second call.

### Alternative D: A module-level set of down backends

*   **Pros**: No change to `EnrichmentPipeline` or the call signature.
*   **Cons**: State that outlives a run, and tests must reset it.
*   **Reason for Rejection**: A set on `EnrichmentPipeline` has the run's lifetime and needs no reset.

### Alternative E: Sequential refine instead of map-reduce

*   **Pros**: One running summary; no join step.
*   **Cons**: Calls are strictly serial and an early error carries through every later step.
*   **Reason for Rejection**: Map-reduce chunk calls are independent, and one failed call fails only that backend's try.

### Alternative F: Keep `agy` text in the command line

*   **Pros**: No change to `agy_client.py`.
*   **Cons**: Linux caps one argument at about 128 KiB, and the text shows in the process list.
*   **Reason for Rejection**: It forces 100 KB chunks, ten times more `agy` calls than 1 MB chunks.

## Open Questions

*   None. The owner's rulings of 2026-12-05 are recorded in Goals and Non-Goals.

## Implementation Plan

Each slice is one commit, written test first: the failing test, then the code. Each slice has its own ticket in the project tracker (beads). The full suite passes on each commit with coverage at or above the project gate (80%, see Verification Plan). Slices 1 and 2 are independent of chunking and can ship alone. Slice 4 is independent of slices 2 and 3. Test line numbers are as of the tree before slice 1; tests are cited by class name.

### Slice 1: `_cut`

*   **Files:** `scholarposter/enrichment/summarizer.py` (new `_cut`; `summarize()` end and `summarize_extractive` both call it), `tests/test_enrichment_summarizer.py`.
*   **Cases (input -> expected):**
    *   `_cut("a b", 3)` -> `"a b"` (passes before the change; a regression guard).
    *   `_cut("abcd efg", 6)` -> `"abcd…"`.
    *   `_cut(" abcdef", 5)` -> `" abc…"` (the only space is at index 0).
    *   `_cut("abc", 1)` -> `"…"`; `_cut("abc", 0)` -> `""`.
    *   `_cut("é" * 10, 5)` -> `"éééé…"`.
    *   `summarize_extractive` output over `max_chars` never ends mid-word when a space exists.
*   **Existing tests:** none assert `result[:max_chars]`; those asserting `len <= N` still pass.

### Slice 2: Failure skip

*   **Files:** `agy_client.py` (new `BackendDown`; raise it for a missing CLI and for a timeout; stdin stream-json call), `summarizer.py` (re-export `BackendDown`; `down` parameter; Lemonade and Ollama raise it; `summarize()` catches it), `pipeline.py` (`self._down`, passed in `_enrich_url`), `tests/test_agy_client.py`, `tests/test_enrichment_summarizer.py`, `tests/test_enrichment_pipeline.py`.
*   **Cases:**
    *   A fake connection error (`httpx.ConnectError`) enters `down` for each backend.
    *   Slice 2 ships "any `BackendDown` marks down". A timeout (`httpx.ReadTimeout`) for a single call enters `down`.
    *   An empty reply, an HTTP 400 and "no model available" do not enter `down`.
    *   `agy` "CLI not found" and "timed out" raise `BackendDown` and enter `down`.
    *   A skipped backend is not called; `extractive` is never skipped.
    *   The set persists across two URLs of one post (the second URL does not call the down backend).
    *   `agy` parses a fake stdout stream (`init` event, `step_update` event, then `{"event":"result","result":{"status":"SUCCESS","response":"ok\n","usage":{"total_tokens":3230}}}`) and returns `("ok", usage with tokens_used 3230 and is_estimated False, None)`. A `status` of `ERROR` and an empty `response` return `(None, None, reason)`.
    *   The `subprocess.run` mock receives `input=` equal to the one-line JSON and `--add-dir`, `--model` and `cwd` as today.
    *   A manual check, outside the suite: one live `agy` call; record `agy --version` and the output in the ticket.
*   **Existing tests to change:** `TestSummarizeViaAgy`, `TestLengthNote` and `TestFailureReason` in `tests/test_agy_client.py` (stdout becomes the NDJSON stream; `is_estimated` is False with real usage); `TestAgyFailureLogOwner` (timeout and not-found now raise `BackendDown`; `test_success_logs_no_failure` stdout); the Ollama and Lemonade timeout tests that expect `None`; `test_no_cloud_warning_when_agy_is_not_installed` if its mock assumed the old return. Tests that patch `summarize_via_agy` with 3-tuples stay.
*   **Docs:** `docs/summarization.md` ("Graceful degradation", the `agy` section that says the text appears in the process list, the `timeout_seconds` comment "per call"); `scholarposter/README.md` (the `agy` return contract); `scholarposter/enrichment/README.md` (the "return `None` instead of raising" list and the `summarize` signature); `lfm3-agy-summarizer.md` (`agy` timeout 90 s).

### Slice 3: Chunking

*   **Files:** `summarizer.py` (new `_split`, `_summarize_long`, `_CHUNK_PROMPT`, `_MAX_CHUNK_BYTES`; the cap on `extractive`; the multi-chunk timeout rule; remove `_MAX_STDIN_BYTES`; keep `_head`), `html.py` (Markdown output), `tests/test_enrichment_summarizer.py`, `tests/test_enrichment_html.py`.
*   **Cases** (fake `call` that returns `f"sum-{text[0]}"`; `ctx=100`, prompt `"Summarize:"`, so `max_bytes = 90`):
    *   A 50-byte text makes one call with the user prompt.
    *   Three 80-byte paragraphs (`"a"*80`, `"b"*80`, `"c"*80`, joined by a blank line) make four calls: three with `_CHUNK_PROMPT` on `a`, `b`, `c` in order, then one with the user prompt on `"sum-a\n\nsum-b\n\nsum-c"`.
    *   Headings: sections of 30 and 40 bytes under two `#` headings merge into one 90-byte-or-less chunk; a 200-byte section splits at paragraphs.
    *   `"x" * 1000` splits into 12 chunks of at most 90 bytes (`_split` terminates); `"é" * 100` splits into chunks of 90, 90 and 20 bytes, each valid UTF-8.
    *   Reduce: three chunk summaries of 50 bytes each (join 154 bytes) trigger one reduce round of three calls whose prompt ends with the half-length hint; summaries of 20 bytes make the join 64 bytes; the final call follows (seven calls in all).
    *   A reduce round whose join stays 154 bytes fails the backend (`None`).
    *   One failed call (`None`) fails the backend, and the chain moves to the next backend.
    *   Timeout rule: `BackendDown(timeout=True)` on the second of three map calls returns `None` and `down` stays empty; the same exception on a one-chunk text propagates and the backend enters `down`; `BackendDown(timeout=False)` on a multi-chunk run propagates and enters `down`.
    *   `ctx=1`, prompt of 10 bytes: `max_bytes` is -9 and the backend enters `down`.
    *   `agy` usage sums over three calls (`tokens_used` adds; `is_estimated` is true if any call was estimated).
    *   `extractive` receives at most 1,000,000 bytes; the cloud WARNING logs once per `summarize()` call.
    *   End to end: `summarize()` over 200,000 bytes with a fake backend that echoes a marker puts the marker of the last chunk in the final call input.
    *   `html.py`: HTML with `<h1>Title</h1><p>text</p><h2>Methods</h2><p>text</p>` returns text that contains `# Title` and `## Methods`.
*   **Existing tests to change:** `TestStdinSafety` (imports `_MAX_STDIN_BYTES`); `TestInputCappedToContext` (budget is now `ctx - prompt_bytes`); `TestHeadClamp.test_context_smaller_than_prompt_sends_no_text` (a non-positive budget now marks the backend down).
*   **Docs:** `docs/summarization.md` (cloud warning; the 50,000-byte `ctx_size` rationale; "the prompt applies to the final call only"; the loaded-context note); `scholarposter/enrichment/README.md` (the `_MAX_STDIN_BYTES` line; the trafilatura line now says Markdown); `lfm3-agy-summarizer.md` (50,000-byte statements).

### Slice 4: Input caps

*   **Files:** `pdf.py`, `pipeline.py` (`max_pages` no longer passed; `_MAX_HTML_BYTES = 50_000_000`; `_MAX_PDF_BYTES = 500_000_000`, which `_enrich_pdf` passes as `max_bytes`), `tests/test_enrichment_pdf.py`, `tests/test_enrichment_pipeline.py`.
*   **Cases:**
    *   A generated 25-page PDF with the text `MARKER25` on page 25: `extract_pdf_text(pdf)` contains it; `extract_pdf_text(pdf, max_pages=20)` does not.
    *   `_MAX_HTML_BYTES == 50_000_000`. A 6,000,000-byte HTML body reaches `extract_body_text` whole and no truncation WARNING is logged.
    *   `_enrich_pdf` calls the patched `download_media` with `max_bytes=500_000_000` and `timeout=30`.
    *   `download_media` called without `max_bytes` keeps its 50,000,000-byte default.
    *   `httpx.Client` is created with `timeout=30` in `download_media` (patch `httpx.Client`, assert the keyword; this pins that no total deadline exists).
*   **Existing tests to change:** `test_enrich_html_truncates_oversized_response` (patch `_MAX_HTML_BYTES` down to 1,000 bytes so the test does not build 50 MB).
*   **Docs:** `scholarposter/enrichment/README.md` (the `max_pages=20` default, the 5,000,000-byte HTML line, the media limit line, and the `extract_pdf_text(max_pages=20)` and `download_media(timeout=30)` line).

## Verification Plan

*   `source .venv/bin/activate && pytest` passes on each commit.
*   `pytest --cov=scholarposter --cov-report=term-missing --cov-fail-under=80` passes on each commit. `.coverage-thresholds.json` exists locally (gitignored) and today says 100; the owner relaxed the gate for this change to 80. Set its four thresholds to 80 before slice 1. Every new branch still gets a test: `_split` hard cut, `max_bytes <= 0`, the non-shrinking round, each `BackendDown` path.
*   After every slice, grep `docs/`, the READMEs and `scholarposter/` for the old limits: `50,000`, `20 pages`, `max_pages=20`, `5,000,000`, `_MAX_STDIN_BYTES`. Zero hits remain outside `docs/designs/` and this file's own history.
*   One manual `agy` call after slice 2 (see the case list), with `agy --version` and the output recorded in the ticket.

--------------------------------------------------------------------------------

*Drafted with EGM.*
