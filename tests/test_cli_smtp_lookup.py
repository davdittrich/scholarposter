"""mastodon-2a7.4: the notifier build and the discovery digest pick the same email backend."""
import json
from unittest.mock import patch

from typer.testing import CliRunner

from scholarposter.cli import _build_notifiers, app
from scholarposter.config import NotificationBackendConfig
from tests.test_ranking import _paper

_TOML = (
    '[mastodon]\ninstance = "https://fediscience.org"\ncredentials_file = "test.secret"\n\n'
    '[discovery]\nenabled = true\ndigest_email = "digest@example.com"\n\n'
    '[[notifications.backends]]\ntype = "email"\nsmtp_host = "partial.example"\n\n'
    '[[notifications.backends]]\ntype = "email"\nsmtp_host = "good.example"\nsmtp_port = 2525\n'
    'from_addr = "a@good.example"\nto_addr = "b@good.example"\n'
)


def _digest_kwargs(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text(_TOML)
    (tmp_path / "bibliography.json").write_text(json.dumps([{"doi": "10.1/seed", "title": "S", "authors": ["A"]}]))
    with (
        patch("scholarposter.discovery.graph.cited_by", return_value=[_paper(doi="10.1/new")]),
        patch("scholarposter.cli.send_digest") as send,
    ):
        result = CliRunner().invoke(app, ["discover", "--config", str(cfg), "--mode", "cited-by", "--email-digest"])
    assert result.exit_code == 0, result.output
    return send.call_args.kwargs


def test_discover_skips_a_backend_the_notifier_build_rejects(tmp_path):
    kwargs = _digest_kwargs(tmp_path)
    notifiers = _build_notifiers([
        NotificationBackendConfig(type="email", smtp_host="partial.example"),
        NotificationBackendConfig(type="email", smtp_host="good.example", from_addr="a@good.example", to_addr="b@good.example"),
    ])
    assert len(notifiers) == 1
    assert kwargs["smtp_host"] == "good.example"
    assert kwargs["smtp_port"] == 2525
    assert kwargs["from_addr"] == "a@good.example"


def test_both_sites_use_the_single_lookup(tmp_path):
    fake = NotificationBackendConfig(
        type="email", smtp_host="patched.example", smtp_port=26, from_addr="p@x", to_addr="q@x",
    )
    with patch("scholarposter.cli._email_backends", side_effect=lambda backends: iter([fake])):
        kwargs = _digest_kwargs(tmp_path)
        notifiers = _build_notifiers([NotificationBackendConfig(type="email")])
    assert kwargs["smtp_host"] == "patched.example"
    assert len(notifiers) == 1
