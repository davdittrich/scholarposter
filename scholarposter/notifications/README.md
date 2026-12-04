# notifications

## Overview
Failure notifiers. Each backend sends one message per failed cross-post.

## Interface
- [base.py:BaseNotifier] - ABC; `format_message(platform, toot_id, error) -> str` (UTC ISO timestamp prefix) and abstract `notify(platform, toot_id, error) -> None`.
- [email.py:EmailNotifier] - `(smtp_host, smtp_port, from_addr, to_addr)`.
- [ntfy.py:NtfyNotifier] - `(topic, server="https://ntfy.sh")`.
- [signal.py:SignalNotifier] - `(api_url, phone_number, recipients)`.
- Backends are built from config in [../cli.py:_build_notifiers].

## Invariants
- Every `notify` catches exceptions from the network send and logs a warning. Work outside the `try` can still raise: `format_message` in ntfy and signal, and in email the `EmailMessage` build and header assignment (an address with a newline raises `ValueError`) [email.py:EmailNotifier.notify] [ntfy.py:NtfyNotifier.notify] [signal.py:SignalNotifier.notify].
- Network timeout is 10 s in all three backends.
- Email: port 465 uses `SMTP_SSL`; other ports call `ehlo()` and use STARTTLS (then `ehlo()` again) when the server offers it. If it does not, the message goes in cleartext, and login still runs over plaintext when both credentials are set. Login happens only if both `SMTP_USER` and `SMTP_PASSWORD` are set [email.py:EmailNotifier._authenticate_and_send].
- Signal: `api_url` is stripped of a trailing `/` [signal.py:SignalNotifier.__init__].

## Side Effects
- Email: SMTP connection and message send with subject `scholarposter failure: {platform}`; reads `SMTP_USER`, `SMTP_PASSWORD` [email.py].
- ntfy: HTTP POST to `{server}/{topic}` with headers `Title: scholarposter failure`, `Priority: high`, `Tags: warning,scholarposter` [ntfy.py].
- Signal: HTTP POST to `{api_url}/v2/send` with JSON body `{message, number, recipients}` [signal.py].

## Verification
- Run: `source .venv/bin/activate && pytest`
