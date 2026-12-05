# CLI Reference

## Global Flags

All commands accept `--config PATH` (default: `config.toml`). The `run`, `status`, `retry`, and `set-watermark` commands additionally accept `--verbose` (DEBUG logging to stderr) and `--quiet` (suppress INFO, show WARNING and above).

---

## Core Commands

### `run`

Cross-post the oldest unprocessed Mastodon toot that passes the filters to configured platforms.

```bash
scholarposter run [--platform bluesky|linkedin|all] [--dry-run]
```

| Flag | Default | Description |
|------|---------|-------------|
| `--platform` | `all` | Post to a single platform or all enabled |
| `--dry-run` | off | Simulate without posting or advancing state |

Behavior:
- Fetches one page (up to 50) of toots newer than the last-processed ID per platform, oldest first
- Evaluates filters before enrichment (fail fast); skips filtered toots and posts the first one that passes, so a backlog of filtered toots clears in one run
- Enriches: resolve URLs, extract DOI/metadata, summarize
- Posts with media, link cards, and threaded text
- On success: saves metadata to `bibliography.json` for DOI-enriched posts
- On failure: sends notification, records error in state. A failure that matches the stored `last_error` for the same toot and platform sends no new notice, so a cron job does not repeat it every run. A changed error or a new toot sends again.
- The last-processed ID moves only forward and only after a real outcome: a post (success or permanent failure), or a page where every toot is filtered. A skipped result (missing credentials, Bluesky login failure, expired LinkedIn token) and a retryable failure that still fails after the retries (HTTP 429, connection error) record the error but leave the ID, so the next run tries the same toot again.
- `--dry-run` writes no durable state: it does not move the last-processed ID, never prunes `audit.jsonl`, builds no notifiers and sends no alert. What remains is the audit line marked `dry_run` (when audit is on), the enrichment cache and the lock file.
- Retries transient errors up to 2 times with backoff (1 s, 2 s); `run` and `retry` share one loop. Both platforms retry only HTTP 429 and connection failures, never a 5xx or a read timeout, because the post may already exist. Bluesky retries only before the first chunk exists.
- A LinkedIn HTTP 401 (on the post or on an image or thumbnail upload) is a skipped result that sets `auth_status` to `auth_expired` in state (shown by `status`); later runs skip LinkedIn until you re-run `scholarposter auth linkedin`.
- If a multi-chunk Bluesky thread fails mid-way, scholarposter deletes already-posted chunks before returning the failure. The failure is permanent: the last-processed ID moves on and the next run does not repeat the toot. Re-post it with `scholarposter retry --platform bluesky --toot-id <id>`.
- Appends ⚗️ to Bluesky posts when room permits (omitted if the final chunk fills the 300-grapheme limit), hyperlinked to the scholarposter GitHub repository.

### `retry`

Retry posting a specific toot to a single platform.

```bash
scholarposter retry --platform bluesky --toot-id 123456789 [--dry-run]
```

| Flag | Required | Description |
|------|----------|-------------|
| `--config` | no | Path to config file (default: `config.toml`) |
| `--platform` | yes | `bluesky` or `linkedin` |
| `--toot-id` | yes | Mastodon toot ID to retry |
| `--dry-run` | no | Simulate without posting |

Fetches the toot by ID (bypasses timeline pagination), re-enriches, and posts. Retry never lowers the last-processed ID: retrying an older toot leaves it unchanged, and a toot newer than the stored ID moves it forward. Retry writes the audit record and the bibliography entry like `run`. `retry --dry-run` follows the same rule as `run --dry-run`: no durable state, no audit pruning, no notifiers, no alerts. It still appends the audit line marked `dry_run` and uses the enrichment cache and the lock file.

### `sync-engagement`

Fetch current like and repost counts from Bluesky and write them into `audit.jsonl`.

```bash
scholarposter sync-engagement [--dry-run] [--force]
```

| Flag | Default | Description |
|------|---------|-------------|
| `--config` | `config.toml` | Path to config file |
| `--dry-run` | off | Print planned updates without writing |
| `--force` | off | Re-sync every record, also posts older than 7 days that already have engagement data |

**Prerequisite:** `[audit] enabled = true` must be set in `config.toml`. The command exits with an error if audit logging is disabled.

A post is re-synced on every run for 7 days after its audit timestamp, so late likes are counted. After that, a post that has `engagement_synced_at` is skipped unless `--force` is set. The command waits 0.2 s between Bluesky calls. A line of `audit.jsonl` that is not a JSON object is counted as skipped and written back unchanged.

Only Bluesky records are synced. LinkedIn records are skipped. Bluesky records with handle-based post URLs are resolved to DIDs automatically. Records where resolution fails are counted as skipped. Requires `BLUESKY_EMAIL` and `BLUESKY_PASSWORD` in `.env`. Prints `Synced engagement for N posts (M skipped, K errors).`

### `set-watermark`

Configure the crossposting watermark — the toot after which the next `run` begins.

```bash
scholarposter set-watermark (--toot-id INT | --toot-url URL | --date YYYY-MM-DD) [options]
```

| Flag | Default | Description |
|------|---------|-------------|
| `--platform` | `all` | Platform to update: `bluesky`, `linkedin`, or `all` |
| `--toot-id INT` | — | Set watermark to this toot ID directly |
| `--toot-url URL` | — | Extract toot ID from a Mastodon URL |
| `--date YYYY-MM-DD` | — | Find the last toot before midnight UTC on this date (requires Mastodon credentials configured in `config.toml`) |
| `--dry-run` | off | Print what would be set without writing state (for `--date`, the API lookup still executes) |
| `--yes` / `-y` | off | Skip confirmation prompt |

Exactly one of `--toot-id`, `--toot-url`, or `--date` is required. Zero or more than one → exits 2 with a usage message.

**Examples:**

```bash
# Start from a specific toot ID
scholarposter set-watermark --toot-id 113456789012345678

# Parse the ID from a toot URL
scholarposter set-watermark --toot-url "https://mastodon.social/@you/113456789012345678"

# Start from the last toot before January 15, 2026
scholarposter set-watermark --date 2026-01-15

# Preview without writing
scholarposter set-watermark --date 2026-01-15 --dry-run

# Skip confirmation prompt
scholarposter set-watermark --toot-id 113456789012345678 --yes
```

When `--date` finds no toot before the given date (e.g. the account had no toots that early, or
the date is in the future), the `last_toot_id` key is deleted from `state.json` — the next `run`
fetches from the beginning of the timeline. The `--date` mode pages up to 20,000 toots (500 pages
of 40) before giving up.

### `status`

Show last-posted toot ID, status, pending count, last error, and recent failure history per platform.

```bash
scholarposter status
```

Queries the Mastodon API for pending toot count (up to 50). Pending shows `?` if
the API is unreachable.

When a platform has accumulated failure history, `status` shows a `Recent failures (N):` block
immediately after the per-platform line, listing the last 10 failures with timestamp, toot ID,
and error message (truncated to 120 characters). Failure history accumulates across runs (capped
at 20 entries) and is cleared automatically on the next successful post.

For LinkedIn, `status` also shows the access token expiry date (`token_expires_in=Nd`). When fewer than 7 days remain, a `(WARNING: expiring soon)` notice is appended. Re-authorize with `scholarposter auth linkedin`.

### `scholarposter auth linkedin`

Authorize scholarposter to post to LinkedIn via OAuth 2.0.

| Option | Default | Description |
|--------|---------|-------------|
| `--config` | `config.toml` | Path to config file (`.env` is resolved from the same directory) |
| `--port` | `8080` | Local port for the OAuth callback server |

Requires `LINKEDIN_CLIENT_ID` and `LINKEDIN_CLIENT_SECRET` in `.env`. See [auth-linkedin.md](auth-linkedin.md) for setup.

### `scholarposter auth mastodon`

Register an OAuth app on a Mastodon instance and authorize scholarposter via the OAuth code flow.

| Option | Default | Description |
|--------|---------|-------------|
| `--config` | `config.toml` | Path to config file (`.env` is resolved from the same directory) |
| `--port` | `8080` | Local port for the OAuth callback server (desktop mode) |

Prompts for the instance URL the first time, or reads `MASTODON_INSTANCE` from `.env` on subsequent runs. Opens your browser to the Mastodon authorization page (or prints the URL on headless servers). Writes `pytooter_clientcred.secret` and `pytooter_usercred.secret` (`chmod 600`) and updates the `[mastodon]` section of `config.toml`. See [auth-mastodon.md](auth-mastodon.md) for details.

### `config validate`

Print parsed configuration with sensitive fields (credentials, tokens) redacted.

```bash
scholarposter config validate
```

### `config-update`

Append missing config keys (commented out) to an existing `config.toml` without overwriting user values. Safe to run after every package upgrade.

```bash
scholarposter config-update            # append new keys (commented out) to config.toml
scholarposter config-update --dry-run  # preview additions without writing
scholarposter config-update --diff     # show unified diff of proposed changes
```

| Flag | Default | Description |
|------|---------|-------------|
| `--config` | `config.toml` | Path to config file |
| `--dry-run` | off | Print additions without writing |
| `--diff` | off | Show unified diff without writing |

Reads `config.toml` and the shipped `config.example.toml`, then appends any missing keys as commented-out lines at EOF. Sensitive fields (`access_token`, `smtp_password`, etc.) are shown as `"<redacted>"`. Running twice is safe — each key is appended at most once.

---

## Academic Tools

### `bibliography`

Export bibliography of shared papers. Entries accumulate in `bibliography.json`
automatically after each successful DOI-enriched post.

```bash
scholarposter bibliography [--format bibtex|json|markdown] [--output FILE]
```

| Flag | Default | Description |
|------|---------|-------------|
| `--format` | `bibtex` | Output format |
| `--output` / `-o` | stdout | Write to file instead of stdout |

BibTeX output escapes all LaTeX special characters (`& % $ # _ { } ~ ^ \`) in
`author` and `title`. The `doi` field holds the DOI without escaping, so `%`, `&`, `_`
and `#` stay as they are. Only a DOI with unbalanced braces has `{` and `}` written as
`%7B` and `%7D`, because they would break the braced field. The `url` field is
`https://doi.org/` plus that DOI. Keys look like
`doi_10_1234_foo`; when two entries give the same key, each gets a letter suffix
(`a`, `b`, `c`, ...).
Publication year is extracted from Crossref metadata when available.

#### Bibliography fields

Each entry in `bibliography.json` contains:

| Field | Description |
|-------|-------------|
| `doi` | Digital Object Identifier |
| `title` | Paper title (from Crossref or OG metadata) |
| `authors` | Author list from Crossref |
| `abstract` | Paper abstract (may be truncated) |
| `url` | Resolved URL of the shared link |
| `shared_at` | ISO 8601 timestamp of first share |
| `publication_year` | Year from Crossref metadata |
| `platforms` | Platforms shared to (e.g. `["bluesky", "linkedin"]`) |
| `source_toot_id` | Mastodon toot ID that contained the DOI |

Entries are deduplicated by DOI, ignoring case and any `doi.org` prefix. When the same paper is shared to multiple platforms, the `platforms` list is merged in first-seen order.

If `bibliography.json` is not valid JSON or not a list, scholarposter moves it to
`bibliography.json.bak` (an existing `.bak` is kept, and the bad file stays) and stops with an
error that names the path. Fix or remove the file, then run the command again.

### `enrich`

Enrich a URL: resolve redirects, extract metadata, look up DOI, summarize.

```bash
scholarposter enrich URL [--json] [--no-summarize]
```

| Flag | Default | Description |
|------|---------|-------------|
| `--json` | off | Machine-readable JSON output (excludes body_text/thumbnail_bytes) |
| `--summarize/--no-summarize` | on | Include/skip summarization |

The `--json` flag outputs all enrichment fields including:
- `link_type` — `"file"` or `"webpage"` (based on Content-Type or URL extension)
- `crossref_title`, `crossref_abstract` — Crossref-specific metadata (separate from OG)
- `card_description`, `card_title` — resolved card text after three-tiered priority and sanitization
- `enrichment_rank` — link quality score (4=DOI, 3=file, 2=has title or description, 1=bare)

Human-readable output shows Title, DOI, Abstract (truncated to 200 chars), Resolved URL, and Summary.

Works without a config file (falls back to defaults). Useful for quick paper
triage from the terminal.

### `discover`

Traverse the OpenAlex citation graph using your bibliography as seed DOIs.

```bash
scholarposter discover [--mode MODE] [--since DATE] [--limit N] [--json] [--wide] [--email-digest]
```

| Flag | Default | Description |
|------|---------|-------------|
| `--config` | `config.toml` | Path to config file |
| `--mode` | (config modes) | Traversal mode: `cited-by`, `cites`, `co-cited`, or `all`. An unknown name exits 2. |
| `--since` | (none) | Restrict results to papers published from this date (YYYY-MM-DD) |
| `--limit` | `discovery.limit` (20) | Maximum number of suggestions, 1-100 |
| `--json` | off | Machine-readable JSON output on stdout. The digest steps still run; their status lines go to stderr. |
| `--wide` | off | Print full-length titles without truncation |
| `--email-digest` | off | Send a digest to `discovery.digest_email` after displaying results |
| `--days N` | (none) | **Deprecated.** Use `--since` instead. |

Traversal modes:
- `cited-by`: papers that cite your seed DOIs.
- `cites`: papers referenced by your seed DOIs.
- `co-cited`: papers frequently cited alongside your seeds by the same citing papers.
- `all`: runs all three modes and merges results.

Excludes papers already in `bibliography.json`. Uses the OpenAlex polite pool; set `etiquette_email` in `[enrichment.crossref]` for priority access.

**Operational dependency:** Requires internet access to `api.openalex.org`. Returns zero results when the API is unavailable.

### `audit`

Query the cross-post audit log.

```bash
scholarposter audit [--platform PLATFORM] [--since DATE] [--until DATE] [--status STATUS] [--limit N] [--json] [--csv]
```

| Flag | Default | Description |
|------|---------|-------------|
| `--config` | `config.toml` | Path to config file |
| `--platform` | (all) | Filter by platform name (`bluesky`, `linkedin`) |
| `--since` | (none) | Show records from this date onwards (YYYY-MM-DD) |
| `--until` | (none) | Show records up to this date, inclusive (YYYY-MM-DD) |
| `--status` | (all) | Filter by status: `posted`, `failed`, or `dry_run` |
| `--limit` | (none) | Maximum number of records to display |
| `--json` | off | Output raw JSON-lines |
| `--csv` | off | Output CSV |

**Prerequisite:** `[audit] enabled = true` must be set in `config.toml`. The command exits with an error if audit logging is disabled.

The default tabular output shows: timestamp, toot ID, platform, status, DOI, LLM backend used, summary character count, and Bluesky engagement (likes and reposts, if synced).

#### Audit record schema

Each line in `audit.jsonl` is a JSON object with exactly 22 fields:

| Field | Type | Description |
|-------|------|-------------|
| `timestamp` | ISO 8601 string | UTC time of the cross-post attempt |
| `toot_id` | string | Mastodon toot ID |
| `platform` | string | `"bluesky"` or `"linkedin"` |
| `status` | string | `"posted"`, `"failed"`, `"skipped"`, or `"dry_run"` |
| `enrichment_path` | list[string] | Enrichment stages applied to the first link |
| `pdf_stage_skipped` | bool | `true` when stage 2.5 skipped the PDF download (Crossref abstract was sufficient) |
| `llm_backend_used` | string or null | Summarization backend used (`"agy"`, `"lemonade"`, `"ollama"`, `"extractive"`; older rows can show `"gemini"`); null when the toot had no link |
| `llm_tokens` | int or null | Tokens of the summarization call, reported by the backend or estimated (see `llm_usage_is_estimated`); null when the toot had no link or the backend gave none |
| `llm_cost_usd` | float or null | Cost of the summarization call in USD; null when the toot had no link or the backend reports no cost (`agy` never does) |
| `llm_cost_currency` | string or null | Currency code the backend reported with the cost; null when it reported none |
| `llm_usage_is_estimated` | bool | `true` when `llm_tokens` is an estimate, not a backend count |
| `llm_cost_is_estimated` | bool | `true` when `llm_cost_usd` is an estimate |
| `abstract_chars` | int or null | Character count of the Crossref abstract, when available |
| `summary_chars` | int or null | Character count of the generated summary, when available |
| `doi` | string or null | DOI of the first link, when resolved |
| `link_type` | string or null | `"file"` or `"webpage"`; null when no link |
| `post_url` | string or null | URL of the created post on the target platform |
| `bluesky_likes` | int or null | Like count; null until `sync-engagement` runs |
| `bluesky_reposts` | int or null | Repost count; null until `sync-engagement` runs |
| `engagement_synced_at` | ISO 8601 or null | Last sync timestamp; null until `sync-engagement` runs |
| `hashtags` | list[string] | Hashtags present in the toot |
| `chunk_count` | int | Bluesky chunk count; 1 for LinkedIn and for results without a post |
