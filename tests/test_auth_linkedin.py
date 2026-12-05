"""Tests for scholarposter auth linkedin command."""
from unittest.mock import patch

from typer.testing import CliRunner

from scholarposter.auth.cli import auth_app
from scholarposter.auth.oauth import OAuthHardError

runner = CliRunner()


def test_hard_error_exit_2_no_secret_in_output(tmp_path):
    secret = "s3cr3t-value"
    (tmp_path / ".env").write_text(f"LINKEDIN_CLIENT_ID=cid\nLINKEDIN_CLIENT_SECRET={secret}\n")
    config = tmp_path / "config.toml"
    config.write_text('[mastodon]\ninstance = "https://x.org"\ncredentials_file = "t.secret"\n')

    with (
        patch("scholarposter.auth.cli.is_headless", return_value=True),
        patch("scholarposter.auth.cli.wait_for_callback_headless", return_value="c"),
        patch("scholarposter.auth.cli.exchange_code",
              side_effect=OAuthHardError("Token exchange failed: HTTP 400")),
    ):
        result = runner.invoke(auth_app, ["linkedin", "--config", str(config)])

    assert result.exit_code == 2, result.output
    assert secret not in result.output


def test_value_error_exits_2_short_no_secret(tmp_path):
    """A ValueError (e.g. resp.json()) must not leave a traceback or its text."""
    (tmp_path / ".env").write_text("LINKEDIN_CLIENT_ID=cid\nLINKEDIN_CLIENT_SECRET=csecret")
    config = tmp_path / "config.toml"
    config.write_text('[mastodon]\ninstance = "https://x.org"\ncredentials_file = "t.secret"\n')

    with (
        patch("scholarposter.auth.cli.is_headless", return_value=True),
        patch("scholarposter.auth.cli.wait_for_callback_headless", return_value="c"),
        patch("scholarposter.auth.cli.exchange_code", side_effect=ValueError("body has SECRET-TOKEN")),
    ):
        result = runner.invoke(auth_app, ["linkedin", "--config", str(config)])

    assert result.exit_code == 2, repr(result.exception)
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert "SECRET-TOKEN" not in result.output
    assert "Error:" in result.output


def test_typer_exit_keeps_its_own_code(tmp_path):
    import typer
    (tmp_path / ".env").write_text("LINKEDIN_CLIENT_ID=cid\nLINKEDIN_CLIENT_SECRET=csecret")
    config = tmp_path / "config.toml"
    config.write_text('[mastodon]\ninstance = "https://x.org"\ncredentials_file = "t.secret"\n')

    with (
        patch("scholarposter.auth.cli.is_headless", return_value=True),
        patch("scholarposter.auth.cli.wait_for_callback_headless", side_effect=typer.Exit(code=7)),
    ):
        result = runner.invoke(auth_app, ["linkedin", "--config", str(config)])

    assert result.exit_code == 7


def test_missing_config_exits_2_before_any_write(tmp_path):
    """The config loads before the OAuth flow: a missing config starts no flow and writes nothing."""
    env_text = "LINKEDIN_CLIENT_ID=cid\nLINKEDIN_CLIENT_SECRET=csecret"
    (tmp_path / ".env").write_text(env_text)
    config = tmp_path / "config.toml"  # never created

    with (
        patch("scholarposter.auth.cli.is_headless", return_value=True),
        patch("scholarposter.auth.cli.wait_for_callback_headless", return_value="c") as callback,
        patch("scholarposter.auth.cli.exchange_code",
              return_value={"access_token": "tok123", "expires_in": 5000000}),
        patch("scholarposter.auth.cli.fetch_member_urn", return_value="urn:li:person:abc"),
    ):
        result = runner.invoke(auth_app, ["linkedin", "--config", str(config)])

    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert "config" in result.output.lower()
    callback.assert_not_called()
    assert (tmp_path / ".env").read_text() == env_text
    assert sorted(p.name for p in tmp_path.iterdir()) == [".env"]


def test_auth_linkedin_lock_busy_names_saved_token(tmp_path):
    """A cron run holds the lock: say the token is saved and state is still expired; no bare class name."""
    from scholarposter.config import load_config
    from scholarposter.models import PlatformState
    from scholarposter.state import StateManager

    (tmp_path / ".env").write_text("LINKEDIN_CLIENT_ID=cid\nLINKEDIN_CLIENT_SECRET=csecret")
    config = tmp_path / "config.toml"
    config.write_text('[mastodon]\ninstance = "https://x.org"\ncredentials_file = "t.secret"\n')
    holder = StateManager.from_config(load_config(config), tmp_path)
    holder.update_platform_state("linkedin", PlatformState(auth_status="auth_expired"))
    assert holder.acquire_lock() is True
    try:
        with (
            patch("scholarposter.auth.cli.is_headless", return_value=True),
            patch("scholarposter.auth.cli.wait_for_callback_headless", return_value="c"),
            patch("scholarposter.auth.cli.exchange_code",
                  return_value={"access_token": "tok123", "expires_in": 5000000}),
            patch("scholarposter.auth.cli.fetch_member_urn", return_value="urn:li:person:abc"),
        ):
            result = runner.invoke(auth_app, ["linkedin", "--config", str(config)])
    finally:
        holder.release_lock()

    assert result.exit_code == 2, result.output
    assert "tok123" in (tmp_path / ".env").read_text()
    assert "another scholarposter command is running" in result.output
    assert "auth_expired" in result.output
    assert "scholarposter auth linkedin" in result.output
    assert "RuntimeError" not in result.output
    assert holder.load_state()["linkedin"]["auth_status"] == "auth_expired"
