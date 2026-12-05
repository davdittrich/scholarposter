# scholarposter

![Stars](https://img.shields.io/github/stars/davdittrich/scholarposter?style=flat-square)
![Forks](https://img.shields.io/github/forks/davdittrich/scholarposter?style=flat-square)
![License](https://img.shields.io/github/license/davdittrich/scholarposter?style=flat-square)
![Python](https://img.shields.io/badge/python-3.11+-blue?style=flat-square)
![Coverage](https://img.shields.io/badge/coverage-88%25-yellow?style=flat-square)

scholarposter cross-posts from Mastodon to Bluesky and LinkedIn. It resolves DOIs,
fetches Crossref abstracts, and builds link cards.

## Features

- **Cross-post** to Bluesky and LinkedIn with DOI metadata, link cards, and media attachments
- **Thread** long posts on Bluesky (grapheme-safe, AT Protocol compliant)
- **Filter** by hashtag, content type, or reblog status per platform
- **Summarize** shared papers into link card descriptions via Lemonade, Ollama, agy (cloud), or extractive fallback
- **Export** a BibTeX bibliography that grows automatically with each paper you share
- **Enrich** any URL from the terminal: DOI, title, abstract, summary
- **Discover** new papers matching your interests via OpenAlex
- **Notify** on failure via ntfy, Signal, or email

## How it works

Each `scholarposter run` picks up the oldest unprocessed Mastodon post, runs it through
a five-stage enrichment pipeline, and posts to the configured platforms.

```mermaid
flowchart TD
    A[Mastodon timeline] --> B[Fetch oldest unprocessed toot]
    B --> C{Filters pass?}
    C -->|no| D[Skip, advance state]
    C -->|yes| E[Enrichment pipeline]

    E --> E1[Unshorten URLs]
    E1 --> E1a[Classify link type]
    E1a -->|webpage| E3[OG tags + trafilatura body text]
    E1a -->|file| E4[PyMuPDF metadata + text]
    E3 & E4 --> E5[DOI detection from URL]
    E5 --> E6[Crossref lookup + cache]
    E6 --> E7{Summarize?}
    E7 -->|yes| E8[Fallback chain]
    E7 -->|no| F

    E8 --> S1[Lemonade]
    S1 -->|fail| S2[Ollama]
    S2 -->|fail| S3[agy CLI]
    S3 -->|fail| S4[Extractive]
    S1 & S2 & S3 & S4 --> F

    F[Enriched post] --> F1[Resolve card title + description]
    F1 --> G{Platform}
    G -->|Bluesky| H[Thread + facets + one link card per chunk]
    H --> H2[Optional link back to the toot]
    G -->|LinkedIn| I[Article card with best link]
    H2 & I --> J[Update state + bibliography]
```

---

## Installation

Requires Python 3.11+ and git.

```bash
git clone https://github.com/davdittrich/scholarposter.git scholarposter-src
cd scholarposter-src
./install.sh ~/scholarposter
```

The script creates a virtualenv, installs the package with its dependencies, and
downloads the nltk `punkt_tab` data that the extractive summarizer needs. It scaffolds
`config.toml` and `.env` from their examples, with mode 0600. Re-running the script
reinstalls the package in place and never overwrites `config.toml` or `.env`. It does
not upgrade dependencies beyond the floors in `pyproject.toml`.

Verify:

```bash
~/scholarposter/.venv/bin/scholarposter --help
```

The install script symlinks `scholarposter` to `~/.local/bin/`. If that directory is
not on your PATH, the script prints the line to add to your shell rc file. It never
edits the file itself.

### Upgrading

Pull the new source and run `./install.sh` again with the same destination. Then follow
[docs/migration.md](docs/migration.md). It lists the crontab edit, the files to delete,
and the config keys that changed.

### Post-install setup

- [ ] **Mastodon credentials**: run `scholarposter auth mastodon` (see [docs/auth-mastodon.md](docs/auth-mastodon.md))
- [ ] **Edit `config.toml`**: set the instance URL and the credentials file path
- [ ] **Bluesky credentials**: see [docs/auth-bluesky.md](docs/auth-bluesky.md)
- [ ] **LinkedIn credentials**: run `scholarposter auth linkedin` (see [docs/auth-linkedin.md](docs/auth-linkedin.md))
- [ ] **Summarization** (optional): see [docs/summarization.md](docs/summarization.md)

---

## Workflows

### Cross-posting

```bash
scholarposter run                      # all platforms
scholarposter run --platform bluesky   # single platform
scholarposter run --dry-run            # simulate without posting
```

Each invocation processes the oldest unprocessed post that passes your filters.
Schedule it with cron to work through your backlog. A post that fails still ends
the run with exit code 0; read `scholarposter status` or your notifications.
`--dry-run` writes no durable state and sends no alerts (the exact rule is in
[docs/commands.md](docs/commands.md#run)).

### Retrying a failed post

```bash
scholarposter retry --platform bluesky --toot-id 123456789
```

Fetches the toot by ID, enriches it again, and posts it to the given platform. Use it
for a Bluesky thread that failed midway: the next `run` does not repeat that toot.

### Checking status

```bash
scholarposter status
```

Shows last-posted toot ID, status, pending count, and last error per platform.

### Exporting your bibliography

Every successful post with a DOI automatically saves the paper's metadata (title,
authors, abstract, publication year) to `bibliography.json`.

```bash
scholarposter bibliography                          # BibTeX to stdout
scholarposter bibliography --format markdown        # Markdown reading list
scholarposter bibliography --format json            # JSON
scholarposter bibliography --output refs.bib        # write to file
```

### Enriching a URL

Look up metadata for any URL without posting:

```bash
scholarposter enrich https://arxiv.org/abs/2401.12345
scholarposter enrich https://doi.org/10.1234/foo --json
scholarposter enrich https://example.com/paper --no-summarize
```

Prints title, DOI, abstract, resolved URL, and summary.

### Discovering new papers

Traverse the OpenAlex citation graph using your bibliography as seed DOIs:

```bash
scholarposter discover                          # all modes from config
scholarposter discover --mode cited-by          # papers that cite your work
scholarposter discover --mode cites             # papers your work references
scholarposter discover --mode all               # cited-by + cites + co-cited
scholarposter discover --since 2025-01-01       # papers from 2025 onwards
scholarposter discover --limit 20               # top 20 suggestions
scholarposter discover --json                   # JSON output
scholarposter discover --wide                   # full-length titles
scholarposter discover --email-digest           # send digest to discovery.digest_email
```

Uses the OpenAlex polite pool; set `etiquette_email` in `[enrichment.crossref]`
for priority access. Excludes papers already in `bibliography.json`.

Results are ranked by a composite score: citation velocity × OA weight × recency
decay (configurable via `[discovery.ranking]`). Duplicate DOIs from different
modes are deduplicated, keeping the highest-scoring copy.

To receive an email digest, set `digest_email` in `[discovery]` and pass
`--email-digest`. Set `digest_auto = true` to send it automatically on every
non-empty run. The digest uses SMTP (defaults to `localhost:25`; uses the first
`[[notifications.backends]]` entry of `type = "email"` that sets `smtp_host`, `from_addr` and `to_addr`).
Subject: `scholarposter discovery digest — YYYY-MM-DD: N new candidates`. The digest
needs TLS (see [docs/configuration.md](docs/configuration.md#email-smtp)), and `discover`
reads `SMTP_USER` and `SMTP_PASSWORD` from the process environment only, not from `.env`.

### Querying the audit log

When `[audit] enabled = true`, every cross-post is recorded to `audit.jsonl`:

```bash
scholarposter audit                           # tabular summary
scholarposter audit --platform bluesky        # filter by platform
scholarposter audit --status failed           # filter by status
scholarposter audit --since 2026-01-01        # date range
scholarposter audit --json                    # raw JSON-lines output
scholarposter audit --csv                     # CSV for spreadsheets
scholarposter audit --limit 20                # first 20 matching records (oldest first)
```

### Syncing Bluesky engagement

After posting, fetch current like and repost counts from Bluesky and write
them back into `audit.jsonl` (requires `[audit] enabled = true`):

```bash
scholarposter sync-engagement                 # sync new posts; re-sync posts younger than 7 days
scholarposter sync-engagement --dry-run       # preview without writing
scholarposter sync-engagement --force         # also re-sync synced posts older than 7 days
```

Requires Bluesky credentials in `.env` (`BLUESKY_EMAIL` and `BLUESKY_PASSWORD`).
Only Bluesky records are synced. LinkedIn records are skipped. Bluesky records with handle-based post URLs (e.g., `bsky.app/profile/alice.bsky.social/…`) are resolved to DIDs automatically; records where resolution fails are counted as skipped.
Prints `Synced engagement for N posts (M skipped, K errors).`

### Validating configuration

```bash
scholarposter config validate
```

Prints parsed config with sensitive fields redacted.

### Updating configuration after upgrades

```bash
scholarposter config-update            # append new keys (commented out) to config.toml
scholarposter config-update --dry-run  # preview additions without writing
scholarposter config-update --diff     # show unified diff of proposed changes
```

Appends any keys present in the shipped example but absent from your `config.toml`, as commented-out lines at EOF. Safe to run repeatedly: each key is appended at most once.

---

## Global flags

Every command takes `--config PATH` (default `config.toml`). `run`, `status`, `retry`
and `set-watermark` also take `--verbose` and `--quiet`. The full option list and the
exit codes are in [docs/commands.md](docs/commands.md).

---

## Configuration

All settings live in `config.toml` ([TOML](https://toml.io/) format).
See [docs/configuration.md](docs/configuration.md) for the complete reference.

Key sections:

- `[mastodon]`: instance URL and credentials file
- `[platforms.bluesky]` and `[platforms.linkedin]`: per-platform filters, media, hashtag rules (see [docs/filtering.md](docs/filtering.md))
- `[enrichment]`: DOI lookup, summarization (4 backends), URL unshortening
- `[[notifications.backends]]`: failure alerts (ntfy, signal, email)
- `[logging]` and `[state]`: log rotation, state file paths
- `[audit]` and `[discovery]`: the audit log and paper discovery

State files (`state.json`, `cache.json`, `bibliography.json`, the lock file) and the
log file live in the directory that holds `config.toml`, so every command that finds
its config uses the same files from any working directory. See
[docs/configuration.md](docs/configuration.md#state) for the exceptions.

---

## Summarization

scholarposter generates a one-sentence summary (~150 characters) and places it in the
link card description on Bluesky and LinkedIn, not in the post text. The default
`backends` list tries `lemonade → ollama → agy → extractive`. `agy` sends the text to a
cloud service when both local backends fail: remove `"agy"` from `backends` to stay local.

A three-tiered priority determines each card's description: DOI-enriched links use
the Crossref abstract; file links (PDFs) use the AI summary; web pages use the OG
description with the AI summary as fallback. See
[docs/summarization.md](docs/summarization.md) for backend setup, card placement
details, and the link selection algorithm.

---

## Cron setup

```
crontab -e
```

```
*/30 * * * * /home/user/scholarposter/.venv/bin/scholarposter run --config /home/user/scholarposter/config.toml >> /home/user/scholarposter/scholarposter.cron.log 2>&1
```

`agy` and Lemonade require a `PATH` line at the top of your crontab:

```
PATH=/usr/local/bin:/usr/bin:/bin:/home/user/.local/bin
```

### Migrating an existing crontab (log file moved)

The program writes its own log to `scholarposter.log` in the config directory, so the
cron output goes to `scholarposter.cron.log`. An old crontab that redirects to
`scholarposter.log` needs a one-time edit. See
[docs/migration.md](docs/migration.md#2-change-the-cron-log-file) for the before and
after lines.

---

## Notifications

`run` sends one failure notice per failed platform. It sends none when the same error
repeats for the same toot, so a cron job does not repeat it every 30 minutes. `retry`
sends no failure notice. Two other alerts go to the same backends, at most once a day
each: a LinkedIn token with 7 whole days or fewer left, and a revoked Mastodon token.
Backends:

```toml
[[notifications.backends]]
type = "ntfy"
topic = "my-scholarposter-alerts"
server = "https://ntfy.sh"
```

Subscribe at `https://ntfy.sh/my-scholarposter-alerts` or install the ntfy app
([Android](https://play.google.com/store/apps/details?id=io.heckel.ntfy) /
[iOS](https://apps.apple.com/app/ntfy/id1625396347)).

See [docs/configuration.md](docs/configuration.md) for Signal and email backends.

---

## Architecture

```
scholarposter/
├── cli.py                  # Typer CLI: commands + auth sub-app
├── config.py               # Pydantic config models + TOML loading
├── models.py               # UnifiedPost, LinkType, card_description/card_title, PostResult
├── state.py                # JSON state/cache, file locking, bibliography
├── collector.py            # Mastodon toot fetching and HTML→text parsing
├── filters.py              # Hashtag/content-type filtering, hashtag rules
├── agy_client.py           # agy CLI subprocess backend for summarization
├── bibliography.py         # BibTeX and Markdown export formatting
├── doi_norm.py             # DOI normalisation shared by state, discovery and enrichment
├── data/
│   └── config.example.toml # Packaged example config (copied by install.sh)
├── audit/
│   ├── log.py              # Audit record builder
│   └── engagement.py       # Bluesky engagement sync
├── discovery/              # OpenAlex citation graph discovery
│   ├── __init__.py         #   CandidatePaper dataclass
│   ├── graph.py            #   cited_by / cites / co_cited traversal (httpx sync)
│   ├── cache.py            #   atomic TTL cache (discovery_cache.json)
│   ├── ranking.py          #   composite score + top-N ranking
│   └── digest.py           #   format_table + send_digest (SMTP)
├── env_writer.py           # Atomic .env read/write with 0600 permissions
├── auth/
│   ├── cli.py              # scholarposter auth linkedin | mastodon (OAuth sub-app)
│   ├── oauth.py            # LinkedIn token exchange and member URN lookup
│   └── callback.py         # Desktop HTTP callback server + headless paste
├── enrichment/
│   ├── pipeline.py         # 5-stage enrichment orchestrator
│   ├── url.py              # URL unshortening, content-type detection, link type classification
│   ├── html.py             # OG tag extraction, trafilatura body text
│   ├── pdf.py              # PyMuPDF metadata + pymupdf4llm text
│   ├── doi.py              # DOI regex detection + Crossref API lookup
│   ├── summarizer.py       # 4 backends: Lemonade, Ollama, agy CLI, extractive
│   └── media.py            # Image download, resize, JPEG conversion
├── adapters/
│   ├── base.py             # BaseAdapter ABC
│   ├── bluesky.py          # AT Protocol posting with threading + facets
│   └── linkedin.py         # Community Management API posting
└── notifications/
    ├── base.py             # BaseNotifier ABC
    ├── ntfy.py             # ntfy.sh push notifications
    ├── email.py            # SMTP email notifications
    └── signal.py           # signal-cli REST API notifications
```

---

## Troubleshooting

| Symptom | Cause | Fix |
|---------|-------|-----|
| `Another instance is already running` | Another `scholarposter` command holds `scholarposter.lock` | Wait for it to end (check with `ps aux \| grep scholarposter`). Do not delete the file: the OS drops the lock when the process exits, so a crash leaves no stale lock |
| `Could not acquire lock` from `sync-engagement` | `run` (or another command) holds `scholarposter.lock` | Retry after it ends; a crash leaves no stale lock, because the OS drops it |
| No posts, no errors | All toots processed | `scholarposter status` to check |
| `HTTP 401` on LinkedIn | Token expired (60-day TTL) | Re-run OAuth; see [docs/auth-linkedin.md](docs/auth-linkedin.md) |
| Summarization falls back to extractive | LLM backends unreachable | Check PATH; verify Lemonade/Ollama running; see [docs/summarization.md](docs/summarization.md) |
| `Summarizer: lemonade failed: ReadTimeout` on long papers | A reasoning model spends the call time on thinking tokens, or the model is slow | Keep `think_off = true` (the default) or raise `timeout_seconds` in `[enrichment.summarization.lemonade]`; see [docs/summarization.md](docs/summarization.md) |
| Images downsampled | Source larger than `max_image_size_kb` | Expected: Bluesky enforces a ~976 KB blob limit |
| `ModuleNotFoundError` | Wrong Python binary | Use full path: `.venv/bin/scholarposter` |
| `Config not found` | Missing config.toml | Run `install.sh`, or copy `scholarposter/data/config.example.toml` to `config.toml` |
| After upgrade, new features don't appear in config | Missing config keys | Run `scholarposter config-update` to append new options |
| `Missing BLUESKY_EMAIL or BLUESKY_PASSWORD env vars` | `.env` missing or not in the config directory | Verify that `.env` sits next to `config.toml` and holds both keys |
| `Config error: ...` | `config.toml` fails validation (for example an old `backend` key) | Fix the named key; see [docs/configuration.md](docs/configuration.md) |
| `bibliography.json is corrupt` | The file is invalid JSON or not a list | The original is moved to `bibliography.json.bak`, or stays in place when a `.bak` file exists; see [docs/commands.md](docs/commands.md#bibliography) |
| `LinkedIn token expired. Run: scholarposter auth linkedin` | A 401 marked the token as expired | Run `scholarposter auth linkedin` |
| `Mastodon token revoked` | App authorization removed | Re-run `scholarposter auth mastodon`; see [docs/auth-mastodon.md](docs/auth-mastodon.md) |

---

## Setting the crossposting watermark

Use `scholarposter set-watermark` to configure where crossposting begins (see [CLI Reference](docs/commands.md#set-watermark)):

```bash
scholarposter set-watermark --date 2026-01-15        # start after all toots before this date
scholarposter set-watermark --toot-id 113456789012345678  # start after a specific toot
scholarposter set-watermark --toot-url "https://mastodon.social/@you/113456789012345678"
scholarposter set-watermark --date 2026-01-15 --dry-run  # preview without writing
```

---

## Development

```bash
git clone https://github.com/davdittrich/scholarposter.git
cd scholarposter
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest
```

Run with coverage:

```bash
pytest --cov=scholarposter --cov-report=term-missing
```

## Repository Blueprint (EGM contracts)

High-altitude index of the per-package contracts. Each linked file lists Interface, Invariants and Side Effects for its directory.

### Subdirectories & System Boundaries

- scholarposter: [./scholarposter/README.md](./scholarposter/README.md) - Typer CLI cross-poster. Local modules `__main__`, `cli`, `collector`, `config`, `doi_norm`, `models`, `state`, `filters`, `bibliography`, `env_writer`, `agy_client`, plus the subpackages `adapters`, `audit`, `auth`, `discovery`, `enrichment` and `notifications`. Only `enrichment` has a contract file.
  - enrichment: [./scholarposter/enrichment/README.md](./scholarposter/enrichment/README.md) - `EnrichmentPipeline` and summarizer backends.

### Global Invariants

- `StateManager.lock` raises `RuntimeError` on contention (`scholarposter/state.py`), but no command calls it. Every command calls `acquire_lock()` instead: `run` and `retry` exit 0 on contention; `set-watermark` and `sync-engagement` exit 1; `auth linkedin` exits 2 after it saves the token (`scholarposter/cli.py`, `scholarposter/auth/cli.py`).
- State, cache, `bibliography.json` and `.env` writes are atomic and mode 0o600 (`StateManager._atomic_write`, `write_env`).
- Summarizer order is the `backends` list (default lemonade, ollama, agy, extractive); the first non-empty result wins, and an old `backend` key is a config error.
- Process rule, not enforced in code: a config field change updates `scholarposter/data/config.example.toml` in the same commit. Only the round-trip test `tests/test_config_update.py` checks that the example loads.

### Global Side Effects

- File I/O under the config directory (`state.json`, cache, `audit.jsonl`, `bibliography.json`, `scholarposter.lock`, `discovery_cache.json` and its `discovery_cache.json.lock`, `scholarposter.log`, `.env`, `pytooter_clientcred.secret`, `pytooter_usercred.secret`, and the `config.toml` rewrites by `config-update` and `auth mastodon`).
- Network: Mastodon API, Bluesky, LinkedIn, OpenAlex, Crossref, Lemonade, Ollama, SMTP, ntfy, Signal.
- Subprocesses: `agy` for cloud summaries; `lemonade` for model list and load (`enrichment/summarizer.py`).

### System Verification

- Run: `source .venv/bin/activate && pytest`
