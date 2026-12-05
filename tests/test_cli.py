"""Tests for scholarposter.cli"""
import os
import stat
import pytest
from pathlib import Path
from typer.testing import CliRunner
from unittest.mock import patch, MagicMock, call
from datetime import datetime, timezone

from scholarposter.cli import app, _redact, _build_notifiers, _print_masked_config
from scholarposter.config import NotificationBackendConfig
from scholarposter.models import PostResult, PostStatus

runner = CliRunner()

# ---------------------------------------------------------------------------
# Helper: minimal config TOML content
# ---------------------------------------------------------------------------

_BASE_TOML = (
    '[mastodon]\n'
    'instance="https://fediscience.org"\n'
    'credentials_file="test.secret"\n'
)

_BSKY_TOML = (
    '[mastodon]\n'
    'instance="https://fediscience.org"\n'
    'credentials_file="test.secret"\n'
    '\n'
    '[platforms.bluesky]\n'
    'enabled=true\n'
)


# ---------------------------------------------------------------------------
# _redact — pure function, no loguru needed
# ---------------------------------------------------------------------------

class TestRedact:
    def test_redacts_bearer_token(self):
        msg = "Authorization: Bearer abc123secret"
        assert "abc123secret" not in _redact(msg)
        assert "Bearer [REDACTED]" in _redact(msg)

    def test_redacts_password_param(self):
        msg = "login password=mySecret123 failed"
        result = _redact(msg)
        assert "mySecret123" not in result
        assert "password=[REDACTED]" in result

    def test_redacts_token_param(self):
        msg = "token=AQXblah123 expired"
        result = _redact(msg)
        assert "AQXblah123" not in result

    def test_redacts_secret_param(self):
        msg = "secret=s3cr3t!"
        result = _redact(msg)
        assert "s3cr3t!" not in result

    def test_leaves_safe_text_unchanged(self):
        msg = "Posting toot 123 to bluesky"
        assert _redact(msg) == msg

    def test_case_insensitive_param_redaction(self):
        msg = "Password=hunter2"
        result = _redact(msg)
        assert "hunter2" not in result


# ---------------------------------------------------------------------------
# _build_notifiers
# ---------------------------------------------------------------------------

class TestBuildNotifiers:
    def test_ntfy_backend_created(self):
        cfg = [NotificationBackendConfig(type="ntfy", topic="my-topic")]
        notifiers = _build_notifiers(cfg)
        assert len(notifiers) == 1
        from scholarposter.notifications.ntfy import NtfyNotifier
        assert isinstance(notifiers[0], NtfyNotifier)

    def test_ntfy_uses_custom_server(self):
        cfg = [NotificationBackendConfig(type="ntfy", topic="t", server="https://custom.ntfy")]
        notifiers = _build_notifiers(cfg)
        assert notifiers[0]._server == "https://custom.ntfy"

    def test_ntfy_defaults_to_ntfysh(self):
        cfg = [NotificationBackendConfig(type="ntfy", topic="t")]
        notifiers = _build_notifiers(cfg)
        assert "ntfy.sh" in notifiers[0]._server

    def test_ntfy_without_topic_skipped(self):
        cfg = [NotificationBackendConfig(type="ntfy")]
        notifiers = _build_notifiers(cfg)
        assert len(notifiers) == 0

    def test_unknown_type_skipped(self):
        cfg = [NotificationBackendConfig(type="carrier_pigeon")]
        notifiers = _build_notifiers(cfg)
        assert len(notifiers) == 0

    def test_signal_type_skipped_without_required_fields(self):
        cfg = [NotificationBackendConfig(type="signal")]
        notifiers = _build_notifiers(cfg)
        assert len(notifiers) == 0

    def test_email_type_skipped_without_required_fields(self):
        cfg = [NotificationBackendConfig(type="email")]
        notifiers = _build_notifiers(cfg)
        assert len(notifiers) == 0

    def test_signal_backend_created_with_config(self):
        cfg = [NotificationBackendConfig(
            type="signal", api_url="http://localhost:8080",
            phone_number="+1234567890", recipients=["+0987654321"],
        )]
        notifiers = _build_notifiers(cfg)
        assert len(notifiers) == 1
        from scholarposter.notifications.signal import SignalNotifier
        assert isinstance(notifiers[0], SignalNotifier)

    def test_email_backend_created_with_config(self):
        cfg = [NotificationBackendConfig(
            type="email", smtp_host="smtp.test",
            from_addr="a@b.com", to_addr="c@d.com",
        )]
        notifiers = _build_notifiers(cfg)
        assert len(notifiers) == 1
        from scholarposter.notifications.email import EmailNotifier
        assert isinstance(notifiers[0], EmailNotifier)

    def test_unknown_type_warning_message(self):
        from loguru import logger
        messages = []
        lid = logger.add(lambda m: messages.append(m.record["message"]), level="WARNING")
        try:
            _build_notifiers([NotificationBackendConfig(type="fax_machine")])
        finally:
            logger.remove(lid)
        assert any("Unknown notification backend type" in m for m in messages)

    def test_empty_backends_returns_empty(self):
        assert _build_notifiers([]) == []


# ---------------------------------------------------------------------------
# .env permission check
# ---------------------------------------------------------------------------

class TestEnvPermissions:
    def test_world_readable_env_triggers_warning(self, tmp_path, capfd):
        env_file = tmp_path / ".env"
        env_file.write_text('BLUESKY_EMAIL="x@example.com"\n')
        env_file.chmod(0o644)

        from scholarposter.cli import _check_env_permissions
        messages = []
        from loguru import logger
        lid = logger.add(lambda m: messages.append(m.record["message"]), level="WARNING")
        try:
            _check_env_permissions(None, env_file)
        finally:
            logger.remove(lid)
        assert any("unsafe" in m or "600" in m for m in messages)

    def test_secure_env_no_warning(self, tmp_path):
        env_file = tmp_path / ".env"
        env_file.write_text('BLUESKY_EMAIL="x@example.com"\n')
        env_file.chmod(0o600)

        from scholarposter.cli import _check_env_permissions
        messages = []
        from loguru import logger
        lid = logger.add(lambda m: messages.append(m.record["message"]), level="WARNING")
        try:
            _check_env_permissions(None, env_file)
        finally:
            logger.remove(lid)
        assert not any("unsafe" in m or "chmod" in m for m in messages)

    def test_missing_env_no_error(self, tmp_path):
        from scholarposter.cli import _check_env_permissions
        from loguru import logger
        messages = []
        lid = logger.add(lambda m: messages.append(m.record["message"]), level="WARNING")
        try:
            _check_env_permissions(None, tmp_path / ".env")  # must not raise
        finally:
            logger.remove(lid)
        assert messages == []


# ---------------------------------------------------------------------------
# Enrichment pipeline wired in run()
# ---------------------------------------------------------------------------

class TestEnrichmentWired:
    def test_pipeline_enrich_called_before_dispatch(self, tmp_path):
        config_file = tmp_path / "config.toml"
        config_file.write_text(_BSKY_TOML)

        mock_post = MagicMock()
        mock_post.source_id = "123"
        mock_post.hashtags = []
        mock_enriched = MagicMock()
        mock_enriched.source_id = "123"
        mock_enriched.hashtags = []

        with (
            patch("scholarposter.cli.Mastodon"),
            patch("scholarposter.cli.MastodonCollector") as mock_col_cls,
            patch("scholarposter.cli.StateManager") as mock_state_cls,
            patch("scholarposter.cli.EnrichmentPipeline") as mock_pipe_cls,
            patch("scholarposter.cli.evaluate_filters") as mock_filter,
            patch("scholarposter.cli._dispatch_post") as mock_dispatch,
        ):
            mock_state = MagicMock()
            mock_state.acquire_lock.return_value = True
            mock_state.get_since_id.return_value = None
            mock_state_cls.from_config.return_value = mock_state

            mock_collector = MagicMock()
            mock_collector.fetch_unprocessed.return_value = [mock_post]
            mock_col_cls.return_value = mock_collector

            mock_pipeline = MagicMock()
            mock_pipeline.enrich.return_value = mock_enriched
            mock_pipe_cls.return_value = mock_pipeline

            call_order = []
            mock_filter.side_effect = lambda p, f: (
                call_order.append("filter"), MagicMock(passed=True)
            )[1]
            mock_pipeline.enrich.side_effect = lambda p: (
                call_order.append("enrich"), mock_enriched
            )[1]
            mock_dispatch.return_value = PostResult(platform="bluesky", status=PostStatus.POSTED)

            result = runner.invoke(app, ["run", "--config", str(config_file)])

        mock_pipeline.enrich.assert_called_once()
        mock_dispatch.assert_called_once()
        # Ensure dispatch received the enriched post
        assert mock_dispatch.call_args[0][1] is mock_enriched
        # FR-8: filter must evaluate BEFORE enrichment
        assert call_order.index("filter") < call_order.index("enrich")


# ---------------------------------------------------------------------------
# Notification dispatch
# ---------------------------------------------------------------------------

class TestNotificationDispatch:
    def _make_mocks(self, tmp_path, post_status=PostStatus.FAILED):
        config_file = tmp_path / "config.toml"
        config_file.write_text(
            _BSKY_TOML
            + '\n[[notifications.backends]]\ntype="ntfy"\ntopic="alerts"\n'
        )

        mock_post = MagicMock()
        mock_post.source_id = "123"
        mock_post.hashtags = []

        return config_file, mock_post

    def test_notifier_called_on_failed(self, tmp_path):
        config_file, mock_post = self._make_mocks(tmp_path)

        mock_notifier = MagicMock()

        with (
            patch("scholarposter.cli.Mastodon"),
            patch("scholarposter.cli.MastodonCollector") as mock_col_cls,
            patch("scholarposter.cli.StateManager") as mock_state_cls,
            patch("scholarposter.cli.EnrichmentPipeline") as mock_pipe_cls,
            patch("scholarposter.cli.evaluate_filters") as mock_filter,
            patch("scholarposter.cli._dispatch_post") as mock_dispatch,
            patch("scholarposter.cli._build_notifiers", return_value=[mock_notifier]),
        ):
            mock_state = MagicMock()
            mock_state.acquire_lock.return_value = True
            mock_state.get_since_id.return_value = None
            mock_state_cls.from_config.return_value = mock_state

            mock_collector = MagicMock()
            mock_collector.fetch_unprocessed.return_value = [mock_post]
            mock_col_cls.return_value = mock_collector

            mock_pipe = MagicMock()
            mock_pipe.enrich.return_value = mock_post
            mock_pipe_cls.return_value = mock_pipe

            mock_filter.return_value = MagicMock(passed=True)
            mock_dispatch.return_value = PostResult(
                platform="bluesky", status=PostStatus.FAILED, error="boom"
            )

            runner.invoke(app, ["run", "--config", str(config_file)])

        mock_notifier.notify.assert_called_once_with("bluesky", "123", "boom")

    def test_notifier_not_called_on_success(self, tmp_path):
        config_file, mock_post = self._make_mocks(tmp_path)
        mock_notifier = MagicMock()

        with (
            patch("scholarposter.cli.Mastodon"),
            patch("scholarposter.cli.MastodonCollector") as mock_col_cls,
            patch("scholarposter.cli.StateManager") as mock_state_cls,
            patch("scholarposter.cli.EnrichmentPipeline") as mock_pipe_cls,
            patch("scholarposter.cli.evaluate_filters") as mock_filter,
            patch("scholarposter.cli._dispatch_post") as mock_dispatch,
            patch("scholarposter.cli._build_notifiers", return_value=[mock_notifier]),
        ):
            mock_state = MagicMock()
            mock_state.acquire_lock.return_value = True
            mock_state.get_since_id.return_value = None
            mock_state_cls.from_config.return_value = mock_state

            mock_collector = MagicMock()
            mock_collector.fetch_unprocessed.return_value = [mock_post]
            mock_col_cls.return_value = mock_collector

            mock_pipe = MagicMock()
            mock_pipe.enrich.return_value = mock_post
            mock_pipe_cls.return_value = mock_pipe

            mock_filter.return_value = MagicMock(passed=True)
            mock_dispatch.return_value = PostResult(
                platform="bluesky", status=PostStatus.POSTED, post_url="https://bsky.app/..."
            )

            runner.invoke(app, ["run", "--config", str(config_file)])

        mock_notifier.notify.assert_not_called()


# ---------------------------------------------------------------------------
# CLI help / subcommand existence
# ---------------------------------------------------------------------------

class TestCliHelp:
    def test_help_works(self):
        result = runner.invoke(app, ["--help"])
        assert result.exit_code == 0

    def test_run_help(self):
        result = runner.invoke(app, ["run", "--help"])
        assert result.exit_code == 0
        assert "--dry-run" in result.output

    def test_run_has_platform_option(self):
        result = runner.invoke(app, ["run", "--help"])
        assert "--platform" in result.output

    def test_run_has_verbose_option(self):
        result = runner.invoke(app, ["run", "--help"])
        assert "--verbose" in result.output

    def test_run_has_quiet_option(self):
        result = runner.invoke(app, ["run", "--help"])
        assert "--quiet" in result.output

    def test_retry_subcommand_exists(self):
        result = runner.invoke(app, ["retry", "--help"])
        assert result.exit_code == 0
        assert "--toot-id" in result.output

    def test_config_subcommand_exists(self):
        result = runner.invoke(app, ["config", "--help"])
        assert result.exit_code == 0

    def test_status_subcommand_exists(self):
        result = runner.invoke(app, ["status", "--help"])
        assert result.exit_code == 0


class TestCliRun:
    def test_invalid_platform_rejected(self, tmp_path):
        config_file = tmp_path / "config.toml"
        config_file.write_text(_BASE_TOML)
        result = runner.invoke(app, ["run", "--platform", "invalid_platform", "--config", str(config_file)])
        assert result.exit_code != 0

    def test_dry_run_flag_accepted(self, tmp_path):
        config_file = tmp_path / "config.toml"
        config_file.write_text(_BASE_TOML)
        with (
            patch("scholarposter.cli.Mastodon") as mock_mastodon_cls,
            patch("scholarposter.cli.MastodonCollector") as mock_collector_cls,
            patch("scholarposter.cli.StateManager") as mock_state_cls,
            patch("scholarposter.cli.EnrichmentPipeline"),
        ):
            mock_mastodon = MagicMock()
            mock_mastodon_cls.return_value = mock_mastodon
            mock_collector = MagicMock()
            mock_collector.fetch_unprocessed.return_value = []
            mock_collector_cls.return_value = mock_collector
            mock_state = MagicMock()
            mock_state.acquire_lock.return_value = True
            mock_state.get_since_id.return_value = None
            mock_state_cls.from_config.return_value = mock_state

            result = runner.invoke(app, ["run", "--dry-run", "--config", str(config_file)])
            assert result.exit_code in (0, 1)

    def test_run_exits_zero_when_lock_held(self, tmp_path):
        config_file = tmp_path / "config.toml"
        config_file.write_text(_BASE_TOML)
        with (
            patch("scholarposter.cli.StateManager") as mock_state_cls,
        ):
            mock_state = MagicMock()
            mock_state.acquire_lock.return_value = False  # lock held
            mock_state_cls.from_config.return_value = mock_state
            result = runner.invoke(app, ["run", "--config", str(config_file)])
        assert result.exit_code == 0

    def test_run_writes_log_next_to_config_not_in_cwd(self, tmp_path, monkeypatch):
        conf_dir, cwd_dir = tmp_path / "a", tmp_path / "b"
        conf_dir.mkdir()
        cwd_dir.mkdir()
        config_file = conf_dir / "config.toml"
        config_file.write_text(_BASE_TOML)
        monkeypatch.chdir(cwd_dir)
        with (
            patch("scholarposter.cli.StateManager") as mock_state_cls,
        ):
            mock_state_cls.from_config.return_value.acquire_lock.return_value = False
            result = runner.invoke(app, ["run", "--config", str(config_file)])
        assert result.exit_code == 0
        assert (conf_dir / "scholarposter.log").exists()
        assert not (cwd_dir / "scholarposter.log").exists()

    def test_mastodon_me_not_called_when_no_enabled_platforms(self, tmp_path):
        config_file = tmp_path / "config.toml"
        config_file.write_text(
            '[mastodon]\ninstance="https://fediscience.org"\ncredentials_file="t.secret"\n'
            '\n[platforms.bluesky]\nenabled=false\n'
        )
        with (
            patch("scholarposter.cli.Mastodon") as mock_mastodon_cls,
            patch("scholarposter.cli.StateManager") as mock_state_cls,
            patch("scholarposter.cli.EnrichmentPipeline"),
        ):
            mock_mastodon = MagicMock()
            mock_mastodon_cls.return_value = mock_mastodon
            mock_state = MagicMock()
            mock_state.acquire_lock.return_value = True
            mock_state_cls.from_config.return_value = mock_state
            runner.invoke(app, ["run", "--config", str(config_file)])
        mock_mastodon.me.assert_not_called()

    def test_run_sets_last_posted_at_on_success(self, tmp_path):
        config_file = tmp_path / "config.toml"
        config_file.write_text(_BSKY_TOML)
        mock_post = MagicMock()
        mock_post.source_id = "123"
        mock_post.hashtags = []
        with (
            patch("scholarposter.cli.Mastodon"),
            patch("scholarposter.cli.MastodonCollector") as mock_col_cls,
            patch("scholarposter.cli.StateManager") as mock_state_cls,
            patch("scholarposter.cli.EnrichmentPipeline") as mock_pipe_cls,
            patch("scholarposter.cli.evaluate_filters") as mock_filter,
            patch("scholarposter.cli._dispatch_post") as mock_dispatch,
        ):
            mock_state = MagicMock()
            mock_state.acquire_lock.return_value = True
            mock_state.get_since_id.return_value = None
            mock_state_cls.from_config.return_value = mock_state
            mock_col_cls.return_value.fetch_unprocessed.return_value = [mock_post]
            mock_pipe_cls.return_value.enrich.return_value = mock_post
            mock_filter.return_value = MagicMock(passed=True)
            mock_dispatch.return_value = PostResult(platform="bluesky", status=PostStatus.POSTED, post_url="https://bsky.app/p/1")
            runner.invoke(app, ["run", "--config", str(config_file)])
        ps_arg = mock_state.update_platform_state.call_args[0][1]
        assert ps_arg.last_posted_at is not None

    def test_run_no_last_posted_at_on_failure(self, tmp_path):
        config_file = tmp_path / "config.toml"
        config_file.write_text(_BSKY_TOML)
        mock_post = MagicMock()
        mock_post.source_id = "123"
        mock_post.hashtags = []
        with (
            patch("scholarposter.cli.Mastodon"),
            patch("scholarposter.cli.MastodonCollector") as mock_col_cls,
            patch("scholarposter.cli.StateManager") as mock_state_cls,
            patch("scholarposter.cli.EnrichmentPipeline") as mock_pipe_cls,
            patch("scholarposter.cli.evaluate_filters") as mock_filter,
            patch("scholarposter.cli._dispatch_post") as mock_dispatch,
        ):
            mock_state = MagicMock()
            mock_state.acquire_lock.return_value = True
            mock_state.get_since_id.return_value = None
            mock_state_cls.from_config.return_value = mock_state
            mock_col_cls.return_value.fetch_unprocessed.return_value = [mock_post]
            mock_pipe_cls.return_value.enrich.return_value = mock_post
            mock_filter.return_value = MagicMock(passed=True)
            mock_dispatch.return_value = PostResult(platform="bluesky", status=PostStatus.FAILED, error="boom")
            runner.invoke(app, ["run", "--config", str(config_file)])
        ps_arg = mock_state.update_platform_state.call_args[0][1]
        assert "last_posted_at" not in ps_arg.model_fields_set


# ---------------------------------------------------------------------------
# retry command
# ---------------------------------------------------------------------------

class TestRetryCommand:
    def test_retry_requires_platform(self, tmp_path):
        config_file = tmp_path / "config.toml"
        config_file.write_text(_BSKY_TOML)
        result = runner.invoke(app, ["retry", "--config", str(config_file), "--toot-id", "123"])
        assert result.exit_code != 0

    def test_retry_requires_toot_id(self, tmp_path):
        config_file = tmp_path / "config.toml"
        config_file.write_text(_BSKY_TOML)
        result = runner.invoke(app, ["retry", "--config", str(config_file), "--platform", "bluesky"])
        assert result.exit_code != 0

    def test_retry_invalid_platform_rejected(self, tmp_path):
        config_file = tmp_path / "config.toml"
        config_file.write_text(_BSKY_TOML)
        result = runner.invoke(app, [
            "retry", "--config", str(config_file),
            "--platform", "twitter", "--toot-id", "123",
        ])
        assert result.exit_code != 0

    def test_retry_fetches_toot_by_id_and_dispatches(self, tmp_path):
        config_file = tmp_path / "config.toml"
        config_file.write_text(_BSKY_TOML)

        mock_raw_toot = {"id": "999", "content": "<p>Hi</p>", "tags": [], "media_attachments": [], "created_at": "2024-01-01T00:00:00Z"}
        mock_post = MagicMock()
        mock_post.source_id = "999"
        mock_post.hashtags = []

        with (
            patch("scholarposter.cli.Mastodon") as mock_mastodon_cls,
            patch("scholarposter.cli.MastodonCollector") as mock_col_cls,
            patch("scholarposter.cli.StateManager") as mock_state_cls,
            patch("scholarposter.cli.EnrichmentPipeline") as mock_pipe_cls,
            patch("scholarposter.cli._dispatch_post") as mock_dispatch,
        ):
            mock_mastodon = MagicMock()
            mock_mastodon.status.return_value = mock_raw_toot
            mock_mastodon_cls.return_value = mock_mastodon

            mock_collector = MagicMock()
            mock_collector.toot_to_unified_post.return_value = mock_post
            mock_col_cls.return_value = mock_collector

            mock_state = MagicMock()
            mock_state.acquire_lock.return_value = True
            mock_state_cls.from_config.return_value = mock_state

            mock_pipe = MagicMock()
            mock_pipe.enrich.return_value = mock_post
            mock_pipe_cls.return_value = mock_pipe

            mock_dispatch.return_value = PostResult(
                platform="bluesky", status=PostStatus.POSTED, post_url="https://bsky.app/p/1"
            )

            result = runner.invoke(app, [
                "retry", "--config", str(config_file),
                "--platform", "bluesky", "--toot-id", "999",
            ])

        mock_mastodon.status.assert_called_once_with(999)
        mock_collector.toot_to_unified_post.assert_called_once_with(mock_raw_toot)
        mock_dispatch.assert_called_once()

    def test_retry_only_updates_specified_platform_state(self, tmp_path):
        config_file = tmp_path / "config.toml"
        config_file.write_text(_BSKY_TOML)

        mock_post = MagicMock()
        mock_post.source_id = "999"

        with (
            patch("scholarposter.cli.Mastodon") as mock_mastodon_cls,
            patch("scholarposter.cli.MastodonCollector") as mock_col_cls,
            patch("scholarposter.cli.StateManager") as mock_state_cls,
            patch("scholarposter.cli.EnrichmentPipeline") as mock_pipe_cls,
            patch("scholarposter.cli._dispatch_post") as mock_dispatch,
        ):
            mock_mastodon = MagicMock()
            mock_mastodon.status.return_value = {}
            mock_mastodon_cls.return_value = mock_mastodon

            mock_collector = MagicMock()
            mock_collector.toot_to_unified_post.return_value = mock_post
            mock_col_cls.return_value = mock_collector

            mock_state = MagicMock()
            mock_state.acquire_lock.return_value = True
            mock_state_cls.from_config.return_value = mock_state
            mock_state.get_since_id.return_value = None

            mock_pipe = MagicMock()
            mock_pipe.enrich.return_value = mock_post
            mock_pipe_cls.return_value = mock_pipe

            mock_dispatch.return_value = PostResult(
                platform="bluesky", status=PostStatus.POSTED
            )

            runner.invoke(app, [
                "retry", "--config", str(config_file),
                "--platform", "bluesky", "--toot-id", "999",
            ])

        # Only bluesky state update should have been called
        update_calls = mock_state.update_platform_state.call_args_list
        assert len(update_calls) == 1
        assert update_calls[0][0][0] == "bluesky"

    def test_retry_command_retries_on_transient_error(self, tmp_path):
        """retry command auto-retries up to 2x when result.retryable=True (e.g. ECONNRESET)."""
        config_file = tmp_path / "config.toml"
        config_file.write_text(_BSKY_TOML)

        mock_post = MagicMock()
        mock_post.source_id = "999"
        mock_post.hashtags = []

        transient = PostResult(platform="bluesky", status=PostStatus.FAILED, error="[Errno 104] Connection reset by peer", retryable=True)
        success = PostResult(platform="bluesky", status=PostStatus.POSTED, post_url="https://bsky.app/p/1")

        with (
            patch("scholarposter.cli.Mastodon") as mock_mastodon_cls,
            patch("scholarposter.cli.MastodonCollector") as mock_col_cls,
            patch("scholarposter.cli.StateManager") as mock_state_cls,
            patch("scholarposter.cli.EnrichmentPipeline") as mock_pipe_cls,
            patch("scholarposter.cli._dispatch_post") as mock_dispatch,
            patch("scholarposter.cli.time.sleep"),
        ):
            mock_mastodon = MagicMock()
            mock_mastodon.status.return_value = {}
            mock_mastodon_cls.return_value = mock_mastodon
            mock_collector = MagicMock()
            mock_collector.toot_to_unified_post.return_value = mock_post
            mock_col_cls.return_value = mock_collector
            mock_state = MagicMock()
            mock_state.acquire_lock.return_value = True
            mock_state_cls.from_config.return_value = mock_state
            mock_state.get_since_id.return_value = None
            mock_pipe = MagicMock()
            mock_pipe.enrich.return_value = mock_post
            mock_pipe_cls.return_value = mock_pipe
            mock_dispatch.side_effect = [transient, success]

            result = runner.invoke(app, [
                "retry", "--config", str(config_file),
                "--platform", "bluesky", "--toot-id", "999",
            ])

        assert result.exit_code == 0
        assert mock_dispatch.call_count == 2  # initial + 1 retry

    def test_retry_command_exhausts_retries_on_persistent_error(self, tmp_path):
        """retry command fails after 3 total attempts (initial + 2 retries) when always retryable."""
        config_file = tmp_path / "config.toml"
        config_file.write_text(_BSKY_TOML)

        mock_post = MagicMock()
        mock_post.source_id = "999"
        mock_post.hashtags = []

        transient = PostResult(platform="bluesky", status=PostStatus.FAILED, error="[Errno 104] Connection reset by peer", retryable=True)

        with (
            patch("scholarposter.cli.Mastodon") as mock_mastodon_cls,
            patch("scholarposter.cli.MastodonCollector") as mock_col_cls,
            patch("scholarposter.cli.StateManager") as mock_state_cls,
            patch("scholarposter.cli.EnrichmentPipeline") as mock_pipe_cls,
            patch("scholarposter.cli._dispatch_post") as mock_dispatch,
            patch("scholarposter.cli.time.sleep"),
        ):
            mock_mastodon = MagicMock()
            mock_mastodon.status.return_value = {}
            mock_mastodon_cls.return_value = mock_mastodon
            mock_collector = MagicMock()
            mock_collector.toot_to_unified_post.return_value = mock_post
            mock_col_cls.return_value = mock_collector
            mock_state = MagicMock()
            mock_state.acquire_lock.return_value = True
            mock_state_cls.from_config.return_value = mock_state
            mock_pipe = MagicMock()
            mock_pipe.enrich.return_value = mock_post
            mock_pipe_cls.return_value = mock_pipe
            mock_dispatch.return_value = transient

            result = runner.invoke(app, [
                "retry", "--config", str(config_file),
                "--platform", "bluesky", "--toot-id", "999",
            ])

        assert result.exit_code == 1
        assert mock_dispatch.call_count == 3  # initial + 2 retries


# ---------------------------------------------------------------------------
# config validate command
# ---------------------------------------------------------------------------

class TestConfigValidate:
    def test_validate_prints_config(self, tmp_path):
        config_file = tmp_path / "config.toml"
        config_file.write_text(_BASE_TOML)
        result = runner.invoke(app, ["config", "--config", str(config_file), "validate"])
        assert result.exit_code == 0
        assert "instance" in result.output

    def test_validate_redacts_credentials_file(self, tmp_path):
        config_file = tmp_path / "config.toml"
        config_file.write_text(_BASE_TOML)
        result = runner.invoke(app, ["config", "--config", str(config_file), "validate"])
        assert result.exit_code == 0
        # credentials_file value should be redacted
        assert "test.secret" not in result.output
        assert "[REDACTED]" in result.output

    def test_validate_unknown_action_fails(self, tmp_path):
        config_file = tmp_path / "config.toml"
        config_file.write_text(_BASE_TOML)
        # "export" is not a valid action; existing code returns exit code 2
        result = runner.invoke(app, ["config", "--config", str(config_file), "export"])
        assert result.exit_code != 0


# ---------------------------------------------------------------------------
# status command
# ---------------------------------------------------------------------------

class TestStatusCommand:
    def test_status_shows_last_error(self, tmp_path):
        from scholarposter.state import StateManager
        state_file = tmp_path / "state.json"
        state_mgr = StateManager(state_file=str(state_file))
        from scholarposter.models import PlatformState
        state_mgr.update_platform_state("bluesky", PlatformState(
            last_toot_id=42,
            last_status="failed",
            last_error="timeout connecting to bsky.social",
        ))

        with patch("scholarposter.cli.load_config") as mock_cfg, \
             patch("scholarposter.cli.StateManager") as mock_sm_cls, \
             patch("scholarposter.cli.Mastodon"):
            mock_cfg.return_value.state.state_file = str(state_file)
            mock_cfg.return_value.logging.level = "INFO"
            real_state = StateManager(state_file=str(state_file))
            mock_sm_cls.from_config.return_value = real_state

            config_file = tmp_path / "config.toml"
            config_file.write_text(_BASE_TOML)
            result = runner.invoke(app, ["status", "--config", str(config_file)])

        assert result.exit_code == 0
        assert "last_error=timeout connecting to bsky.social" in result.output

    def test_status_shows_pending_count(self, tmp_path):
        from scholarposter.state import StateManager as RealSM
        from scholarposter.models import PlatformState
        state_file = tmp_path / "state.json"
        sm = RealSM(state_file=str(state_file))
        sm.update_platform_state("bluesky", PlatformState(
            last_toot_id=100, last_status="posted",
        ))

        with (
            patch("scholarposter.cli.load_config") as mock_cfg,
            patch("scholarposter.cli.StateManager") as mock_sm_cls,
            patch("scholarposter.cli.Mastodon") as mock_masto_cls,
        ):
            mock_cfg.return_value.state.state_file = str(state_file)
            mock_cfg.return_value.logging.level = "INFO"
            mock_cfg.return_value.mastodon.credentials_file = "t.secret"
            mock_cfg.return_value.mastodon.instance = "https://fediscience.org"
            mock_sm_cls.from_config.return_value = RealSM(state_file=str(state_file))
            mock_masto = MagicMock()
            mock_masto.me.return_value = {"id": "42"}
            mock_masto.account_statuses.return_value = [{}, {}, {}]  # 3 pending
            mock_masto_cls.return_value = mock_masto
            config_file = tmp_path / "config.toml"
            config_file.write_text(_BASE_TOML)
            result = runner.invoke(app, ["status", "--config", str(config_file)])
        assert "pending=3" in result.output

    def test_status_shows_pending_unknown_on_api_failure(self, tmp_path):
        from scholarposter.state import StateManager as RealSM
        from scholarposter.models import PlatformState
        state_file = tmp_path / "state.json"
        sm = RealSM(state_file=str(state_file))
        sm.update_platform_state("bluesky", PlatformState(
            last_toot_id=100, last_status="posted",
        ))

        with (
            patch("scholarposter.cli.load_config") as mock_cfg,
            patch("scholarposter.cli.StateManager") as mock_sm_cls,
            patch("scholarposter.cli.Mastodon") as mock_masto_cls,
        ):
            mock_cfg.return_value.state.state_file = str(state_file)
            mock_cfg.return_value.logging.level = "INFO"
            mock_cfg.return_value.mastodon.credentials_file = "t.secret"
            mock_cfg.return_value.mastodon.instance = "https://fediscience.org"
            mock_sm_cls.from_config.return_value = RealSM(state_file=str(state_file))
            mock_masto_cls.side_effect = Exception("auth failed")
            config_file = tmp_path / "config.toml"
            config_file.write_text(_BASE_TOML)
            result = runner.invoke(app, ["status", "--config", str(config_file)])
        assert "pending=?" in result.output

    def test_status_shows_recent_errors(self, tmp_path):
        """status output contains 'Recent failures' and the toot ID when recent_errors present."""
        import json
        state_file = tmp_path / "state.json"
        # Write state directly to inject recent_errors (the list is outside PlatformState)
        state_data = {
            "bluesky": {
                "last_toot_id": 500,
                "last_status": "failed",
                "last_error": "network timeout",
                "recent_errors": [
                    {
                        "toot_id": "500",
                        "error": "network timeout",
                        "timestamp": "2026-04-22T10:00:00+00:00",
                    }
                ],
            }
        }
        state_file.write_text(json.dumps(state_data))

        from scholarposter.state import StateManager as RealSM

        with (
            patch("scholarposter.cli.load_config") as mock_cfg,
            patch("scholarposter.cli.StateManager") as mock_sm_cls,
            patch("scholarposter.cli.Mastodon"),
        ):
            mock_cfg.return_value.state.state_file = str(state_file)
            mock_cfg.return_value.logging.level = "INFO"
            mock_cfg.return_value.mastodon.credentials_file = "t.secret"
            mock_cfg.return_value.mastodon.instance = "https://fediscience.org"
            real_sm = RealSM(state_dir=tmp_path, state_file=str(state_file))
            mock_sm_cls.from_config.return_value = real_sm
            config_file = tmp_path / "config.toml"
            config_file.write_text(_BASE_TOML)
            result = runner.invoke(app, ["status", "--config", str(config_file)])

        assert result.exit_code == 0
        assert "Recent failures" in result.output
        assert "500" in result.output


# ---------------------------------------------------------------------------
# _print_masked_config list-of-dicts
# ---------------------------------------------------------------------------

class TestPrintMaskedConfig:
    def test_list_of_dicts_has_bullet_prefix(self, capsys):
        from scholarposter.cli import _print_masked_config

        # Capture typer.echo output via capsys
        _print_masked_config([{"type": "ntfy", "topic": "alerts"}])
        captured = capsys.readouterr()
        assert "- type: ntfy" in captured.out

    def test_list_of_dicts_sensitive_field_redacted(self, capsys):
        from scholarposter.cli import _print_masked_config
        _print_masked_config([{"access_token": "secret123", "platform": "bluesky"}])
        captured = capsys.readouterr()
        assert "secret123" not in captured.out
        assert "[REDACTED]" in captured.out


# ---------------------------------------------------------------------------
# retry — lock released when platform not in cfg
# ---------------------------------------------------------------------------

class TestRetryLockRelease:
    def test_unconfigured_platform_releases_lock(self, tmp_path):
        # Config with NO platforms section
        config_file = tmp_path / "config.toml"
        config_file.write_text(_BASE_TOML)  # no [platforms.*] section

        with (
            patch("scholarposter.cli.StateManager") as mock_state_cls,
        ):
            mock_state = MagicMock()
            mock_state.acquire_lock.return_value = True
            mock_state_cls.from_config.return_value = mock_state

            result = runner.invoke(app, [
                "retry", "--config", str(config_file),
                "--platform", "bluesky", "--toot-id", "999",
            ])

        # Lock must be released even though platform was not configured
        mock_state.release_lock.assert_called_once()
        assert result.exit_code != 0

    def test_retry_exits_zero_when_lock_held(self, tmp_path):
        config_file = tmp_path / "config.toml"
        config_file.write_text(_BSKY_TOML)
        with (
            patch("scholarposter.cli.StateManager") as mock_state_cls,
        ):
            mock_state = MagicMock()
            mock_state.acquire_lock.return_value = False  # lock held
            mock_state_cls.from_config.return_value = mock_state
            result = runner.invoke(app, [
                "retry", "--config", str(config_file),
                "--platform", "bluesky", "--toot-id", "999",
            ])
        assert result.exit_code == 0

    def test_retry_sets_last_posted_at_on_success(self, tmp_path):
        config_file = tmp_path / "config.toml"
        config_file.write_text(_BSKY_TOML)
        mock_post = MagicMock()
        mock_post.source_id = "999"
        with (
            patch("scholarposter.cli.Mastodon") as mock_mastodon_cls,
            patch("scholarposter.cli.MastodonCollector") as mock_col_cls,
            patch("scholarposter.cli.StateManager") as mock_state_cls,
            patch("scholarposter.cli.EnrichmentPipeline") as mock_pipe_cls,
            patch("scholarposter.cli._dispatch_post") as mock_dispatch,
        ):
            mock_mastodon_cls.return_value.status.return_value = {}
            mock_col_cls.return_value.toot_to_unified_post.return_value = mock_post
            mock_state = MagicMock()
            mock_state.acquire_lock.return_value = True
            mock_state_cls.from_config.return_value = mock_state
            mock_state.get_since_id.return_value = None
            mock_pipe_cls.return_value.enrich.return_value = mock_post
            mock_dispatch.return_value = PostResult(
                platform="bluesky", status=PostStatus.POSTED, post_url="https://bsky.app/p/1"
            )
            runner.invoke(app, [
                "retry", "--config", str(config_file),
                "--platform", "bluesky", "--toot-id", "999",
            ])
        ps_arg = mock_state.update_platform_state.call_args[0][1]
        assert ps_arg.last_posted_at is not None


# ---------------------------------------------------------------------------
# WU-1: Critical CLI Fixes
# ---------------------------------------------------------------------------

class TestDryRunDoesNotAdvanceState:
    """--dry-run must not persist state (update_platform_state must not be called)."""

    def test_dry_run_does_not_call_update_platform_state(self, tmp_path):
        config_file = tmp_path / "config.toml"
        config_file.write_text(_BSKY_TOML)

        mock_post = MagicMock()
        mock_post.source_id = "42"
        mock_post.hashtags = []

        with (
            patch("scholarposter.cli.Mastodon"),
            patch("scholarposter.cli.MastodonCollector") as mock_col_cls,
            patch("scholarposter.cli.StateManager") as mock_state_cls,
            patch("scholarposter.cli.EnrichmentPipeline") as mock_pipe_cls,
            patch("scholarposter.cli.evaluate_filters") as mock_filter,
            patch("scholarposter.cli._dispatch_post") as mock_dispatch,
        ):
            mock_state = MagicMock()
            mock_state.acquire_lock.return_value = True
            mock_state.get_since_id.return_value = None
            mock_state_cls.from_config.return_value = mock_state

            mock_col_cls.return_value.fetch_unprocessed.return_value = [mock_post]
            mock_pipe_cls.return_value.enrich.return_value = mock_post
            mock_filter.return_value = MagicMock(passed=True)
            mock_dispatch.return_value = PostResult(
                platform="bluesky", status=PostStatus.POSTED
            )

            result = runner.invoke(
                app, ["run", "--dry-run", "--config", str(config_file)]
            )

        assert result.exit_code == 0
        mock_state.update_platform_state.assert_not_called()


class TestBlueskyLoginFailure:
    """Bluesky login failure must return PostResult(SKIPPED: nothing was posted), not raise an exception."""

    def test_login_failure_returns_skipped_result(self):
        from scholarposter.cli import _dispatch_post

        mock_post = MagicMock()
        plat_cfg = MagicMock()
        plat_cfg.hashtag_rules = []

        mock_client = MagicMock()
        mock_client.login.side_effect = Exception("Invalid identifier or password")

        with (
            patch.dict(os.environ, {"BLUESKY_EMAIL": "u@example.com", "BLUESKY_PASSWORD": "pw"}),
            patch("atproto.Client", return_value=mock_client),
        ):
            result = _dispatch_post("bluesky", mock_post, plat_cfg, False)

        assert result.status == PostStatus.SKIPPED
        assert result.error is not None
        assert "login" in result.error.lower() or "bluesky" in result.error.lower()

    def test_login_failure_does_not_raise(self):
        """_dispatch_post must not propagate login exceptions."""
        from scholarposter.cli import _dispatch_post

        mock_post = MagicMock()
        plat_cfg = MagicMock()
        plat_cfg.hashtag_rules = []

        mock_client = MagicMock()
        mock_client.login.side_effect = RuntimeError("connection refused")

        with (
            patch.dict(os.environ, {"BLUESKY_EMAIL": "u@x.com", "BLUESKY_PASSWORD": "p"}),
            patch("atproto.Client", return_value=mock_client),
        ):
            result = _dispatch_post("bluesky", mock_post, plat_cfg, False)

        assert result.status == PostStatus.SKIPPED


class TestConfigLoadErrors:
    """Missing or malformed config must exit 1 with a message on stderr."""

    def test_missing_config_exits_1(self, tmp_path):
        missing = tmp_path / "no_such_config.toml"
        result = runner.invoke(app, ["run", "--config", str(missing)])
        assert result.exit_code == 1
        combined = result.output or ""
        assert "not found" in combined.lower() or "config" in combined.lower()

    def test_malformed_config_exits_1(self, tmp_path):
        bad_config = tmp_path / "bad.toml"
        bad_config.write_text("[[invalid toml ]] THIS IS NOT VALID TOML %%% @@@")
        result = runner.invoke(app, ["run", "--config", str(bad_config)])
        assert result.exit_code == 1

    def test_retry_missing_config_exits_1(self, tmp_path):
        missing = tmp_path / "no_config.toml"
        result = runner.invoke(app, [
            "retry", "--config", str(missing),
            "--platform", "bluesky", "--toot-id", "99",
        ])
        assert result.exit_code == 1

    def test_retry_malformed_config_exits_1(self, tmp_path):
        bad_config = tmp_path / "bad.toml"
        bad_config.write_text("THIS IS NOT TOML @ # $")
        result = runner.invoke(app, [
            "retry", "--config", str(bad_config),
            "--platform", "bluesky", "--toot-id", "99",
        ])
        assert result.exit_code == 1


class TestStatusBrokenConfig:
    """status with a broken config must warn on stderr but still show local state."""

    def test_status_broken_config_warns_and_shows_state(self, tmp_path):
        from scholarposter.state import StateManager as RealSM
        from scholarposter.models import PlatformState

        state_file = tmp_path / "state.json"
        sm = RealSM(state_file=str(state_file))
        sm.update_platform_state("bluesky", PlatformState(
            last_toot_id=77, last_status="posted",
        ))

        with (
            patch("scholarposter.cli.load_config", side_effect=Exception("parse error")),
            patch("scholarposter.cli.StateManager") as mock_sm_cls,
        ):
            mock_sm_cls.return_value = RealSM(state_file=str(state_file))
            missing = tmp_path / "missing.toml"
            result = runner.invoke(app, ["status", "--config", str(missing)])

        # Should not crash
        assert result.exit_code == 0
        # State must be shown
        assert "bluesky" in result.output
        # Warning must be present
        combined = result.output
        assert "warning" in combined.lower() or "config" in combined.lower()


# ---------------------------------------------------------------------------
# WU-1: retry --dry-run must not write state
# ---------------------------------------------------------------------------

class TestRetryDryRunDoesNotWriteState:
    """retry --dry-run must not call update_platform_state."""

    def test_retry_dry_run_does_not_write_state(self, tmp_path):
        config_file = tmp_path / "config.toml"
        config_file.write_text(_BSKY_TOML)

        mock_post = MagicMock()
        mock_post.source_id = "999"
        mock_post.hashtags = []

        with (
            patch("scholarposter.cli.Mastodon") as mock_mastodon_cls,
            patch("scholarposter.cli.MastodonCollector") as mock_col_cls,
            patch("scholarposter.cli.StateManager") as mock_state_cls,
            patch("scholarposter.cli.EnrichmentPipeline") as mock_pipe_cls,
            patch("scholarposter.cli._dispatch_post") as mock_dispatch,
        ):
            mock_mastodon_cls.return_value.status.return_value = {}
            mock_col_cls.return_value.toot_to_unified_post.return_value = mock_post
            mock_state = MagicMock()
            mock_state.acquire_lock.return_value = True
            mock_state_cls.from_config.return_value = mock_state
            mock_pipe_cls.return_value.enrich.return_value = mock_post
            mock_dispatch.return_value = PostResult(
                platform="bluesky", status=PostStatus.POSTED, post_url="https://bsky.app/p/1"
            )

            result = runner.invoke(app, [
                "retry", "--config", str(config_file),
                "--platform", "bluesky", "--toot-id", "999",
                "--dry-run",
            ])

        assert result.exit_code == 0
        mock_state.update_platform_state.assert_not_called()


# ---------------------------------------------------------------------------
# Rejected summarization config: one message, exit 1, no silent default chain
# ---------------------------------------------------------------------------

_OLD_KEY_TOML = _BASE_TOML + "\n[enrichment.summarization]\nbackend = \"extractive\"\n"
_OLD_TABLE_TOML = _BASE_TOML + "\n[enrichment.summarization.gemini]\ntimeout_seconds = 30\n"
_DUPLICATE_TOML = _BASE_TOML + "\n[enrichment.summarization]\nbackends = [\"ollama\", \"ollama\"]\n"
_BROKEN_SYNTAX_TOML = _BASE_TOML + "\n[enrichment.summarization]\nbackends = [\"lemonade\", \"ollama\"\n"

_COMMANDS = {
    "run": ["run"],
    "retry": ["retry", "--platform", "bluesky", "--toot-id", "1"],
    "enrich": ["enrich", "https://example.org/x"],
    "bibliography": ["bibliography"],
    "discover": ["discover"],
    "status": ["status"],
    "config-validate": ["config", "validate"],
}


class TestRejectedSummarizationConfig:
    @pytest.mark.parametrize("toml", [_OLD_KEY_TOML, _OLD_TABLE_TOML, _DUPLICATE_TOML, _BROKEN_SYNTAX_TOML],
                             ids=["old-backend-key", "old-gemini-table", "duplicate-backends", "toml-syntax-error"])
    @pytest.mark.parametrize("name", list(_COMMANDS))
    def test_prints_config_error_and_exits_1(self, tmp_path, name, toml):
        config_file = tmp_path / "config.toml"
        config_file.write_text(toml)
        args = _COMMANDS[name]
        with patch("scholarposter.cli.EnrichmentPipeline") as pipeline:
            result = runner.invoke(app, [args[0], "--config", str(config_file), *args[1:]])
        assert result.exit_code == 1, result.output
        assert "Config error:" in result.output
        pipeline.assert_not_called()



# ---------------------------------------------------------------------------
# P8: one StateManager factory, config-dir .env, corrupt bibliography
# ---------------------------------------------------------------------------

class TestOneStateFactory:
    @pytest.mark.parametrize("args", [
        ["run"],
        ["status"],
        ["retry", "--platform", "bluesky", "--toot-id", "1"],
        ["set-watermark", "--platform", "bluesky", "--toot-id", "1", "--yes"],
    ], ids=["run", "status", "retry", "set-watermark"])
    def test_all_commands_use_make_state(self, tmp_path, args):
        from scholarposter.state import StateManager
        config_file = tmp_path / "config.toml"
        config_file.write_text(_BSKY_TOML)
        state = MagicMock()
        state.acquire_lock.return_value = False  # stop each command right after it builds its state
        state.load_state.return_value = {}
        with patch.object(StateManager, "from_config", create=True, return_value=state) as factory:
            runner.invoke(app, [args[0], "--config", str(config_file), *args[1:]])
        assert factory.call_count == 1

    def test_env_permissions_checks_config_dir_env(self, tmp_path, monkeypatch):
        from scholarposter.state import StateManager
        conf_dir = tmp_path / "conf"
        conf_dir.mkdir()
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        (conf_dir / "config.toml").write_text(_BSKY_TOML)
        env_file = conf_dir / ".env"
        env_file.write_text("X=1\n")
        env_file.chmod(0o644)
        holder = StateManager(state_dir=conf_dir)  # hold the run lock: run exits right after the check
        assert holder.acquire_lock()
        monkeypatch.chdir(elsewhere)
        try:
            result = runner.invoke(app, ["run", "--config", str(conf_dir / "config.toml")])
        finally:
            holder.release_lock()
        assert f"{env_file} has unsafe permissions" in result.output


class TestCorruptBibliography:
    @pytest.mark.parametrize("name", ["bibliography", "discover"])
    def test_prints_message_and_exits_1(self, tmp_path, name):
        config_file = tmp_path / "config.toml"
        config_file.write_text(_BASE_TOML)
        (tmp_path / "bibliography.json").write_text("{not json")
        result = runner.invoke(app, [name, "--config", str(config_file)])
        assert result.exit_code == 1
        assert not isinstance(result.exception, ValueError)
        assert "corrupt" in result.output


# ---------------------------------------------------------------------------
# P1: the watermark moves only on a real outcome (real StateManager + real collector)
# ---------------------------------------------------------------------------

_FILTER_TOML = _BSKY_TOML + '\n[platforms.bluesky.filters]\nskip_hashtags=["skipme"]\n'


def _raw_toot(toot_id: int, skip: bool = False) -> dict:
    return {
        "id": toot_id,
        "content": f"<p>toot {toot_id}</p>",
        "url": f"https://fediscience.org/@u/{toot_id}",
        "created_at": "2026-01-01T00:00:00Z",
        "tags": [{"name": "skipme"}] if skip else [],
        "media_attachments": [],
    }


def _write_state(tmp_path, last_toot_id: int) -> Path:
    path = tmp_path / "state.json"
    path.write_text('{"bluesky": {"last_toot_id": %d, "last_status": "posted"}}' % last_toot_id)
    return path


def _invoke(tmp_path, args, toots, dispatch_result=None, toml=_FILTER_TOML, links=None, name="config.toml"):
    """Run `args` against a real collector fed `toots` (newest first), a real state file, a stubbed poster."""
    import json as _json
    from scholarposter.cli import _dispatch_post as real_dispatch

    config_file = tmp_path / name
    config_file.write_text(toml)
    by_id = {t["id"]: t for t in toots}
    with (
        patch("scholarposter.cli.Mastodon") as mock_mastodon_cls,
        patch("scholarposter.cli.setup_logging"),
        patch("scholarposter.cli.EnrichmentPipeline") as mock_pipe_cls,
        patch("scholarposter.cli._dispatch_post") as mock_dispatch,
    ):
        mastodon = mock_mastodon_cls.return_value
        mastodon.me.return_value = {"id": "1"}
        mastodon.account_statuses.return_value = toots
        mastodon.status.side_effect = lambda tid: by_id[int(tid)]
        mock_pipe_cls.return_value.enrich.side_effect = lambda p: p.model_copy(update={"links": links or []})
        if dispatch_result is not None:
            mock_dispatch.return_value = dispatch_result
        else:  # no stubbed result: the real dispatcher decides (missing env vars)
            mock_dispatch.side_effect = real_dispatch
        result = runner.invoke(app, args + ["--config", str(config_file)])
    state_path = tmp_path / "state.json"
    state = _json.loads(state_path.read_text()) if state_path.exists() else {}
    return result, state.get("bluesky", {}), mock_dispatch


class TestWatermarkMovesOnlyOnRealOutcome:
    def test_dry_run_filtered_toot_leaves_state_unchanged(self, tmp_path):
        state_path = _write_state(tmp_path, 5)
        before = state_path.read_bytes()
        result, _, _ = _invoke(tmp_path, ["run", "--dry-run"], [_raw_toot(6, skip=True)])
        assert result.exit_code == 0, result.output
        assert state_path.read_bytes() == before

    def test_retry_older_toot_keeps_last_toot_id(self, tmp_path):
        _write_state(tmp_path, 200)
        failed = PostResult(platform="bluesky", status=PostStatus.FAILED, error="boom")
        result, st, _ = _invoke(
            tmp_path, ["retry", "--platform", "bluesky", "--toot-id", "100"], [_raw_toot(100)], failed,
        )
        assert result.exit_code == 1
        assert st["last_toot_id"] == 200
        assert st["recent_errors"][-1]["toot_id"] == "100"

    def test_skipped_result_does_not_advance_last_toot_id(self, tmp_path, monkeypatch):
        monkeypatch.delenv("BLUESKY_EMAIL", raising=False)
        monkeypatch.delenv("BLUESKY_PASSWORD", raising=False)
        _write_state(tmp_path, 5)
        result, st, _ = _invoke(tmp_path, ["run"], [_raw_toot(6)])
        assert result.exit_code == 0, result.output
        assert st["last_toot_id"] == 5
        assert "BLUESKY" in st["last_error"]

    def test_filtered_backlog_drained_in_one_run(self, tmp_path):
        _write_state(tmp_path, 1)
        toots = [_raw_toot(5), _raw_toot(4, skip=True), _raw_toot(3, skip=True), _raw_toot(2, skip=True)]
        posted = PostResult(platform="bluesky", status=PostStatus.POSTED, post_url="https://bsky.app/p/1")
        result, st, mock_dispatch = _invoke(tmp_path, ["run"], toots, posted)
        assert result.exit_code == 0, result.output
        assert mock_dispatch.call_count == 1
        assert mock_dispatch.call_args[0][1].source_id == "5"
        assert st["last_toot_id"] == 5

    def test_bibliography_failure_does_not_abort_or_skip_state(self, tmp_path):
        from loguru import logger
        from scholarposter.models import LinkEnrichment
        _write_state(tmp_path, 1)
        (tmp_path / "bibliography.json").write_text("{not json")
        link = LinkEnrichment(original_url="https://doi.org/10.1/x", title="T", doi="10.1/x")
        posted = PostResult(platform="bluesky", status=PostStatus.POSTED, post_url="https://bsky.app/p/1")
        messages: list[str] = []
        sink_id = logger.add(lambda m: messages.append(str(m)), level="ERROR")
        try:
            result, st, _ = _invoke(tmp_path, ["run"], [_raw_toot(2)], posted, links=[link])
        finally:
            logger.remove(sink_id)
        assert result.exit_code == 0, result.output
        assert st["last_toot_id"] == 2
        assert any("bibliography" in m.lower() for m in messages)


class TestLinkedInAuthExpiredAndRetry:
    def test_run_records_auth_expired_on_401(self, tmp_path):
        _write_state(tmp_path, 5)
        expired = PostResult(
            platform="bluesky", status=PostStatus.SKIPPED, error="HTTP 401", auth_expired=True,
        )
        result, st, _ = _invoke(tmp_path, ["run"], [_raw_toot(6)], expired)
        assert result.exit_code == 0, result.output
        assert st["auth_status"] == "auth_expired"
        assert st["last_toot_id"] == 5

    @pytest.mark.parametrize("args", [["run"], ["retry", "--platform", "bluesky", "--toot-id", "6"]])
    def test_run_and_retry_share_one_retry_loop(self, tmp_path, args):
        """One owner: 429/connect results (retryable) get 2 retries with 1s, 2s backoff in both commands."""
        from scholarposter.cli import _dispatch_with_retry  # noqa: F401 (the one owner must exist)
        _write_state(tmp_path, 5)
        transient = PostResult(platform="bluesky", status=PostStatus.FAILED, error="HTTP 429", retryable=True)
        with patch("scholarposter.cli.time.sleep") as sleep:
            _, _, mock_dispatch = _invoke(tmp_path, args, [_raw_toot(6)], transient)
        assert mock_dispatch.call_count == 3
        assert [c.args[0] for c in sleep.call_args_list] == [1, 2]

    def test_non_retryable_result_dispatches_once(self, tmp_path):
        from scholarposter.cli import _dispatch_with_retry  # noqa: F401
        _write_state(tmp_path, 5)
        failed = PostResult(platform="bluesky", status=PostStatus.FAILED, error="HTTP 503")
        with patch("scholarposter.cli.time.sleep") as sleep:
            _, _, mock_dispatch = _invoke(tmp_path, ["run"], [_raw_toot(6)], failed)
        assert mock_dispatch.call_count == 1
        sleep.assert_not_called()


class TestRetryableFailureKeepsWatermark:
    """mastodon-2a7.14: a retryable FAILED (no post exists) retries next run; a permanent FAILED moves on."""

    def test_retryable_failure_after_retries_keeps_last_toot_id(self, tmp_path):
        _write_state(tmp_path, 5)
        transient = PostResult(platform="bluesky", status=PostStatus.FAILED, error="HTTP 429", retryable=True)
        with patch("scholarposter.cli.time.sleep"):
            _, st, _ = _invoke(tmp_path, ["run"], [_raw_toot(6)], transient)
        assert st["last_toot_id"] == 5
        assert st["last_error"] == "HTTP 429"

    def test_non_retryable_failure_advances_last_toot_id(self, tmp_path):
        _write_state(tmp_path, 5)
        failed = PostResult(platform="bluesky", status=PostStatus.FAILED, error="HTTP 503")
        _, st, _ = _invoke(tmp_path, ["run"], [_raw_toot(6)], failed)
        assert st["last_toot_id"] == 6


class TestNotifyOnlyOnNewFailure:
    """mastodon-2a7.17: the same failure for the same toot notifies once, not on every cron run."""

    def _runs(self, tmp_path, *runs):
        """Each run is (toot id, result); returns the notifier mock."""
        _write_state(tmp_path, 5)
        notifier = MagicMock()
        with patch("scholarposter.cli._build_notifiers", return_value=[notifier]):
            for toot_id, result in runs:
                _invoke(tmp_path, ["run"], [_raw_toot(toot_id)], result)
        return notifier

    def test_same_failure_twice_notifies_once(self, tmp_path):
        skipped = PostResult(platform="bluesky", status=PostStatus.SKIPPED, error="BLUESKY_EMAIL missing")
        assert self._runs(tmp_path, (6, skipped), (6, skipped)).notify.call_count == 1

    def test_changed_error_notifies_again(self, tmp_path):
        a = PostResult(platform="bluesky", status=PostStatus.SKIPPED, error="BLUESKY_EMAIL missing")
        b = PostResult(platform="bluesky", status=PostStatus.SKIPPED, error="login rejected")
        assert self._runs(tmp_path, (6, a), (6, b)).notify.call_count == 2

    def test_same_error_on_a_new_toot_notifies_again(self, tmp_path):
        skipped = PostResult(platform="bluesky", status=PostStatus.SKIPPED, error="BLUESKY_EMAIL missing")
        # SKIPPED keeps the watermark, so toot 7 is the oldest unprocessed one only after toot 6 is gone from the feed.
        assert self._runs(tmp_path, (6, skipped), (7, skipped)).notify.call_count == 2


class TestRequireConfig:
    """One owner (`_require_config`): a missing config file prints the not-found message and exits 1."""

    @pytest.mark.parametrize("args", [
        ["run"],
        ["retry", "--platform", "bluesky", "--toot-id", "1"],
        ["audit"],
        ["sync-engagement"],
        ["set-watermark", "--toot-id", "1"],
    ])
    def test_missing_file_exits_1_with_not_found_message(self, tmp_path, args):
        result = runner.invoke(app, args + ["--config", str(tmp_path / "missing.toml")])
        assert result.exit_code == 1
        assert "Config not found" in result.output
        assert not isinstance(result.exception, FileNotFoundError)

    def test_config_validate_missing_file_exits_1(self, tmp_path):
        result = runner.invoke(app, ["config", "--config", str(tmp_path / "missing.toml"), "validate"])
        assert result.exit_code == 1
        assert "Config not found" in result.output


class TestRetryLogFile:
    def test_retry_writes_log_next_to_config(self, tmp_path):
        config_file = tmp_path / "config.toml"
        config_file.write_text(_BSKY_TOML)
        with patch("scholarposter.cli.StateManager") as mock_state_cls:
            mock_state_cls.from_config.return_value.acquire_lock.return_value = False
            result = runner.invoke(app, ["retry", "--platform", "bluesky", "--toot-id", "1", "--config", str(config_file)])
        assert result.exit_code == 0
        assert (tmp_path / "scholarposter.log").exists()

    def test_retry_dry_run_writes_no_log_file(self, tmp_path):
        config_file = tmp_path / "config.toml"
        config_file.write_text(_BSKY_TOML)
        with patch("scholarposter.cli.StateManager") as mock_state_cls:
            mock_state_cls.from_config.return_value.acquire_lock.return_value = False
            runner.invoke(app, ["retry", "--platform", "bluesky", "--toot-id", "1", "--dry-run", "--config", str(config_file)])
        assert not (tmp_path / "scholarposter.log").exists()


# ---------------------------------------------------------------------------
# dry-run writes no durable state; alerts go out once per day (mastodon-4z6, 8hu, bja, ssl, vkh, 74t, 0oc, z16)
# ---------------------------------------------------------------------------

_AUDIT_TOML = _FILTER_TOML + "\n[audit]\nenabled=true\n"
_PAST_EXPIRY = "2020-01-01T00:00:00Z"


def _read_state(tmp_path) -> dict:
    import json as _json
    return _json.loads((tmp_path / "state.json").read_text())


def _invoke_with_401(tmp_path, args, notifier):
    """Run `args` against a Mastodon client whose token check answers 401."""
    from mastodon import MastodonAPIError
    err = MastodonAPIError("revoked")
    err.response = MagicMock(status_code=401)
    (tmp_path / "config.toml").write_text(_BSKY_TOML)
    with (
        patch("scholarposter.cli.Mastodon") as mock_mastodon_cls,
        patch("scholarposter.cli.setup_logging"),
        patch("scholarposter.cli._build_notifiers", return_value=[notifier]),
    ):
        mock_mastodon_cls.return_value.account_verify_credentials.side_effect = err
        return runner.invoke(app, args + ["--config", str(tmp_path / "config.toml")])


class TestDryRunWritesNoDurableState:
    def test_dry_run_keeps_audit_bytes(self, tmp_path):
        audit = tmp_path / "audit.jsonl"
        audit.write_text('{"timestamp": "2000-01-01T00:00:00+00:00", "toot_id": "1", "platform": "bluesky"}\n')
        before = audit.read_bytes()
        result, _, _ = _invoke(tmp_path, ["run", "--dry-run"], [], toml=_AUDIT_TOML)
        assert result.exit_code == 0, result.output
        assert audit.read_bytes() == before

    def test_run_prunes_old_audit_records(self, tmp_path):
        audit = tmp_path / "audit.jsonl"
        audit.write_text('{"timestamp": "2000-01-01T00:00:00+00:00", "toot_id": "1", "platform": "bluesky"}\n')
        result, _, _ = _invoke(tmp_path, ["run"], [], toml=_AUDIT_TOML)
        assert result.exit_code == 0, result.output
        assert audit.read_text() == ""

    def test_dry_run_expiry_warning_writes_no_state(self, tmp_path, monkeypatch):
        monkeypatch.setenv("LINKEDIN_TOKEN_EXPIRES_AT", _PAST_EXPIRY)
        notifier = MagicMock()
        with patch("scholarposter.cli._build_notifiers", return_value=[notifier]):
            result, _, _ = _invoke(tmp_path, ["run", "--dry-run"], [])
        assert result.exit_code == 0, result.output
        assert not (tmp_path / "state.json").exists()
        notifier.notify.assert_not_called()

    def test_run_expiry_warning_notifies_and_records_the_day(self, tmp_path, monkeypatch):
        monkeypatch.setenv("LINKEDIN_TOKEN_EXPIRES_AT", _PAST_EXPIRY)
        notifier = MagicMock()
        with patch("scholarposter.cli._build_notifiers", return_value=[notifier]):
            _invoke(tmp_path, ["run"], [])
            _invoke(tmp_path, ["run"], [])
        assert notifier.notify.call_count == 1
        assert notifier.notify.call_args.args[0] == "linkedin"
        assert _read_state(tmp_path)["linkedin"]["refresh_warning_last_sent"] == datetime.now(timezone.utc).date().isoformat()

    def test_dry_run_sends_no_notification(self, tmp_path, monkeypatch):
        monkeypatch.delenv("BLUESKY_EMAIL", raising=False)
        monkeypatch.delenv("BLUESKY_PASSWORD", raising=False)
        _write_state(tmp_path, 5)
        notifier = MagicMock()
        with patch("scholarposter.cli._build_notifiers", return_value=[notifier]):
            result, _, _ = _invoke(tmp_path, ["run", "--dry-run"], [_raw_toot(6)])
        assert result.exit_code == 0, result.output
        notifier.notify.assert_not_called()

    @pytest.mark.parametrize("args", [["run", "--dry-run"], ["retry", "--platform", "bluesky", "--toot-id", "1", "--dry-run"]])
    def test_dry_run_mastodon_401_sends_no_alert_and_writes_no_state(self, tmp_path, args):
        notifier = MagicMock()
        result = _invoke_with_401(tmp_path, args, notifier)
        assert result.exit_code == 1
        notifier.notify.assert_not_called()
        assert not (tmp_path / "state.json").exists()


class TestAlertOncePerDay:
    def test_expiry_notice_uses_given_config_file(self, tmp_path, monkeypatch):
        monkeypatch.setenv("LINKEDIN_TOKEN_EXPIRES_AT", _PAST_EXPIRY)
        notifier = MagicMock()
        with patch("scholarposter.cli._build_notifiers", return_value=[notifier]):
            result, _, _ = _invoke(tmp_path, ["run"], [], name="my.toml")
        assert result.exit_code == 0, result.output
        assert not (tmp_path / "config.toml").exists()
        assert notifier.notify.call_count == 1

    @pytest.mark.parametrize("args", [["run"], ["retry", "--platform", "bluesky", "--toot-id", "1"]])
    def test_mastodon_401_notifies_once_per_day_as_mastodon(self, tmp_path, args):
        notifier = MagicMock()
        first = _invoke_with_401(tmp_path, args, notifier)
        second = _invoke_with_401(tmp_path, args, notifier)
        assert first.exit_code == second.exit_code == 1
        assert notifier.notify.call_count == 1
        assert notifier.notify.call_args.args[0] == "mastodon"
        assert _read_state(tmp_path)["mastodon"]["refresh_warning_last_sent"] == datetime.now(timezone.utc).date().isoformat()

    def test_status_hides_the_mastodon_entry(self, tmp_path):
        import json as _json
        (tmp_path / "config.toml").write_text(_BASE_TOML)
        state_file = tmp_path / "state.json"
        state_file.write_text(_json.dumps({"mastodon": {"refresh_warning_last_sent": "2026-01-01"}}))
        with patch("scholarposter.cli.Mastodon"):
            only = runner.invoke(app, ["status", "--config", str(tmp_path / "config.toml")])
            state_file.write_text(_json.dumps({
                "mastodon": {"refresh_warning_last_sent": "2026-01-01"},
                "bluesky": {"last_toot_id": 5, "last_status": "posted"},
            }))
            both = runner.invoke(app, ["status", "--config", str(tmp_path / "config.toml")])
        assert "No state recorded yet." in only.output
        assert "bluesky: last_toot_id=5" in both.output
        assert "mastodon" not in both.output


class TestFailedResultKeepsLastPostedAt:
    def test_failed_result_keeps_last_posted_at(self, tmp_path):
        import json as _json
        (tmp_path / "state.json").write_text(_json.dumps({
            "bluesky": {"last_toot_id": 5, "last_status": "posted", "last_posted_at": "2026-01-01T00:00:00+00:00"},
        }))
        failed = PostResult(platform="bluesky", status=PostStatus.FAILED, error="boom")
        _, st, _ = _invoke(tmp_path, ["run"], [_raw_toot(6)], failed)
        assert st["last_status"] == "failed"
        assert st["last_posted_at"] == "2026-01-01T00:00:00+00:00"


class TestRunEnrichesEachTootOnce:
    def test_run_enriches_each_toot_once(self, tmp_path):
        from scholarposter.enrichment.pipeline import EnrichmentPipeline
        (tmp_path / "config.toml").write_text(_BSKY_TOML + "\n[platforms.linkedin]\nenabled=true\n")
        posted = PostResult(platform="bluesky", status=PostStatus.POSTED, post_url="https://bsky.app/p/1")
        with (
            patch("scholarposter.cli.Mastodon") as mock_mastodon_cls,
            patch("scholarposter.cli.setup_logging"),
            patch("scholarposter.cli._dispatch_post", return_value=posted) as mock_dispatch,
            patch.object(EnrichmentPipeline, "enrich", autospec=True, side_effect=lambda self, p: p) as enrich,
        ):
            mock_mastodon_cls.return_value.me.return_value = {"id": "1"}
            mock_mastodon_cls.return_value.account_statuses.return_value = [_raw_toot(6)]
            result = runner.invoke(app, ["run", "--config", str(tmp_path / "config.toml")])
        assert result.exit_code == 0, result.output
        assert mock_dispatch.call_count == 2
        assert enrich.call_count == 1


class TestStatusExpiredShowsRecentFailures:
    def test_status_expired_shows_recent_failures(self, tmp_path):
        import json as _json
        (tmp_path / "config.toml").write_text(_BASE_TOML)
        (tmp_path / "state.json").write_text(_json.dumps({"linkedin": {
            "last_toot_id": 5, "auth_status": "auth_expired", "last_error": "HTTP 401",
            "recent_errors": [{"toot_id": "5", "error": "HTTP 401", "timestamp": "2026-04-22T10:00:00+00:00"}],
        }}))
        with patch("scholarposter.cli.Mastodon"):
            result = runner.invoke(app, ["status", "--config", str(tmp_path / "config.toml")])
        assert "token expired" in result.output
        assert "Recent failures (1)" in result.output
        assert "toot 5: HTTP 401" in result.output
