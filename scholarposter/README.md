# scholarposter Blueprint

## System Overview
`scholarposter` is a Typer CLI that reads Mastodon toots and cross-posts them to Bluesky and LinkedIn. It enriches each link (unshorten, OG/PDF extraction, Crossref, summary), keeps local JSON state, writes a JSON-lines audit log, and can discover related papers through OpenAlex. Entry point: [__main__.py] imports `app` from [cli.py] and calls it.

## Local Interface & Invariants
- [cli.py:app] - `typer.Typer`; mounts [auth/cli.py:auth_app] as `auth`. Commands: `run`, `status`, `retry`, `config`, `config-update`, `bibliography`, `enrich`, `discover`, `audit`, `sync-engagement`, `set-watermark` [cli.py].
- [collector.py:MastodonCollector] - `fetch_oldest_unprocessed(user_id, since_id)`, public `toot_to_unified_post(toot)`; helpers `strip_html`, `extract_urls`, `extract_hashtags`.
- [cli.py] helpers: `setup_logging`, `_redact` (masks secrets in logs), `VALID_PLATFORMS`, `_build_mastodon_client` (exit 1 on 401), `_find_watermark_for_date`, `_TOOT_URL_RE`.
- [config.py:load_config] - TOML to `ScholarposterConfig` (pydantic root model); raises `FileNotFoundError` if the file is missing; resolves `audit.file` against the config directory (`AuditConfig.resolved_file`). Also `ConfigError`; `DiscoveryConfig` raises it when `digest_email` holds a newline.
- [models.py] - `UnifiedPost` (`is_media_only`), `LinkEnrichment` (with `enrichment_rank`, `card_title`, `card_description`), `MediaAttachment`, `MediaType` (`from_mime`), `LinkType`, `PostResult` (`is_success`), `PostStatus`, `PlatformState`, `BibliographyEntry`, `sanitize_card_text`.
- [state.py:StateManager] - state, cache, bibliography, audit and lock files (`state.json`, `cache.json`, `bibliography.json`, `scholarposter.lock` by default). Public: `load_state`, `get_since_id`, `update_platform_state` (keeps the last 20 `recent_errors`; clears them on `posted`), `cache_get`/`cache_set` (TTL in days; `_prune_cache` drops expired entries), `load_bibliography` (returns `[]` on a corrupt file), `append_bibliography` (dedup by DOI, merges `platforms`, warns without the lock), `append_audit`, `prune_audit`, `acquire_lock`/`release_lock`, `lock`.
- [filters.py:evaluate_filters] (returns `FilterResult`) and [filters.py:apply_hashtag_rules]. `skip_content_types` accepts: `sensitive`, `poll`, `media_only`, `reblog`, `reply`, `self_thread_reply`, `direct`, `private`, `unlisted`, `content_warning`, `mention` [filters.py:evaluate_filters].
- [bibliography.py:to_bibtex], [bibliography.py:to_markdown].
- [env_writer.py:read_env], [env_writer.py:write_env].
- [agy_client.py:summarize_via_agy], [agy_client.py:AgyUsage], [agy_client.py:AGY_AVAILABLE].

Invariants:
- `StateManager.lock()` raises `RuntimeError("Could not acquire lock")` if the non-blocking `flock` fails. `update_platform_state` and `append_audit` log a warning when called without the lock [state.py:StateManager].
- The CLI never calls `StateManager.lock()` for `run` or `retry`; they call `acquire_lock()` and exit 0 on contention. `set-watermark` exits 1 on contention. Only [auth/cli.py] uses `lock()` [cli.py:run] [cli.py:retry] [cli.py:set_watermark_cmd].
- State, cache and `.env` writes are atomic (temp file, then rename) with mode 0o600 [state.py:StateManager._atomic_write] [env_writer.py:write_env].
- `append_audit` never raises; write failures are logged. It is a no-op when `audit_file` is `None`. Rotation renames the file to a timestamped archive when it reaches `audit_rotation_max_bytes` [state.py:StateManager.append_audit].
- `_check_env_permissions` warns when `.env` or the credentials file has group or other permission bits set. It checks `find_dotenv()`, not the config-directory `.env` that `run` loads; only `run` and `retry` call it [cli.py:_check_env_permissions].
- `summarize_via_agy` returns `(None, None)` when `agy` is missing, times out, exits non-zero, or prints nothing. Each call runs `agy --add-dir <fresh tmpdir> --sandbox --mode plan --print ...` with `cwd` set to that directory [agy_client.py:summarize_via_agy].
- `run` and `set-watermark` reject a `--platform` outside `VALID_PLATFORMS` with exit code 2; `retry` rejects anything but `bluesky` or `linkedin` with exit 2 [cli.py:run] [cli.py:retry] [cli.py:set_watermark_cmd].
- `run` retries a retryable `PostResult` up to 2 times (sleep 1 s, then 2 s) [cli.py:run].
- `run` appends an audit record in dry-run mode too (`dry_run=dry_run`) when audit is enabled [cli.py:run].
- `agy_client.py` holds the agy backend itself; it defines `summarize_via_agy` directly.

Side effects:
- File I/O under the config directory (`.env`, state, cache, bibliography, audit, lock) [state.py] [env_writer.py] [cli.py].
- `run` calls `prune_audit()` at startup (deletes old audit records) and writes the loguru file `logging.file` (default `scholarposter.log`) except under `--dry-run` [cli.py:run] [config.py:LoggingConfig].
- `sync-engagement` creates and removes `<audit stem>.lock` [cli.py:sync_engagement_cmd]. `discover` writes `discovery_cache.json` next to the config when `cache_ttl_hours > 0` [cli.py:discover]. `config-update` rewrites `config.toml` atomically via `_atomic_write_text` [cli.py:config_update_cmd].
- `run` sends a LinkedIn token-expiry notification and records `refresh_warning_last_sent` [cli.py:_check_linkedin_token_expiry].
- `summarize_via_agy` adds `--model` when a model is set [agy_client.py].
- Mastodon API reads through the injected client [collector.py:MastodonCollector].
- Subprocess `agy` [agy_client.py].

## Subdirectories & System Boundaries
- adapters: [./adapters/README.md](./adapters/README.md) - Bluesky and LinkedIn publishing behind `BaseAdapter`.
- audit: [./audit/README.md](./audit/README.md) - audit record builder and Bluesky engagement sync.
- auth: [./auth/README.md](./auth/README.md) - LinkedIn and Mastodon OAuth commands, callback server, token exchange.
- data: [./data/README.md](./data/README.md) - shipped `config.example.toml` package data.
- discovery: [./discovery/README.md](./discovery/README.md) - OpenAlex citation-graph discovery, ranking, cache, digest.
- enrichment: [./enrichment/README.md](./enrichment/README.md) - link enrichment pipeline and summarizer backends.
- notifications: [./notifications/README.md](./notifications/README.md) - email, ntfy and Signal failure notifiers.

## Global Invariants
- Adapters never mutate state; the CLI owns state, audit and notification calls around `BaseAdapter.post` [adapters/base.py:BaseAdapter] [cli.py:_dispatch_post].
- Credentials come from `.env` and credential files; files that hold them get mode 0o600 [env_writer.py] [auth/cli.py].
- Summarizer order is the `backends` list (default `lemonade -> ollama -> agy -> extractive`); an old `backend` key or `gemini` table is a `ConfigError` [config.py:SummarizationConfig] [enrichment/summarizer.py:summarize].
- `dry_run` does not advance state in the audit sync, and adapters return before their own network calls [audit/engagement.py:sync_engagement] [adapters/bluesky.py:BlueskyAdapter.post]. It does not make `run` state-free: a filtered toot still sets `last_status="skipped"`, `_check_linkedin_token_expiry` still writes `refresh_warning_last_sent` and notifies, and `_dispatch_post` calls `client.login` on Bluesky before `adapter.post` [cli.py:run] [cli.py:_dispatch_post].

## Global Side Effects
- Network: Mastodon, Bluesky (AT Protocol), LinkedIn REST, OpenAlex, Crossref, Lemonade, Ollama, ntfy, Signal REST, SMTP, OAuth endpoints.
- Subprocesses: `agy`, `lemonade`.
- Files: `state.json`, `cache.json`, `bibliography.json`, `scholarposter.lock`, audit JSONL, `<audit stem>.lock`, `scholarposter.log`, discovery cache, `.env`, `config.toml`.

## System Verification
- Run: `source .venv/bin/activate && pytest`
