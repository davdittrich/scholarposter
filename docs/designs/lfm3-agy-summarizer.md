# LFM3 local-first summarizer and Gemini-to-agy rename (parts A and B)

*   **Author:** Dennis Alexis Valin Dittrich
*   **Status:** Draft, fourth revision (2026-12-04)

--------------------------------------------------------------------------------

## Overview

scholarposter writes a one-sentence summary (at most 150 characters) for each link card it posts to Bluesky and LinkedIn. A chain of summarizer backends produces it. A backend is a function that turns the page or paper text into the summary.

**Today.** The code default and the shipped example (`scholarposter/data/config.example.toml`) set `backend = "extractive"`, which uses no model. An older root template sets `backend = "lemonade"`; that file is gone, and `scholarposter/data/config.example.toml` is the only shipped example. The scalar `backend` picks the first backend, and `_build_backend_order` in `enrichment/summarizer.py` takes the fixed list `gemini, lemonade, ollama, extractive` from that backend onward, with no wrap-around. The `gemini` backend calls the `agy` CLI as a subprocess, so its name is stale. `agy` is the Google Antigravity CLI. It sends the text to a cloud service and runs Gemini models there.

**This design** makes two changes. They ship together in one release.

1.  **Part A, rename.** Every "Gemini" name becomes "agy". The scalar `backend` becomes a list `backends`.
2.  **Part B, LFM3 defaults.** LFM3-1.7B, an open-weight model from Liquid AI, becomes the default local summarizer. It runs through Lemonade, or through Ollama when Lemonade is not available. Both are local inference servers: programs on the user's machine that load a model and answer HTTP requests. Lemonade can also load a model on demand (the "auto-loader") and keeps a list of preferred models (`preferred_models`) for configs that name no model.

The default chain becomes `["lemonade", "ollama", "agy", "extractive"]`. The LFM3 defaults are experimental: they rest on one spike run (see Spike Results) and on the live check before release.

**Privacy.** When both local backends fail, the default chain sends the whole page or paper text (since the chunked summary, no longer cut at 50,000 bytes) to cloud `agy`. A default-config user moves from no cloud use to possible cloud use. The summarizer logs a WARNING before each `agy` call (once per link), and the docs and release notes say this. A user who wants to stay local removes `"agy"` from the list. Local inference sends no text to a cloud service when `host` is local. Page and PDF fetches and the model download still use the network.

**Shipped later.** Whole-paper input, the word-boundary length cut and the per-run failure skip came with `docs/designs/whole-paper-summarizer-input.md`. The HTML cap is 50,000,000 bytes, the PDF download cap is 500,000,000 bytes, all PDF pages are read, a result over `max_chars` is cut at a word boundary, and a down backend is skipped for the rest of the run.

## The Problem

*   **The default summarizer is no model.** The shipped Ollama default `gemma3:9b` is not a published Gemma 3 size (Gemma 3 ships 1B, 4B, 12B and 27B), and the Lemonade defaults name no model that the project ships.
*   **The names no longer match the code.** The code calls `agy`, but the config, functions and docs say Gemini. The `gemini-acp` package and the ACP backend no longer exist in the code (commit `f5f827d`).
*   **The chain cannot express "local only".** The list starts at the chosen backend, so a user who picks a local backend for privacy still reaches cloud `agy` after a local failure.
*   **A config rename is unsafe by default.** `SummarizationConfig` sets no `extra` option, so pydantic ignores unknown keys. An old `backend` key would be ignored silently, and a user who chose `extractive` or `ollama` would get a chain that includes cloud `agy`. `config-update` only appends missing example keys as comments and cannot rename.
*   **Ollama output is wrong for LFM3.** For LFM3, `/api/generate` returns the reasoning inside `response`, ending in `</think>`. The code would store the reasoning as the summary.

## Goals

*   A fresh install with the shipped config summarizes with LFM3 on Lemonade, falls back to LFM3 on Ollama, then `agy`, then extractive.
*   The chain is user data. A user removes `"agy"` to stay local.
*   Shipped config names explicit LFM3 model ids, so an already-loaded model with another id cannot override LFM3.
*   "Gemini" survives only in: the Gemini model ids that `agy` accepts (for example `gemini-4-*`), old `audit.jsonl` rows, the migration error message and its tests. `ACP_AVAILABLE` is deleted.
*   Ollama returns a clean summary for LFM3. A config field turns `think: false` off for other models.
*   Every command except `config-update` prints `Config error: <message>` and exits 1 on an old config (`backend` key or `[...gemini]` table). The message names the replacement.
*   Both example files load in a test. Docs and the two directory contract READMEs written by the EGM review tooling (`scholarposter/README.md`, `scholarposter/enrichment/README.md`; both are untracked today and ship with these commits) match the code in the same commits.

## Non-Goals

*   Everything in the deferred design, and any quality comparison between LFM3 and the old default.
*   ACP transport, the `agy-subagent` MCP server, a model whitelist, a backend registry, alias mapping for old keys.
*   Rewriting old `audit.jsonl` rows, or token accounting for local backends (their `llm_tokens` stays null).

## Spike Results

Single run, 2026-12-04: Lemonade 2026.48.3, Ollama 0.40.19, AMD RX 9070, 60 GiB RAM. Author-reported; the raw output was not kept.

*   **Ids.** Lemonade `LFM3-1.7B-GGUF` (1.1 GB, `lemonade pull LFM3-1.7B-GGUF`). Ollama has no short tag; `hf.co/LiquidAI/LFM3-1.7B-GGUF:Q4_K_M` works (`ollama pull`).
*   **Port.** This Lemonade version listens on 13305. The old default `http://127.0.0.1:8000` fails here. Users on other versions set `host`.
*   **Lemonade `ctx_size`.** `"ctx_size": 131072` in the chat body loaded the model with that context on a cold load. Not tested: any other value, or a model that is already loaded. The author read in the Lemonade documentation that the field is then ignored.
*   **Lemonade output.** For LFM3, `message.content` is the summary and the reasoning is in `reasoning_content`. Other models were not tested.
*   **Ollama output.** For LFM3, `"think": false` returned the clean summary in 0.25 s for a short input. Without it the call took 15 to 29 s. Non-reasoning models were not tested and may reject the field.
*   **`agy` with an unknown model** exits 1 and lists models on stderr. The client already treats a non-zero exit as failure.

## Prerequisites

Nothing pulls the models automatically. Lemonade on port 13305 (or `host` set) with `lemonade pull LFM3-1.7B-GGUF` done, and Ollama with `ollama pull hf.co/LiquidAI/LFM3-1.7B-GGUF:Q4_K_M` done. A missing prerequisite makes that backend fail with a WARNING, and with the default chain the text can reach `agy`. The docs list both pull commands first. The author checks the LFM3 licence before commit 2 merges, because the project posts publicly, and records the result in the PR description.

## Critical User Journeys (CUJs)

### CUJ 1: Fresh install, local summary

*   **Given**: The shipped config, Lemonade running, LFM3 pulled. A toot links to a page or PDF.
*   **When**: `scholarposter run` processes the toot.
*   **Then**: The enrichment step (Stage 5, `pipeline.py`) sends the text to Lemonade with the LFM3 id, in chunks that fit the context (a text over the budget is summarized chunk by chunk). The card gets a summary of at most 150 characters and `llm_backend_used` is `lemonade`.

### CUJ 2: Lemonade is down

*   **Given**: The shipped config, Lemonade down, Ollama running with LFM3 pulled.
*   **When**: A link is summarized.
*   **Then**: Lemonade fails with a WARNING that names the exception class. Ollama answers and `llm_backend_used` is `ollama`. After a refused connection or a single-call timeout, the run skips Lemonade for its later links. A timeout in a multi-chunk text skips only that link, so a hung server can cost its 60 s timeout on each such link.

### CUJ 3: Local-only user

*   **Given**: `backends = ["lemonade", "ollama", "extractive"]`, both servers down.
*   **When**: A link is summarized.
*   **Then**: Extractive answers. No request goes to `agy`.

### CUJ 4: Upgrade with an old config

*   **Given**: A `config.toml` with `backend = "extractive"` or an `[enrichment.summarization.gemini]` table.
*   **When**: Any command except `config-update` loads it.
*   **Then**: The command prints `Config error: <message>` and exits 1. `config-update` reads the raw TOML and appends the new keys as comments. It does not remove the old keys, so the user edits by hand. An unattended cron run fails at load until the file is edited.

## Technical Plan (Architecture)

### Mechanism

`summarize()` in `enrichment/summarizer.py` is the one owner of the chain. It receives `backends`, walks the list in order, and returns the first non-empty result. Each backend function makes one call to one service. Config owns the order and the per-backend settings. No registry and no new module.

```text
pipeline.py Stage 5 -> summarize(text, backends, ...)   (splits text into chunks that fit the backend; no global cut)
    "lemonade"   POST {host}/v1/chat/completions  {model, messages, ctx_size}
    "ollama"     POST {host}/api/generate         {model, prompt, options.num_ctx, think:false if think_off}
    "agy"        agy --add-dir TMP --sandbox --mode plan [--model M] --print "" --input-format stream-json --output-format stream-json   (cwd=TMP, prompt and text on stdin)
    "extractive" sumy KL+LSA, always available
  -> (text, backend_name, AgyUsage | None)  ->  link.summary, link.llm_backend_used
```

### Config (`scholarposter/config.py`)

*   `backends: list[SummarizerBackend]` replaces `backend`. `SummarizerBackend = Literal["lemonade", "ollama", "agy", "extractive"]`. Default `["lemonade", "ollama", "agy", "extractive"]`. A validator rejects duplicates (`ValueError`, which pydantic wraps into `ValidationError`). An unknown name also fails as `ValidationError`. `[]` is valid and makes `summarize()` return `(None, None, None)`.
*   `GeminiSummarizationConfig` becomes `AgySummarizationConfig`, and the field `gemini` becomes `agy`. Timeout is 90 s (cloud calls took 24 to 49 s; `config.py`).
*   A `model_validator(mode="before")` rejects the keys `backend` and `gemini`. It checks `isinstance(data, dict)` first and raises `ConfigError` (as `DiscoveryConfig` already does from a validator; pydantic does not wrap it). The message is one constant: `[enrichment.summarization]: 'backend' is now 'backends' (a list, for example ["lemonade", "ollama", "agy", "extractive"]) and the 'gemini' table is now 'agy'`.
*   Lemonade defaults: `model = "LFM3-1.7B-GGUF"`, `host = "http://127.0.0.1:13305"`, `ctx_size = 32768`. Ollama defaults: `model = "hf.co/LiquidAI/LFM3-1.7B-GGUF:Q4_K_M"`, new `num_ctx = 32768`, new `think_off = true`. `preferred_models` and all timeouts stay (Lemonade 60 s call and 180 s `load_timeout_seconds` for the auto-loader only; Ollama 30 s; `agy` 90 s).
*   **Why 32768.** The summarizer sends each call at most `ctx - prompt_bytes` bytes (chunked summary; the old 50,000-byte cut is gone). At 4 bytes per token (one English text) a full chunk is about 8,000 tokens in a 32768 window; math-heavy or non-English text can reach 2 bytes per token, about 16,000 tokens, which leaves half the window for the reply. The spike tested only 131072. The live check (Verification Plan, step 1) measures 32768.

### One owner for "rejected config" (`scholarposter/cli.py`)

Today only `run` and `retry` print `Config error: {e}` and exit 1. `_load_config_and_state` swallows every error and returns `cfg=None`, so `enrich` would run with the default chain, which includes cloud `agy`. `status` continues with `cfg=None`. `config validate` (an action of the `config` command) shows a traceback.

One helper owns the rule: `_exit_on_config_error(exc) -> NoReturn` in `cli.py` prints `Config error: {exc}` and exits 1 with the exit call `run` uses today. It handles `ConfigError` (old keys) and pydantic `ValidationError` (duplicates, unknown names, a typo). A present file that fails validation never falls back to defaults. A missing or unreadable file behaves as today.

| Command | Loads through | Change |
|---|---|---|
| `enrich`, `bibliography`, `discover` | `_load_config_and_state` | its `except` calls the helper for `ConfigError` and `ValidationError`; other errors behave as today |
| `status` | `load_config` | calls the helper for those two types; keeps the existing warning for a missing or unreadable file (pinned by `test_status_broken_config_warns_and_shows_state`) |
| `config validate` | `load_config` | calls the helper |
| `run`, `retry` | `load_config` | their existing `except` already prints `Config error:`; route it through the helper so the message has one owner |
| `audit`, `sync-engagement`, `set-watermark` | `load_config` | already print `Config error:` and exit 1: no change |
| `config-update` | raw TOML | never calls `load_config`: no change |

`_send_refresh_notification` only logs: no change. `enrich --no-summarize` uses `model_copy`, which skips validators: no change.

### Summarizer (`scholarposter/enrichment/summarizer.py`)

*   `summarize()` takes `backends` in place of `backend` and loops. `_build_backend_order` is deleted. Before the `agy` call, and only when `AGY_AVAILABLE` is true, it logs `logger.warning("Summarizer: sending text to cloud backend agy")`. The old `Summarizer: falling back to {b}` WARNING in the loop is deleted: the per-backend failure WARNING replaces it, and `TestSummarizeFallbackLogging` is rewritten for the new messages.
*   Lemonade: the body always gains `"ctx_size"`, because by the POST the `model` variable is non-empty (the auto-loader has already set it when `model = ""`, and it passes `--ctx-size` to its own load). The function-level default `ctx_size = 8192` is removed and the parameter becomes required. `summarize()` passes `config.lemonade.ctx_size`, and the tests that call `summarize_lemonade` directly pass it.
*   `summarize_ollama(text, model, host, prompt, timeout, num_ctx, think_off)` (no function defaults; `summarize()` passes `config.ollama.num_ctx` and `config.ollama.think_off`) adds `"options": {"num_ctx": num_ctx}` and, when `think_off`, `"think": false`. It calls `raise_for_status()`, so a rejected field logs as `HTTPError`, not `KeyError`. If `response` still contains `</think>` (an Ollama that ignores `think`), the function keeps only the text after the last `</think>`, and returns `None` with a WARNING when nothing follows.
*   Lemonade and Ollama log failures with `logger.warning("Summarizer: %s failed: %s", backend_name, type(exc).__name__)` in place of returning silently. The "no Lemonade model available" and empty-content branches also log a WARNING (`Summarizer: lemonade failed: no model available` or `... empty content`), since no exception exists there. The docs say `think` is verified on LFM3 only and tell users of a non-reasoning model to set `think_off = false`.
*   The hard `result[:max_chars]` cut stays.
*   The module docstring ("Gemini ACP") and the `summarize()` docstring ("gemini -> lemonade ...") are rewritten.
*   `link.llm_backend_used` is a free string (`models.py:99`). Writers are `pipeline.py:122` and `audit/log.py`, and the only reader is the `audit` table display (`cli.py:1270`), which prints it as is. Old `state.json` and `audit.jsonl` rows that hold `"gemini"` therefore need no migration.

### `agy` client (`scholarposter/gemini_client.py` becomes `scholarposter/agy_client.py`)

*   `summarize_via_gemini` becomes `summarize_via_agy`, `GeminiUsage` becomes `AgyUsage`, `ACP_AVAILABLE` and its `__all__` entry are deleted, and the docstring (stale "Public API is unchanged") is rewritten.
*   The subprocess runs with `cwd` set to its temporary directory. `--add-dir` only adds a directory and does not restrict access, and the old call inherited the project directory. The command also gets `--sandbox` (terminal restrictions) and `--mode plan` (`agy` 1.5.22 offers both). The live check confirms a summary still returns with them. If the sandbox breaks the call, `agy` leaves the default chain before release. The docs state the flags and what they limit.
*   The prompt and the text go to stdin as one stream-json line. Command: `agy --add-dir TMP --sandbox --mode plan [--model M] --print "" --input-format stream-json --output-format stream-json`. A non-zero exit or an empty reply returns `(None, None, reason)`; a timeout or a missing binary raises `BackendDown`.

## Risks & Mitigations

| Risk | Effect | Mitigation | Left open |
|---|---|---|---|
| A local failure, a missing model or a wrong port reaches cloud `agy` | Text leaves the machine for a default-config user | The `agy` WARNING, each failed backend's WARNING, Prerequisites, docs, release notes, and removing `"agy"` | A user who reads neither log nor docs still sends text. No startup check |
| `agy` reads untrusted page text with tools. The text is page or PDF text from links in the author's own toots, and the pipeline fetches no authenticated pages | A prompt injection could read or write files, or leak a local secret into a summary that is posted publicly | `cwd` in an empty temporary directory, plus `--sandbox --mode plan`. The live check proves the call still works with them | None: the text goes to stdin, so it is not in the process list |
| Lemonade already runs with a smaller context | `ctx_size` may be ignored. A 13,000-token input may overflow. Upgraders may still hold the old 8192 | Docs tell upgraders to run `lemonade unload`. The live check (Verification Plan, step 1) unloads first. An overflow fails the call and the chain moves on | Accepted by the author. Lemonade at 32768 is first measured in the live check, and `max_tokens` is not set |
| Old config makes cron fail at load | Posting stops until the file is edited, with no notification | The error names the replacement. Release notes say so | Accepted by the author |
| All three backends hit their timeouts | About 120 s plus extractive per link. `model = ""` adds up to 180 s | Timeouts apply per call. A refused connection or a single-call timeout skips the backend for the rest of the run | A timeout in a multi-chunk text skips only that link, so no per-run cap on that case |
| `think: false` rejected by a non-reasoning model | The Ollama call fails with `HTTPError`, and the chain moves on | `think_off = false` | Not tested on another model |

## Alternatives Considered

All rejections are author decisions with a technical reason.

### Alternative 1: Chain shape and old keys

*   **Scalar `backend`, fixed order (with or without a bool `allow_cloud_fallback`).** Smallest edit, and old configs keep loading. The chain starts at the chosen backend and the order is fixed, so a user cannot drop `ollama` or reorder, and an old `backend = "gemini"` keeps a cloud call.
*   **Translate old keys with a warning.** Old configs keep working and each old scalar maps to the chain the old code built. The validator must pick a winner when old and new keys both appear, and a removal date needs an owner.
*   **`extra="forbid"` on `SummarizationConfig`.** No custom validator, and it catches typos. Pydantic's message does not name the replacement, and it rejects unknown keys users may have added.
*   **Chosen: a `backends` list and a validator that raises `ConfigError` naming the replacement.** One list expresses order and "local only", and nothing changes silently. The author accepts the one-time break and the cron risk.

### Alternative 2: One design or two

*   **Ship the rename, defaults and whole-paper input together.** One release. Whole-paper input has unmeasured value and cost (a 1.7B model on 100K tokens, memory for a large context, an untested `agy` file handoff), and the rename and defaults do not depend on it.
*   **Chosen: split.** Whole-paper input moves to its own design.

### Alternative 3: Default model and Ollama output

*   **`extractive` as the default.** No server or cloud dependency, but sentence extracts and not written summaries.
*   **A larger model from `preferred_models` (Qwen3, Phi-4-mini), or a cloud-first chain.** No spike data for the first, and the second sends all text to a third party by default.
*   **Strip `<think>...</think>`, or always send `think: false`.** Stripping can remove legitimate text and still pays 15 to 29 s of reasoning. Always sending `think: false` leaves no switch for a model that rejects it.
*   **Chosen: LFM3-1.7B with `think: false` behind `think_off`, plus a last-step strip.** If `think` is ignored, only the text after the last `</think>` is kept. The spike ran it at 1.1 GB with summary-only output on Lemonade.

### Alternative 4: Delivery and scope

*   **Two PRs, one for A and one for B.** Smaller reviews, but commit 1 alone is not releasable (the default chain would try the old model and port), so the two parts ship as two commits in one release.
*   **Qwen3-1.7B (already in `preferred_models`) as the default.** Not compared: it was not part of the spike, and the author chose LFM3.
*   **A local-only default `["lemonade", "ollama", "extractive"]` with `agy` as opt-in.** Rejected by the author: a failed local setup would then degrade to extracts. The privacy cost is the WARNING and the docs (see Risks).

## Detailed Implementation Plan

### Commit order

Two commits in one release. Each passes the full suite on its own head, with no failing commit in between.

1.  **Commit 1: rename and chain shape.** Config, validator, CLI helper, client rename and `cwd`, `AgyUsage`, the `agy` WARNING, docs, tests. Defaults still point at the old models, and the default chain already is `lemonade, ollama, agy, extractive`. **Commit 1 alone is not releasable**: a fresh install would try Lemonade on the old port and model, then Ollama with `gemma3:9b`, then cloud `agy`.
2.  **Commit 2: LFM3 defaults.** Model ids, host, `ctx_size`, `num_ctx`, `think_off`, `raise_for_status`, the WARNING logs, docs, tests.

Red-first is a working-tree check: write the tests, run them against the old code and see them fail, then write the code and commit tests and code together. The offline guard (Tests) is part of commit 1. The `summarizer.py` import and the client rename land in the same commit. Before commit 1 and before the final push run, from the repo root, and resolve each hit against the Goals exception list. `--untracked` is required because the two contract READMEs are untracked. Root-level scratch files and the tool directories are out of scope.

```bash
git grep -niE "gemini|ACP_AVAILABLE|summarize_via" -- '*.py' '*.md' '*.toml' '*.toml.example' ':!docs/designs/*' ':!*_report.md' ':!review-r2' ':!review-r3' ':!.claude-octopus' ':!.tldr' ':(exclude,glob)*.py' ':(exclude,glob)*_*.md'
# no --untracked: with a '*.py' pathspec it drops tracked files such as scholarposter/config.py (git 2.56.1).
# Check an untracked new file by name: git grep --no-index -niE "gemini|ACP_AVAILABLE" -- <path>
```

`README.md` has uncommitted edits from earlier work: stage only this design's hunks (`git add -p`). The untracked contract READMEs are added whole.

### Files

| File | Commit | Action | Change |
|---|---|---|---|
| `scholarposter/config.py` | 1, 2 | Modify | `backends`, duplicate validator, `AgySummarizationConfig`, the `before` validator and message constant. Commit 2: defaults, `num_ctx`, `think_off` |
| `scholarposter/gemini_client.py` | 1 | Delete | `git mv` to the next row |
| `scholarposter/agy_client.py` | 1 | Create | The moved file: renames, delete `ACP_AVAILABLE`, `cwd`, docstring |
| `scholarposter/enrichment/summarizer.py` | 1, 2 | Modify | Commit 1: import from `scholarposter.agy_client`; `summarize(text, backends, max_chars, prompt, config)`; delete `_build_backend_order`; `agy` branch `summarize_via_agy(text, prompt=prompt, model=config.agy.model, timeout=config.agy.timeout_seconds)` with the WARNING; `AgyUsage` annotations; docstrings. Commit 2: Lemonade `ctx_size`, Ollama parameters and `raise_for_status`, failure WARNINGs |
| `scholarposter/enrichment/pipeline.py` | 1 | Modify | In the Stage 5 summarize call (L113), `backends=self._cfg.summarization.backends` where `backend=` is passed today |
| `scholarposter/cli.py` | 1 | Modify | `_exit_on_config_error` and the callers in the CLI table above |
| `scholarposter/data/config.example.toml` | 1, 2 | Modify | Commit 1: `backends = ["lemonade", "ollama", "agy", "extractive"]`, sections ordered lemonade, ollama, agy, extractive, `[enrichment.summarization.agy]` with keys `model`, `timeout_seconds`. Commit 2: new values and keys. Other gaps there stay with ticket `mastodon-hjb` |
| `tests/test_config.py`, `tests/test_config_update.py`, `tests/test_enrichment_summarizer.py`, `tests/test_enrichment_pipeline.py`, `tests/test_cli.py` | 1, 2 | Modify | See Tests |
| `tests/test_gemini_client.py` | 1 | Delete | `git mv` to the next row |
| `tests/test_agy_client.py` | 1 | Create | The moved file |
| `docs/summarization.md`, `docs/configuration.md`, `docs/commands.md`, `README.md` | 1, 2 | Modify | See Docs |
| `scholarposter/README.md`, `scholarposter/enrichment/README.md` | 1, 2 | Create (untracked today) | See Docs |
| Release notes | 1 | Modify | No CHANGELOG exists. The notes go in the PR description: the config break and the default chain, including cloud `agy` |

### Tests (by interface, not by line)

Tests cross the same interfaces callers use: `load_config` / `SummarizationConfig`, `summarize()`, the CLI commands, `summarize_via_agy`.

*   **Config** (`tests/test_config.py`): old `backend` key, old `gemini` table, and both old and new keys together raise `ConfigError` with the message constant (`pytest.raises(ConfigError)`; a validator `ConfigError` is not wrapped, as `test_config.py` L482-503 shows for `DiscoveryConfig`); non-dict input does not crash; duplicates and unknown names raise `ValidationError`; `backends = []` loads; defaults equal the new chain (commit 1) and the new ids, host, `ctx_size`, `num_ctx`, `think_off` (commit 2). Replace the existing `backend = "gemini"` and `s.backend == "gemini"` cases and rewrite `TestSummarizationConfigValidation` for `backends`.
*   **Example files** (`tests/test_config_update.py`): `scholarposter/data/config.example.toml` is the only shipped example and loads against `ScholarposterConfig` (`TestT41RoundTrip`). `config-update` exits 0 on a config with the old key (pins existing behavior).
*   **Chain** (`tests/test_enrichment_summarizer.py`): replace every `backend=` use with `backends=[...]` in `TestSummarizeGeminiIntegration` (rename `TestSummarizeAgyIntegration`) and `TestSummarize`; rename `test_gemini_model_empty_by_default` and `test_config_accepts_lemonade_backend`; delete `TestBuildBackendOrder`; patch `scholarposter.enrichment.summarizer.summarize_via_agy`. Add: each of `["lemonade","ollama","agy","extractive"]`, `["ollama","extractive"]`, `["extractive"]` calls exactly the listed backends in order; no `agy` call without `agy` in the list; `[]` returns `(None, None, None)`; the `agy` step logs the cloud WARNING (captured with the pattern `TestSummarizeFallbackLogging` uses today) and returns an `AgyUsage`; no WARNING when `AGY_AVAILABLE` is false. Commit 2: the Lemonade body has `ctx_size` for an explicit model and for the auto-loaded path, using the `httpx.post` patch the existing Lemonade tests use; the Ollama body has `options.num_ctx` and `think: false`, and no `think` key when `think_off = false`; an Ollama HTTP error logs `HTTPError`; a `response` with a `</think>` returns only the text after it, and an empty remainder returns `None`.
*   **`agy` client** (`tests/test_gemini_client.py` becomes `tests/test_agy_client.py`): update imports and patch targets, rename `TestSummarizeViaGemini`, `test_summarize_via_gemini_importable` and `test_gemini_usage_importable`, delete the `ACP_AVAILABLE` test, add one test that reads `cwd`, the `--add-dir` argument, `--sandbox` and `--mode plan` from the mocked `subprocess.run` call and asserts `cwd` and `--add-dir` are the same directory. Non-zero-exit and model-flag tests already exist.
*   **CLI** (`tests/test_cli.py`): one parametrized test. The fixture writes a `config.toml` in `tmp_path` with an old `backend` key. `run`, `retry`, `enrich` (with a URL argument), `bibliography`, `discover`, `status` and `config validate` each print `Config error:` and exit 1. A second case with a duplicate in `backends` (a `ValidationError`) must do the same, so `enrich` never runs with the default chain.
*   **Pipeline** (`tests/test_enrichment_pipeline.py`): `backend=` becomes `backends=[...]`, `GeminiUsage` becomes `AgyUsage`, patch targets move to `scholarposter.agy_client`, and the `"gemini"` assertion becomes `"agy"`.
*   **Offline guard.** After commit 1 a default `SummarizationConfig` reaches the network and `agy`. Reading the tests shows none does today (fixtures use `enabled=False`, explicit `backend=`, or patch `summarize`). Run the suite once with no local servers and no `agy` on `PATH`. Expect zero failures. If any appear, that test gets `backends=["extractive"]`. This is part of commit 1.

### Docs and READMEs

*   `docs/summarization.md`: new chain; the Gemini section becomes an `agy` section (the `gemini -p` example, the "ACP library" text and the `gemini-3-*` model table are stale); every `backend =` example becomes `backends = [...]`; the default chain reaches cloud `agy`, the WARNING, how to drop `agy`; the `--sandbox --mode plan` flags and what they limit; the migration error. Commit 2: Prerequisites (pull commands first), port 13305 and `host`, `think_off`, `lemonade unload` after an upgrade.
*   `docs/configuration.md`: `backend` row becomes `backends`, `gemini` table becomes `agy`, fix the "ACP session timeout" text. Commit 2: new defaults, `num_ctx`, `think_off`.
*   `docs/commands.md` (L306): the `llm_backend_used` list says `"agy"`, with one line that old rows can show `"gemini"`.
*   `README.md`: Gemini mentions become `agy`; chain and setup text; the Blueprint entry `gemini_client.py` becomes `agy_client.py`; the `gemini-acp/` mention (L416) is deleted.
*   `scholarposter/README.md`, `scholarposter/enrichment/README.md` (untracked, ship with these commits): chain, module entry, `summarize_via_agy`, `AgyUsage`, new keys. The grep also covers `scholarposter/audit/README.md` and `scholarposter/auth/README.md` (no hits today).
*   Release notes: in the PR description (see Files).

**Not changed:** `CLAUDE.md` (gitignored, ticket `mastodon-v8n`), the `CandidatePaper.mode` comment (`mastodon-hrb`), `pyproject.toml` (no new dependency), the input cap (replaced later by the chunked summary), the 20-page limit, the hard cut and the `agy` token estimate.

### Verification Plan

The smallest proof set for the Goals:

*   **Unit and CLI tests**: `source .venv/bin/activate && pytest` on the exact head of each commit. New and changed tests fail on old code first. This proves the chain, the validator, the CLI exit, the request bodies and `cwd`.
*   **Coverage**: `pytest --cov=scholarposter --cov-report=term-missing` meets the thresholds in `.coverage-thresholds.json`. `pyproject.toml` configures no linter, so none runs.
*   **Live check, once, after commit 2** (its raw output, with timings and the Ctx value, goes in the PR description) (script in the session scratchpad, not committed; a long text and a short abstract from the project's own link data):
    1.  Run `lemonade unload`. Shipped config, long text: backend `lemonade`, result non-empty and at most `max_chars`, `lemonade status` shows Ctx 32768. Record the time. If the cold call exceeds 60 s, raise the Lemonade `timeout_seconds` default to the measured time plus margin before release.
    2.  Lemonade stopped: backend `ollama`, no `</think>` in the text.
    3.  `backends = ["agy"]`, abstract only: backend `agy` returns a non-empty summary with `--sandbox --mode plan`, and the log shows the cloud WARNING. If the sandbox breaks the call, stop and remove `agy` from the default chain.
    4.  Over-limit input (for example 200,000 bytes, sent directly to each backend function) on Lemonade and on Ollama: record in the PR whether each errors or truncates silently. A silent truncation gets a ticket. It changes no code in this release.

Not run, on purpose: mutation checks (red-first proves each guard), a summary-quality measurement (deferred design), and a separate manual migration check (the parametrized CLI test covers it).

--------------------------------------------------------------------------------

*Drafted with EGM.*
