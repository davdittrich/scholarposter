# data

## Overview
Package-data directory. It holds the shipped example configuration and an empty `__init__.py`; it has no Python symbols.

## Interface
- [config.example.toml] - shipped example config. [../cli.py:_load_example_config] reads it via `importlib.resources` from `scholarposter.data`; [../cli.py:config_update_cmd] uses it. `pyproject.toml` declares `scholarposter = ["data/*.toml"]` under `[tool.setuptools.package-data]`.

## Invariants
- The example must validate against `ScholarposterConfig` [tests/test_config_update.py:TestT41RoundTrip]. Project rule (CLAUDE.md): adding or removing a config field updates this file in the same commit.
- `config-update` proposes only keys present as live TOML in the example [cli.py:_collect_missing_keys]. Commented-out keys never propagate: `[enrichment.thumbnail_fallback]` and `hashtag_rules`. It redacts `_SENSITIVE_FIELDS` values [cli.py:_redact_toml_value].
- Known gaps (documented as-is):
  - `include_source_link` (`PlatformConfig`, default true) is absent for `[platforms.bluesky]` and `[platforms.linkedin]`, so `config-update` never offers it. `hashtag_rules` appears only as a Bluesky comment; `PlatformConfig` also accepts it for LinkedIn [config.py:PlatformConfig].
  - `[[notifications.backends]]` shows ntfy keys only. `NotificationBackendConfig` also has `api_url`, `phone_number`, `recipients` (signal) and `smtp_host`, `smtp_port` (587), `from_addr`, `to_addr` (email) [config.py:NotificationBackendConfig].
  - `[audit]` `rotation_max_mb` and `retention_days` are placeholders, not enforced [config.py:AuditConfig].
  - `discovery.digest_email = ""` while the model default is `None`; the validator accepts the empty string and the CLI treats a falsy value as unset [config.py:DiscoveryConfig] [cli.py].

## Side Effects
- None. `__init__.py` is empty.

## Verification
- Run: `source .venv/bin/activate && pytest`
