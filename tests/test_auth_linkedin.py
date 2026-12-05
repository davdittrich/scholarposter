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
