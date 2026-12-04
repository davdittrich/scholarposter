# discovery

## Overview
Citation-graph discovery of candidate papers through the OpenAlex REST API. It also ranks candidates, caches DOI resolutions, and formats and emails a digest.

## Interface
- [__init__.py:CandidatePaper] - dataclass (doi, openalex_id, title, year, cited_by_count, is_oa, source, mode, age_years).
- [graph.py:resolve_doi_to_openalex_id] - `(doi, email, client, cache=None, cache_ttl_hours=24) -> Optional[str]`.
- [graph.py:cited_by], [graph.py:cites], [graph.py:co_cited] - `(dois, config, email, client, bibliography_dois=None, cache=None) -> list[CandidatePaper]`.
- [ranking.py:score] - `velocity * oa * recency` with `velocity = cited_by_count / max(1, age_years)`.
- [ranking.py:rank] - `(papers, config, limit)`; dedupes by DOI keeping the best score, sorts descending, returns top `limit`.
- [cache.py:DiscoveryCache] - `get(key)`, `set(key, value, ttl_hours)`.
- [digest.py:format_table] - plain-text listing, two lines per paper (no column layout); titles cut at 40 chars unless `wide=True`. Line 2 shows an `[OA]` tag for open access and `????` when `year` is falsy.
- [digest.py:send_digest] - `(papers, config, digest_date, *, smtp_host="localhost", smtp_port=25, from_addr="scholarposter@localhost")`.
- Consumed by [../cli.py:discover].

## Invariants
- `User-Agent` is `scholarposter/1.0 (mailto:<email>)`; CR and LF are removed from the email first [graph.py:_make_headers] [graph.py:_strip_injections].
- `resolve_doi_to_openalex_id` returns `None` on non-200 responses, exceptions, a 200 with empty or missing `id`, and a cache hit without an `openalex_id` key. Only a non-empty result is cached [graph.py].
- Candidate `mode` is `"cited-by"`, `"cites"` or `"co-cited"` [graph.py:cited_by] [graph.py:cites] [graph.py:co_cited]. The `CandidatePaper.mode` comment lists only the first two [__init__.py:CandidatePaper].
- `co_cited` caps `per_page` at `min(config.limit, 50)` for the citing-works request. It batch-fetches only the top `min(len(top_ids), config.limit * 2)` co-cited IDs with `per_page = min(len(batch), 200)` [graph.py:co_cited].
- `co_cited` does not cache or count a seed that fails to resolve. A non-200 batch response silently returns `[]`; a batch exception logs a warning and returns `[]` [graph.py:co_cited].
- Candidates whose DOI is in `bibliography_dois` are dropped in `cited_by`, `cites` and `co_cited` [graph.py].
- `cites` reads only `referenced_works[: config.limit]`; its `cache` parameter is unused [graph.py:cites].
- `send_digest` sends over plain SMTP: no TLS, no login. The subject is `scholarposter discovery digest — {digest_date}: {n} new candidates` [digest.py:send_digest].
- `send_digest` removes CR and LF from `digest_email`, validates it with `parseaddr`, and raises `ValueError` on an invalid address before any SMTP connection opens [digest.py:send_digest].
- Cache entries expire at `expires_at`; `set` prunes expired entries first [cache.py:DiscoveryCache].
- Cache write uses a `.json.lock` file with non-blocking `flock`; on contention it logs a warning and skips the write. File mode is 0o600; the write goes through a temp file and `os.replace` [cache.py:DiscoveryCache._write_atomic].
- A file with invalid JSON or an OS read error reads as empty [cache.py:DiscoveryCache._read]. Valid JSON that is not an object (e.g. a list) is returned as is. `_prune` calls `fromisoformat` unguarded, so one malformed `expires_at` raises `ValueError` in `set` [cache.py:DiscoveryCache._prune].

## Side Effects
- HTTPS GETs to `https://api.openalex.org` [graph.py:_OPENALEX_BASE].
- Reads and writes the cache JSON file and its `.lock` and `.tmp` neighbours [cache.py].
- SMTP send with 10 s timeout [digest.py:send_digest].

## Verification
- Run: `source .venv/bin/activate && pytest`
