# Configuration Reference

All settings live in `config.toml` ([TOML](https://toml.io/) format). Copy
`scholarposter/data/config.example.toml` (`install.sh` does this for you) and edit
to match your setup.

---

## `[mastodon]`

| Key | Required | Description |
|-----|----------|-------------|
| `instance` | yes | Your Mastodon server URL, e.g. `https://fediscience.org` |
| `credentials_file` | yes | Path to `pytooter_usercred.secret` |

## `[platforms.<name>]`

One section per platform (`bluesky`, `linkedin`).

| Key | Default | Description |
|-----|---------|-------------|
| `enabled` | `true` | Set to `false` to disable |
| `include_source_link` | `true` | **Bluesky only.** Add a mammoth symbol (U+1F9A3) that links back to the original Mastodon post. Another platform that sets this key gets a warning at load: the key has no effect |

### `[platforms.<name>.filters]`

| Key | Default | Description |
|-----|---------|-------------|
| `skip_hashtags` | `[]` | Skip toots containing any of these (case-insensitive) |
| `skip_content_types` | `[]` | Skip toots matching these content types: `"sensitive"`, `"poll"`, `"media_only"`, `"reblog"`, `"reply"`, `"self_thread_reply"`, `"direct"`, `"private"`, `"unlisted"`, `"content_warning"`, `"mention"` |
| `require_hashtags` | `[]` | Only post toots with at least one of these hashtags; empty list posts everything |

See [filtering.md](filtering.md) for evaluation order, content type definitions, and hashtag rule behavior.

### `[platforms.<name>.media]`

| Key | Default | Description |
|-----|---------|-------------|
| `enabled` | `true` | Upload images when present; set `false` to suppress media |
| `max_image_size_kb` | `950` | Bluesky images are JPEG-resized to fit; the LinkedIn adapter uploads the original bytes and ignores this key |

### `[[platforms.<name>.hashtag_rules]]`

> **Bluesky only.** LinkedIn ignores this table if present, and the config load logs a warning.

Prepend a hashtag when the original toot contains specific trigger hashtags.

```toml
[[platforms.bluesky.hashtag_rules]]
add_hashtag = "EconSky"
if_any_hashtag = ["Economics", "GameTheory", "Labor"]
```

Multiple rules fire independently.

---

## `[enrichment.crossref]`

DOI metadata lookup via the Crossref API.

| Key | Default | Description |
|-----|---------|-------------|
| `enabled` | `true` | |
| `etiquette_email` | `""` | Your email for Crossref polite-pool access (recommended) |
| `cache_ttl_days` | `7` | Cache found DOIs for this many days. A 404 is cached for 7 days; a transient error is not cached |
| `timeout_seconds` | `5` | |

## `[enrichment.summarization]`

Paper/article summary generation. See [summarization.md](summarization.md) for
backend setup.

| Key | Default | Description |
|-----|---------|-------------|
| `enabled` | `true` | |
| `backends` | `["lemonade", "ollama", "agy", "extractive"]` | Ordered list of `"lemonade"`, `"ollama"`, `"agy"`, `"extractive"`; no duplicates; the first answer wins. The default list can send text to cloud `agy`: remove `"agy"` to stay local |
| `max_chars` | `150` | The longest summary. The model writes five versions of falling length and the longest one that fits wins. Only when no version fits, the shortest one ends at a word boundary with `…`. The link card then cuts the description to 150 graphemes (title: 70) |
| `prompt` | (academic summary prompt) | System prompt for LLM backends; default targets a one-sentence summary (~150 chars) for link card display |

`max_chars` controls the link card description length (visible on Bluesky and LinkedIn). The summary appears only in the link card description, not appended to the post text. A three-tiered priority determines the card content: DOI-enriched links use the Crossref abstract; file links (PDFs) use the AI summary; web pages use the OG description with AI summary as fallback. See [summarization.md](summarization.md) for details.

Backends are tried in list order; the first non-empty result wins. An old
`backend` key or `gemini` table is a config error (see
[summarization.md](summarization.md)).

### `[enrichment.summarization.agy]`

| Key | Default | Description |
|-----|---------|-------------|
| `model` | `""` | Model name passed to `agy` (empty = CLI default); e.g. `"gemini-4-hydrogen-low"` (list ids with `agy models`) |
| `timeout_seconds` | `90` | Timeout per `agy` call; cloud calls take 25 to 50 s |

### `[enrichment.summarization.lemonade]`

| Key | Default | Description |
|-----|---------|-------------|
| `model` | `"LFM3-1.7B-GGUF"` | Model ID (empty = auto-load best downloaded model) |
| `host` | `"http://127.0.0.1:13305"` | Lemonade server URL |
| `timeout_seconds` | `60` | Inference HTTP timeout |
| `ctx_size` | `32768` | Context window (tokens), sent with every request and used for auto-loads |
| `load_timeout_seconds` | `180` | Max seconds for model loading |
| `think_off` | `true` | Send `enable_thinking: false` so a reasoning model returns the summary only. Verified on LFM3 only: set `false` for a model that rejects the field |
| `preferred_models` | (see [summarization.md](summarization.md#lemonade-local-llm--preferred)) | Ordered model preference for auto-load; the first downloaded model in the list is selected |

### `[enrichment.summarization.ollama]`

| Key | Default | Description |
|-----|---------|-------------|
| `model` | `"hf.co/LiquidAI/LFM3-1.7B-GGUF:Q4_K_M"` | Ollama model name |
| `host` | `"http://localhost:11434"` | Ollama API endpoint |
| `timeout_seconds` | `30` | HTTP timeout |
| `num_ctx` | `32768` | Context window (tokens), sent as `options.num_ctx` |
| `think_off` | `true` | Send `think: false` so a reasoning model returns the summary only. Verified on LFM3 only: set `false` for a model that rejects the field |

### `[enrichment.summarization.extractive]`

| Key | Default | Description |
|-----|---------|-------------|
| `max_sentences` | `5` | Maximum sentences in extractive summary |

## `[enrichment.url_unshorten]`

| Key | Default | Description |
|-----|---------|-------------|
| `enabled` | `true` | Follow redirects to resolve shortened URLs |
| `timeout_seconds` | `10` | HTTP timeout per redirect step, in seconds |
| `max_redirects` | `5` | Maximum redirect hops before giving up |

## `[enrichment.progressive]`

| Key | Default | Description |
|-----|---------|-------------|
| `enabled` | `true` | Skip the PDF download stage for PDF links when Crossref already provides an abstract. Reduces bandwidth for papers whose DOI metadata is sufficient for summarization. |

## `[enrichment.thumbnail_fallback]`

Optional. The packaged example holds it as a commented block.

| Key | Default | Description |
|-----|---------|-------------|
| `enabled` | `true` | Draw a plain card when a link has no image |
| `width` | `1200` | Card width in pixels |
| `height` | `627` | Card height in pixels |
| `background_color` | `"#0A66C2"` | Card background color |
| `text_color` | `"#ffffff"` | Card text color |

---

## `[[notifications.backends]]`

Push notifications on posting failure. Configure any combination.

### ntfy (recommended)

```toml
[[notifications.backends]]
type = "ntfy"
topic = "scholarposter"
server = "https://ntfy.sh"
```

### Signal (via signal-cli REST API)

```toml
[[notifications.backends]]
type = "signal"
api_url = "http://localhost:8080"
phone_number = "+1234567890"
recipients = ["+0987654321"]
```

### Email (SMTP)

```toml
[[notifications.backends]]
type = "email"
smtp_host = "smtp.example.com"
smtp_port = 587
from_addr = "alerts@example.com"
to_addr = "you@example.com"
```

SMTP credentials via environment variables: `SMTP_USER` and `SMTP_PASSWORD`.
TLS is required, with certificate and host name verification, and there is no opt-out.
Port 465 uses implicit TLS (SMTP_SSL). Every other port must offer STARTTLS; if the
server does not, scholarposter raises before login and sends nothing. The discovery
digest (`--email-digest`, `digest_auto`) uses the same rule and the same first
usable `type = "email"` backend (one with `smtp_host`, `from_addr` and `to_addr`), so a
plain `localhost:25` relay no longer works. With no usable backend the digest falls back
to `localhost:25`.
ntfy and Signal notifiers log a warning on any HTTP 4xx/5xx response.

---

## `[logging]`

| Key | Default | Description |
|-----|---------|-------------|
| `level` | `"INFO"` | `DEBUG`, `INFO`, `WARNING`, `ERROR` |
| `file` | `"scholarposter.log"` | Log file path. A relative path resolves against the config directory; an absolute path stays as it is. An empty string turns the file off. Only `run` and `retry` write it, and `--dry-run` writes none. Every other command logs to stderr. Keep cron output out of this file (use `scholarposter.cron.log`, see [migration.md](migration.md#2-change-the-cron-log-file)) |
| `rotation` | `"10 MB"` | Rotate when file exceeds this size |
| `retention` | `"30 days"` | Delete logs older than this |

## `[state]`

| Key | Default | Description |
|-----|---------|-------------|
| `state_file` | `"state.json"` | Per-platform toot tracking |
| `cache_file` | `"cache.json"` | DOI/URL enrichment cache |
| `lock_file` | `"scholarposter.lock"` | One lock for every command that writes state: `run`, `retry`, `set-watermark`, `auth linkedin` and `sync-engagement` (it rewrites `audit.jsonl`). Do not delete it: the OS drops the lock when the process ends, so a crash leaves no stale lock |
| `bibliography_file` | `"bibliography.json"` | Bibliography of DOI-enriched posts |

State files are resolved relative to the directory containing `config.toml`, not the
working directory. This ensures all commands (`run`, `retry`, `status`, `bibliography`,
`enrich`, `discover`) read and write the same files regardless of where you invoke
scholarposter from. A missing config file stops `run`, `retry`, `status`, `bibliography`,
`enrich`, `discover`, `audit`, `sync-engagement`, `set-watermark` and `config validate` with
`Config not found` and exit 1: none of them falls back to the working directory or creates a
file there. All state files are written atomically (write to a temp file, then
rename) and created with `0o600` permissions; no partial write is visible to a
concurrent reader. Two more files appear in the same directory after the first `discover`
run with `cache_ttl_hours > 0`: `discovery_cache.json` and its lock file
`discovery_cache.json.lock`. Both are safe to delete. The cache rebuilds automatically, at
the cost of additional OpenAlex API calls. A `state.json` entry named `mastodon` holds
the date of the last revoked-token notice; `status` does not list it.

---

## `[audit]`

Records every cross-post attempt as a JSON line in a `.jsonl` file. Required by the
`audit` and `sync-engagement` commands. Disabled by default.

| Key | Default | Description |
|-----|---------|-------------|
| `enabled` | `false` | Write an audit record for each cross-post attempt |
| `file` | `"audit.jsonl"` | Log file path; resolved relative to the config directory |
| `rotation_max_mb` | `50` | Rotate the audit log when it exceeds this size in MB. On rotation, the existing file is renamed to `audit.YYYYMMDD-HHMMSS-ffffff.jsonl` and a fresh log begins. Set to `0` to disable rotation. |
| `retention_days` | `365` | On each `run`, delete audit records older than this many days. Set to `0` to retain records indefinitely. |

---

## `[discovery]`

Citation graph traversal via OpenAlex, run by the `discover` command. An old `enabled`
key in this section is ignored.

| Key | Default | Description |
|-----|---------|-------------|
| `modes` | `["cited-by", "cites"]` | Traversal modes to run by default; valid values: `"cited-by"`, `"cites"`, `"co-cited"`, `"all"`. `"all"` runs all three modes. The config loads with any value; `discover` exits 2 on an unknown name. |
| `limit` | `20` | Maximum number of candidates `discover` returns when `--limit` is not given; range 1-100 (the OpenAlex page size). A value above 100 loads as 100 and logs a warning. A value below 1 fails to load |
| `digest_email` | (none) | Email address for discovery digests; required when `--email-digest` is passed to `discover`. A newline in the value is a config error |
| `digest_auto` | `false` | Send a digest email automatically on every `discover` run when results are non-empty. Requires `digest_email` to be set; logs a warning and skips if absent. |
| `cache_ttl_hours` | `24` | Time-to-live for cached discovery results, in hours |

### `[discovery.ranking]`

Controls the composite score used to rank candidates. Candidates with higher scores appear first.

| Key | Default | Description |
|-----|---------|-------------|
| `oa_weight` | `1.2` | Multiplier applied to open-access papers in the composite score |
| `recency_half_life_years` | `2.0` | Exponential decay half-life for the recency component, in years; must be greater than 0. A paper with an unknown year counts as one half-life old (recency 0.5) with citation velocity over one year |

---

## Environment variables

scholarposter loads credentials from a `.env` file via python-dotenv. Store `.env` alongside `config.toml` with `chmod 600` permissions.

Which command reads what:

- `run`, `retry`, `status` and `sync-engagement` load `.env` from the config directory into the process environment. A variable that is already set in the shell wins.
- `auth linkedin` and `auth mastodon` read `.env` directly. They ignore the shell environment, so `LINKEDIN_CLIENT_ID`, `LINKEDIN_CLIENT_SECRET` and `MASTODON_INSTANCE` must sit in the file.
- Every other command (`enrich`, `discover`, `bibliography`, `audit`, `config`, `config-update`, `set-watermark`) does not load `.env`. `discover --email-digest` reads `SMTP_USER` and `SMTP_PASSWORD` from the process environment only.

| Variable | Required | Description |
|----------|----------|-------------|
| `MASTODON_INSTANCE` | managed by auth | Mastodon instance URL (auto-managed by `auth mastodon`) |
| `BLUESKY_EMAIL` | if Bluesky enabled | Bluesky account email |
| `BLUESKY_PASSWORD` | if Bluesky enabled | Bluesky app password (see [auth-bluesky.md](auth-bluesky.md)) |
| `LINKEDIN_CLIENT_ID` | if LinkedIn enabled | LinkedIn app Client ID (from Developer Portal) |
| `LINKEDIN_CLIENT_SECRET` | if LinkedIn enabled | LinkedIn app Client Secret |
| `LINKEDIN_ACCESS_TOKEN` | managed by auth | LinkedIn OAuth access token (auto-managed) |
| `LINKEDIN_OWNER_URN` | managed by auth | LinkedIn member URN, e.g. `urn:li:person:abc123` (auto-managed) |
| `LINKEDIN_TOKEN_EXPIRES_AT` | managed by auth | Access token expiry (ISO 8601, auto-managed) |
| `SMTP_USER` | no | SMTP username for email notifications |
| `SMTP_PASSWORD` | no | SMTP password for email notifications |
