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
    config.write_text("")

    with (
        patch("scholarposter.auth.cli.is_headless", return_value=True),
        patch("scholarposter.auth.cli.wait_for_callback_headless", return_value="c"),
        patch("scholarposter.auth.cli.exchange_code",
              side_effect=OAuthHardError("Token exchange failed: HTTP 400")),
    ):
        result = runner.invoke(auth_app, ["linkedin", "--config", str(config)])

    assert result.exit_code == 2, result.output
    assert secret not in result.output


def test_missing_config_keeps_tokens_and_exits_2(tmp_path):
    """load_config runs after the token write: a missing config must not lose the token or raise."""
    (tmp_path / ".env").write_text("LINKEDIN_CLIENT_ID=cid\nLINKEDIN_CLIENT_SECRET=csecret\n")
    config = tmp_path / "config.toml"  # never created

    with (
        patch("scholarposter.auth.cli.is_headless", return_value=True),
        patch("scholarposter.auth.cli.wait_for_callback_headless", return_value="c"),
        patch("scholarposter.auth.cli.exchange_code",
              return_value={"access_token": "tok123", "expires_in": 5000000}),
        patch("scholarposter.auth.cli.fetch_member_urn", return_value="urn:li:person:abc"),
    ):
        result = runner.invoke(auth_app, ["linkedin", "--config", str(config)])

    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert "tok123" in (tmp_path / ".env").read_text()
    assert "config" in result.output.lower()
