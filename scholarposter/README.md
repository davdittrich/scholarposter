# scholarposter Blueprint

## System Overview
`scholarposter` is a Typer CLI that reads Mastodon toots and cross-posts them to Bluesky and LinkedIn. It enriches each link (unshorten, OG/PDF extraction, Crossref, summary), keeps local JSON state, writes a JSON-lines audit log, and can discover related papers through OpenAlex. Entry point: [__main__.py] imports `app` from [cli.py] and calls it.

## Local Interface & Invariants
- [cli.py:app] - `typer.Typer`; mounts [auth/cli.py:auth_app] as `auth`. Commands: `run`, `status`, `retry`, `config`, `config-update`, `bibliography`, `enrich`, `discover`, `audit`, `sync-engagement`, `set-watermark` [cli.py].
- [collector.py:MastodonCollector] - `fetch_unprocessed(user_id, since_id)` (one page, up to 50 toots, oldest first), public `toot_to_unified_post(toot)`; helpers `strip_html`, `extract_urls`, `extract_hashtags`.
- [cli.py] helpers: `setup_logging`, `_redact` (masks secrets in logs), `VALID_PLATFORMS`, `_build_mastodon_client` (exit 1 on 401), `_require_config` (the one config load for `run`, `retry`, `config validate`, `audit`, `sync-engagement` and `set-watermark`: a missing file prints the not-found message, an invalid one prints `Config error`, both exit 1), `_locked_command` (the shared preamble of `run` and `retry`), `_find_watermark_for_date`, `_TOOT_URL_RE`.
- [config.py:load_config] - TOML to `ScholarposterConfig` (pydantic root model); raises `FileNotFoundError` if the file is missing; resolves `audit.file` against the config directory (`AuditConfig.resolved_file`). Also `ConfigError`; `DiscoveryConfig` raises it when `digest_email` holds a newline.
- [doi_norm.py] - `normalize_doi`, the one DOI comparison form; state, discovery and enrichment import it from here so the state layer does not import enrichment.
- [models.py] - `UnifiedPost` (`is_media_only`), `LinkEnrichment` (with `enrichment_rank`, `card_title`, `card_description`), `MediaAttachment`, `MediaType` (`from_mime`), `LinkType`, `PostResult`, `PostStatus`, `PlatformState`, `BibliographyEntry`, `sanitize_card_text`.
- [state.py:StateManager] - state, cache, bibliography, audit and lock files (`state.json`, `cache.json`, `bibliography.json`, `scholarposter.lock` by default). Public: `load_state`, `get_since_id`, `update_platform_state(platform, ps, toot_id=None)` (keeps the last 20 `recent_errors`, each with `toot_id` or `ps.last_toot_id`; clears them on `posted`; the cli `_record_outcome` owns the watermark rule: only forward, never in dry-run, never on `skipped`), `cache_get`/`cache_set` (TTL in days; `_prune_cache` calls `prune_expired`, which drops expired entries and entries with an unreadable expiry, and which `DiscoveryCache` shares; `from_config(cfg, config_dir)` is the one constructor the commands use; `parse_utc` and `read_records` are the shared timestamp and JSON-lines readers), `load_bibliography` (moves a corrupt file to `bibliography.json.bak` and raises `ValueError`), `append_bibliography` (dedup by DOI, merges `platforms`, warns without the lock), `append_audit`, `prune_audit`, `acquire_lock`/`release_lock`, `lock`.
- [filters.py:evaluate_filters] (returns `FilterResult`) and [filters.py:apply_hashtag_rules]. `skip_content_types` accepts: `sensitive`, `poll`, `media_only`, `reblog`, `reply`, `self_thread_reply`, `direct`, `private`, `unlisted`, `content_warning`, `mention` [filters.py:evaluate_filters].
- [bibliography.py:to_bibtex], [bibliography.py:to_markdown].
- [env_writer.py:read_env], [env_writer.py:write_env].
- [agy_client.py:summarize_via_agy], [agy_client.py:AgyUsage], [agy_client.py:AGY_AVAILABLE].

Invariants:
- `StateManager.lock()` raises `RuntimeError("Could not acquire lock")` if the non-blocking `flock` fails. `update_platform_state` and `append_audit` log a warning when called without the lock [state.py:StateManager].
- No command calls `StateManager.lock()`; each calls `acquire_lock()`. `run` and `retry` exit 0 on contention. `set-watermark` and `sync-engagement` exit 1. `auth linkedin` exits 2 after it saves the token [cli.py:run] [cli.py:retry] [cli.py:set_watermark_cmd] [cli.py:sync_engagement_cmd] [auth/cli.py:linkedin]. All of them use the one `scholarposter.lock`.
- State, cache and `.env` writes are atomic (temp file, then rename) with mode 0o600 [state.py:StateManager._atomic_write] [env_writer.py:write_env].
- `append_audit` never raises; write failures are logged. It is a no-op when `audit_file` is `None`. Rotation renames the file to a timestamped archive when it reaches `audit_rotation_max_bytes` [state.py:StateManager.append_audit].
- `_check_env_permissions` warns when `.env` or the credentials file has group or other permission bits set. It checks the config-directory `.env` that `run` loads, not a `.env` found from the working directory; only `run` and `retry` call it [cli.py:_check_env_permissions].
- `summarize_via_agy` raises `BackendDown` when `agy` is missing (`timeout=False`) or times out (`timeout=True`). It returns `(None, None, reason)` when `agy` exits non-zero, reports a `result.status` other than `SUCCESS`, sends no `result` event, or sends an empty response. It logs nothing itself; `summarize` logs the reason once through `_fail`, and adds a `BackendDown` backend to its `down` set. Each call runs `agy --add-dir <fresh tmpdir> --sandbox --mode plan [--model <m>] --print "" --input-format stream-json --output-format stream-json` with `cwd` set to that directory. The prompt and text go to stdin as one stream-json line; tokens come from `result.usage.total_tokens`, else the estimate with `is_estimated` true [agy_client.py:summarize_via_agy] [agy_client.py:BackendDown].
- `run` and `set-watermark` reject a `--platform` outside `VALID_PLATFORMS` with exit code 2; `retry` rejects anything but `bluesky` or `linkedin` with exit 2 [cli.py:run] [cli.py:retry] [cli.py:set_watermark_cmd].
- `run` retries a retryable `PostResult` up to 2 times (sleep 1 s, then 2 s) [cli.py:run].
- `run` appends an audit record in dry-run mode too (`dry_run=dry_run`, status `dry_run`) when audit is enabled [cli.py:run]. `run` enriches a toot once, however many platforms post it [cli.py:run].
- `agy_client.py` holds the agy backend itself; it defines `summarize_via_agy` directly.

Side effects:
- File I/O under the config directory (`.env`, state, cache, bibliography, audit, lock) [state.py] [env_writer.py] [cli.py].
- `run` calls `prune_audit()` at startup (deletes old audit records), except under `--dry-run`. `run` and `retry` write the loguru file `logging.file` (default `scholarposter.log`, resolved against the config directory), except under `--dry-run`; other commands log to stderr only [cli.py:run] [cli.py:retry] [config.py:LoggingConfig].
- `sync-engagement` takes the run lock `scholarposter.lock` [cli.py:sync_engagement_cmd]. `discover` writes `discovery_cache.json` next to the config when `cache_ttl_hours > 0` [cli.py:discover]. `config-update` rewrites `config.toml` atomically via `atomic_write` [state.py:atomic_write, cli.py:config_update_cmd].
- `run` sends a LinkedIn token-expiry notification (7 days before expiry), and `run` and `retry` send a notification when Mastodon answers 401. Each platform gets one a day: the date is `refresh_warning_last_sent` in `state.json`, under `linkedin` or `mastodon` (`status` shows only posting platforms). Both go to the notifiers of the config file given by `--config`. Dry-run sends neither [cli.py:_check_linkedin_token_expiry] [cli.py:_alert_once_per_day].
- `summarize_via_agy` adds `--model` when a model is set [agy_client.py].
- Mastodon API reads through the injected client [collector.py:MastodonCollector].
- Subprocess `agy` [agy_client.py].

## Subdirectories & System Boundaries
- enrichment: [./enrichment/README.md](./enrichment/README.md) - link enrichment pipeline and summarizer backends.

## Global Invariants
- Adapters never mutate state; the CLI owns state, audit and notification calls around `BaseAdapter.post` [adapters/base.py:BaseAdapter] [cli.py:_dispatch_post].
- Credentials come from `.env` and credential files; files that hold them get mode 0o600 [env_writer.py] [auth/cli.py].
- Summarizer order is the `backends` list (default `lemonade -> ollama -> agy -> extractive`); an old `backend` key or `gemini` table is a `ConfigError` [config.py:SummarizationConfig] [enrichment/summarizer.py:summarize].
- `dry_run` does not advance state in the audit sync, and adapters return before their own network calls [audit/engagement.py:sync_engagement] [adapters/bluesky.py:BlueskyAdapter.post]. `run --dry-run` and `retry --dry-run` write no state: no `state.json` change (a filtered toot leaves the watermark as it is), no audit pruning, no notification, no alert date. They still append one audit record with status `dry_run` (which can rotate a full audit file), fill the enrichment cache, create the lock file, and, for Bluesky, call `client.login` before `adapter.post` [cli.py:run] [cli.py:_dispatch_post].

## Global Side Effects
- Network: Mastodon, Bluesky (AT Protocol), LinkedIn REST, OpenAlex, Crossref, Lemonade, Ollama, ntfy, Signal REST, SMTP, OAuth endpoints.
- Subprocesses: `agy`, `lemonade`.
- Files: `state.json`, `cache.json`, `bibliography.json`, `scholarposter.lock`, audit JSONL, `scholarposter.log`, `discovery_cache.json` and its `.json.lock`, `.env`, `config.toml`, and the `pytooter_*.secret` files that `auth mastodon` writes. The cron output file `scholarposter.cron.log` belongs to the crontab, not to the program.

## System Verification
- Run: `source .venv/bin/activate && pytest`
