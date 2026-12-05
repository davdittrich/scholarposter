# Changelog

## Unreleased

## 0.2.3 - 2026-12-05

Upgrade notes: [docs/migration.md](docs/migration.md).

### Fixed

- Summaries no longer end mid-sentence in `…` as a rule. A small model cannot count characters: Lemonade wrote 285 to 517 characters for `max_chars = 150`, and every cut ended mid-sentence. The final call now asks every LLM backend for five versions of falling length, and the code picks the longest one of at most `max_chars`. Only when none fits, the shortest is cut. The instruction replaces "Reply with the summary only: no title, no label, no Markdown." and keeps the no-label rule. It takes about 160 more bytes per call than the old one, so a very small `ctx_size` leaves less room for text.
- Lemonade replies with `<think>` blocks have them removed, as Ollama replies already had. This holds for the chunk summaries of a long text too: before, a think block in one reached the next call. A chunk reply that is only a think block counts as a failed call, and the chain moves to the next backend.
- `*(N characters)*` notes from agy are removed from every line, not only at the end.

## 0.2.2 - 2026-12-05

Upgrade notes: [docs/migration.md](docs/migration.md).

### Fixed

- Lemonade and Ollama calls repeat the summary instruction after the text. A small model (LFM3-1.7B) ignored it on long papers and returned 885 to 3765 characters instead of one sentence.
- The summary prompt now ends with "Reply with the summary only: no title, no label, no Markdown." Lemonade summaries opened with a label line such as `**Key Insight (One Sentence):**` and carried Markdown.
- Chunk summaries are bounded to a quarter of the chunk, so the joined text fits the budget and papers need fewer reduce rounds.

## 0.2.1 - 2026-12-05

Upgrade notes: [docs/migration.md](docs/migration.md).

### Fixed

- A timeout in a multi-chunk summarizer run now logs one WARNING (`Summarizer: <backend> failed: ReadTimeout`) before the next backend runs. It logged nothing before.

### Changed

- Lemonade requests now send `enable_thinking: false` by default. Set `think_off = false` in `[enrichment.summarization.lemonade]` to restore the old payload.

## 0.2.0 - 2026-12-05

First tagged release.

### Migration

Follow the step-by-step upgrade guide in [docs/migration.md](docs/migration.md).

*   **Log file location.** `[logging] file` now resolves against the config directory, not the working directory. Existing crontabs that redirect cron output to `<config dir>/scholarposter.log` must redirect to `scholarposter.cron.log` instead, or the cron output and the log share one file. Edit the crontab by hand (`crontab -e`); `install.sh` only fixes new installs. See "Migrating an existing crontab" in the README.
*   **`agy` timeout.** `[enrichment.summarization.agy] timeout_seconds` now applies to each `agy` call, not to a whole summary.
*   **One lock file.** `scholarposter.lock` now guards `sync-engagement` too. The `audit.lock` file is gone. Delete it by hand.
*   **Corrupt `bibliography.json`.** A file that is not valid JSON or not a JSON list moves to `bibliography.json.bak`. `bibliography` and `discover` then exit 1 and name the path. `run` and `retry` log `Bibliography not updated` and continue. The next command starts an empty bibliography. To keep the old entries, repair the `.bak` file and rename it to `bibliography.json`. When a `.bak` file exists already, nothing moves and the bad file stays: repair or remove one of the two files. See [docs/commands.md](docs/commands.md#bibliography).
*   **`install.sh`.** The script no longer edits your shell rc file. It prints the `PATH` line for you to add.
*   **`discovery.limit`.** A value above 100 now loads as 100 and logs a warning, so an old config still loads. Set a value from 1 to 100.
*   **Removed settings.** `audit.min_report_sample`, `discovery.sources` and `refresh_failure_count` in `state.json` did nothing. Old config files with these keys still load.
*   **`state.json` gains a `mastodon` entry.** It holds only `refresh_warning_last_sent`, the date of the last revoked-token notice. `status` does not list it.
*   **`tomli_w` replaced by `tomlkit`.** `auth mastodon` now keeps the comments in `config.toml`. Re-run `install.sh` to install the new dependency.

### Fixed

*   Watermark: the last-processed toot ID moves only on a real outcome (see Changed).
*   Mail: TLS is verified, a login without TLS is refused, and the digest uses the configured port and login. ntfy and Signal HTTP errors are no longer treated as success.
*   Install: `install.sh` copies the neutral packaged example, creates `config.toml` and `.env` with mode 0600, and leaves the shell rc alone.
*   Install: `install.sh` now refuses a destination that is the source directory or lies inside it or contains it. Before, a destination on the source deleted the source when `rsync` was missing.
*   DOIs compare case-insensitively everywhere. BibTeX keys no longer collide. The `doi` field is not escaped, except that unbalanced braces in a DOI become `%7B` and `%7D`; the `url` field is `https://doi.org/` plus the DOI.
*   Bluesky: mentions and tags follow the atproto reference. A failure on a later chunk rolls back the earlier chunks. Every chunk stays within 300 graphemes and 3000 bytes; one word that is longer is cut.
*   LinkedIn: a 401 now marks the token as expired and skips the post. Only 429 and connect errors retry, so a 5xx or a timeout no longer double-posts. A link post without a thumbnail goes out as text.
*   Engagement: a synced post is re-synced for 7 days, a bad audit line is kept as it is, and calls to Bluesky pause 0.2 s.
*   PDF links are opened once and closed.
*   Bluesky: a connect error or HTTP 429 before the first chunk now retries (up to 2 times). A later failure, a 5xx or a read timeout does not, so a thread is never posted twice. A mid-thread failure is permanent (`retry` re-posts it); `docs/commands.md` said the next run repeats it.
*   A `LINKEDIN_TOKEN_EXPIRES_AT` or toot `created_at` without a time zone counts as UTC and no longer crashes `run` or `status`.
*   `.gitignore` no longer hides `scholarposter/config.py`. It ignores `discovery_cache.json` and `*.json.lock`.
*   Dry run: `run --dry-run` and `retry --dry-run` no longer prune the audit log, send failure, token-expiry or revoked-token notices, or write the alert date. A dry run still appends one audit record with status `dry_run`.
*   `run` and `retry` check the token-expiry and revoked-token notices against the config file named by `--config` (they read `config.toml` in the config directory before).
*   A revoked Mastodon token (HTTP 401) sends one notice a day, labelled `mastodon`, instead of one on every run labelled `linkedin`.
*   `config validate`, `audit`, `sync-engagement` and `set-watermark` print the not-found message and exit 1 for a missing config file. `config validate` no longer ends in a traceback.
*   `retry` writes the log file like `run`, and holds the lock the same way.
*   A failed post no longer clears `last_posted_at` in `state.json`.
*   `run` enriches a toot once, not once per platform.
*   `status` shows the recent failures of a LinkedIn entry whose token is expired.
*   `config-update` no longer appends a key again when its block sits behind another section's block.
*   `auth mastodon` keeps the comments and blank lines of `config.toml` and changes only the `[mastodon]` keys.
*   `auth linkedin` and `auth mastodon` print one `Error: ...` line (the OAuth message or the exception class name) and exit 2 on any unexpected error, with no traceback.
*   `auth linkedin` with a busy run lock now says that the token is saved and the state still says `auth_expired`, and names the command to run again. A busy lock no longer leaks a file descriptor.
*   `discover`: `discovery.modes = ["all"]` now runs the three modes, like `--mode all`. An unknown name in `--mode` or `discovery.modes` exits 2 and names the value (a `--mode` typo exited 1 before). The config still loads with an unknown mode, so `run` is not affected.
*   `discover`: without `--limit` the command uses `discovery.limit` (it capped at 10 before).
*   `discover --json` with `--email-digest` or `digest_auto` now sends the digest. Under `--json` the status lines go to stderr, so stdout stays JSON.
*   `skip_hashtags` and `require_hashtags` accept a leading `#`, like `hashtag_rules`.
*   `docs/commands.md` states the real `--dry-run` rule for `run` and `retry`, the `discover` options, and the `doi` and `url` rewrite of the BibTeX output.
*   A missing config file no longer sends `status`, `bibliography`, `enrich` or `discover` to the working directory, where they created files. Like `run`, they now print `Config not found` and exit 1. `StateManager` has no default directory any more. `auth linkedin` loads the config before it starts the OAuth flow, so a missing or invalid config exits 2 with nothing written (before, it saved the token first).
*   The `bibliography.json is corrupt` error says what happened to the file: `moved to <path>.bak`, or `left in place` when a `.bak` file already exists. It said `kept at .bak` in both cases.
*   `generate_card_thumbnail` lost its unused `subtitle` argument.

### Changed

*   The last-processed toot ID moves only on a real outcome. `--dry-run` leaves state untouched, `retry` of an older toot no longer lowers it, and a skipped result (missing credentials, Bluesky login failure, expired LinkedIn token) leaves it so the next run tries the toot again. `run` skips a backlog of filtered toots in one run. `retry` now also writes the audit record and the bibliography entry. A bibliography error is logged and no longer aborts the run.
*   The summarizer reads the whole document: it splits long texts into chunks, summarizes each chunk and reduces the results. The 50,000-byte input cut and the 20-page PDF limit are gone. The HTML cap is 50 MB and the PDF download cap is 500 MB. `extractive` still reads at most 1 MB.
*   `agy` receives its prompt and text on stdin as stream-json, so the text no longer shows in the process list. Token counts come from `agy` when it reports them, else an estimate flagged `llm_usage_is_estimated`.
*   A summary over `max_chars` ends at a word boundary with `…`.
*   A backend that is down (connection error, missing CLI, or a timeout on a single call) is skipped for the rest of a run.
*   Web pages keep their headings: the page text is Markdown.
*   `discovery.enabled` is removed. Nothing read it, and `discover` ran without it. Old configs that set it still load. The shipped example and the docs no longer list it.
*   `cites()` in `scholarposter/discovery/graph.py` no longer takes the unused `cache` argument.
