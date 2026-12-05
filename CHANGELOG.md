# Changelog

## Unreleased

### Migration

*   **Log file location.** `[logging] file` now resolves against the config directory, not the working directory. Existing crontabs that redirect cron output to `<config dir>/scholarposter.log` must redirect to `scholarposter.cron.log` instead, or the cron output and the log share one file. Edit the crontab by hand (`crontab -e`); `install.sh` only fixes new installs. See "Migrating an existing crontab" in the README.
*   **`agy` timeout.** `[agy] timeout_seconds` now applies to each `agy` call, not to a whole summary.
*   **One lock file.** `scholarposter.lock` now guards `sync-engagement` too. The `audit.lock` file is gone. Delete it by hand.
*   **Corrupt `bibliography.json`.** A corrupt file now stops the commands that read it. The file is kept as `bibliography.json.bak`. Fix or remove the `.bak` file, then run the command again.
*   **`install.sh`.** The script no longer edits your shell rc file. It prints the `PATH` line for you to add.
*   **`discovery.limit`.** A value above 100 now loads as 100 and logs a warning, so an old config still loads. `auth linkedin` and `auth mastodon` now print a short `Error: ...` line and exit 2 on any unexpected error.
*   **Removed settings.** `audit.min_report_sample`, `discovery.sources` and `refresh_failure_count` in `state.json` did nothing. Old config files with these keys still load.

### Fixed

*   Watermark: the last-processed toot ID moves only on a real outcome (see Changed).
*   Mail: TLS is verified, a login without TLS is refused, and the digest uses the configured port and login. ntfy and Signal HTTP errors are no longer treated as success.
*   Install: `install.sh` copies the neutral packaged example, creates `config.toml` and `.env` with mode 0600, and leaves the shell rc alone.
*   DOIs compare case-insensitively everywhere. BibTeX keys no longer collide, and `doi` and `url` fields are written raw.
*   Bluesky: mentions and tags follow the atproto reference. A failure on a later chunk rolls back the earlier chunks. Text over 3000 bytes is refused.
*   LinkedIn: a 401 now marks the token as expired and skips the post. Only 429 and connect errors retry, so a 5xx or a timeout no longer double-posts. A link post without a thumbnail goes out as text.
*   Engagement: a synced post is re-synced for 7 days, a bad audit line is kept as it is, and calls to Bluesky pause 0.2 s.
*   PDF links are opened once and closed.
*   Bluesky: a connect error or HTTP 429 before the first chunk now retries (up to 2 times). A later failure, a 5xx or a read timeout does not, so a thread is never posted twice. A mid-thread failure is permanent (`retry` re-posts it); `docs/commands.md` said the next run repeats it.
*   A `LINKEDIN_TOKEN_EXPIRES_AT` or toot `created_at` without a time zone counts as UTC and no longer crashes `run` or `status`.
*   `.gitignore` no longer hides `scholarposter/config.py`. It ignores `discovery_cache.json` and `*.json.lock`.

### Changed

*   The last-processed toot ID moves only on a real outcome. `--dry-run` leaves state untouched, `retry` of an older toot no longer lowers it, and a skipped result (missing credentials, Bluesky login failure, expired LinkedIn token) leaves it so the next run tries the toot again. `run` skips a backlog of filtered toots in one run. `retry` now also writes the audit record and the bibliography entry. A bibliography error is logged and no longer aborts the run.
*   The summarizer reads the whole document: it splits long texts into chunks, summarizes each chunk and reduces the results. The 50,000-byte input cut and the 20-page PDF limit are gone. The HTML cap is 50 MB and the PDF download cap is 500 MB. `extractive` still reads at most 1 MB.
*   `agy` receives its prompt and text on stdin as stream-json, so the text no longer shows in the process list, and token counts are real.
*   A summary over `max_chars` ends at a word boundary with `…`.
*   A backend that is down (connection error, missing CLI, or a timeout on a single call) is skipped for the rest of a run.
*   Web pages keep their headings: the page text is Markdown.
