# audit

## Overview
Builds audit records for each cross-post attempt and back-fills Bluesky engagement counts into the JSON-lines audit file.

## Interface
- [log.py:build_audit_record] - `(toot_id, platform, post, result, dry_run) -> dict`. Re-exported by [__init__.py] as the only `__all__` entry.
- [engagement.py:sync_engagement] - `(audit_path, client, dry_run, force) -> (synced, skipped, errors)`.
- [engagement.py:parse_at_uri] - builds an AT URI from a `bsky.app/profile/<did>/post/<rkey>` URL; returns `None` for handle URLs or malformed input.

## Invariants
- `build_audit_record` always returns one dict with a fixed key set (timestamp, toot_id, platform, status, enrichment_path, pdf_stage_skipped, llm_*, abstract_chars, summary_chars, doi, link_type, post_url, bluesky_likes, bluesky_reposts, engagement_synced_at, hashtags, chunk_count) [log.py:build_audit_record].
- `dry_run=True` forces `status == "dry_run"` regardless of `result.status` [log.py:build_audit_record].
- Link fields come from the first link only (`post.links[0]`) [log.py:build_audit_record].
- Engagement fields are `None` at write time [log.py:build_audit_record].
- `sync_engagement` skips non-Bluesky records, records without `post_url`, and (without `force`) records with `engagement_synced_at` set [engagement.py:_process_record].
- A handle-based URL gets one DID resolution attempt before the record counts as skipped [engagement.py:_resolve_handle_to_at_uri].
- Likes and reposts use cursor pagination with `limit=100` [engagement.py:_fetch_likes] [engagement.py:_fetch_reposts].
- Rewrite is atomic: temp file `.jsonl.tmp` mode 0o600, record count check, then `os.replace`. Count mismatch deletes the temp file and raises `RuntimeError` [engagement.py:_write_records_atomically].
- `dry_run=True` never writes the file, but the likes, reposts and handle-resolution calls still run [engagement.py:sync_engagement].
- A malformed JSON line raises from `json.loads` before any processing, so no partial sync happens. A per-record fetch failure leaves that record unchanged and counts as `errors` [engagement.py:sync_engagement] [engagement.py:_process_record].
- `os.open` applies mode 0o600 only when it creates the temp file. A stale `.jsonl.tmp` keeps its old mode, and after `os.replace` the audit file takes the temp file's mode [engagement.py:_write_records_atomically].
- `pdf_stage_skipped` is true when `"stage_2.5_skip"` is in the first link's `enrichment_path` [log.py:build_audit_record].
- A missing audit file returns `(0, 0, 0)` [engagement.py:sync_engagement].

## Side Effects
- `sync_engagement` reads and rewrites `audit_path` and calls the Bluesky `app.bsky.feed.get_likes`, `get_reposted_by` and `identity.resolve_handle` endpoints via the injected client [engagement.py].
- `build_audit_record` has no I/O besides reading the clock [log.py].

## Verification
- Run: `source .venv/bin/activate && pytest`
