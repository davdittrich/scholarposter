"""LINKEDIN_TOKEN_EXPIRES_AT goes through parse_utc: naive means UTC, bad input is skipped."""
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest
from typer.testing import CliRunner

from scholarposter.cli import _check_linkedin_token_expiry, app
from scholarposter.models import PlatformState
from scholarposter.state import StateManager

runner = CliRunner()

# A naive timestamp a century ahead: far from the warning window whatever the date of the run.
_FAR_FUTURE_NAIVE = (datetime.now(timezone.utc) + timedelta(days=36500)).replace(tzinfo=None).isoformat()


def _check(monkeypatch, value):
    monkeypatch.setenv("LINKEDIN_TOKEN_EXPIRES_AT", value)
    alert = MagicMock()
    _check_linkedin_token_expiry(alert)
    return alert


def test_naive_far_expiry_does_not_raise(monkeypatch):
    assert not _check(monkeypatch, _FAR_FUTURE_NAIVE).called


def test_naive_past_expiry_warns(monkeypatch):
    assert _check(monkeypatch, "2020-01-01T00:00:00").called


def test_aware_past_expiry_warns(monkeypatch):
    assert _check(monkeypatch, "2020-01-01T00:00:00Z").called


def test_bad_expiry_is_skipped(monkeypatch):
    assert not _check(monkeypatch, "not-a-date").called


@pytest.mark.parametrize("value,shown", [(_FAR_FUTURE_NAIVE, True), ("not-a-date", False)])
def test_status_with_naive_or_bad_expiry(tmp_path, monkeypatch, value, shown):
    monkeypatch.setenv("LINKEDIN_TOKEN_EXPIRES_AT", value)
    state_file = tmp_path / "state.json"
    real = StateManager(state_dir=tmp_path, state_file=str(state_file))
    real.update_platform_state("linkedin", PlatformState(last_toot_id=1, last_status="posted"))
    with patch("scholarposter.cli.load_config") as cfg, \
         patch("scholarposter.cli.StateManager") as sm, \
         patch("scholarposter.cli.load_dotenv"), \
         patch("scholarposter.cli._build_mastodon_client", side_effect=RuntimeError):
        cfg.return_value.logging.level = "INFO"
        sm.from_config.return_value = real
        config_file = tmp_path / "config.toml"
        config_file.write_text('[mastodon]\ninstance="https://x.org"\ncredentials_file="t.secret"\n')
        result = runner.invoke(app, ["status", "--config", str(config_file)])
    assert result.exit_code == 0, result.output
    assert ("token_expires_in=" in result.output) is shown
