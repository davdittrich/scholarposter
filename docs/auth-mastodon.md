# Mastodon authentication

scholarposter authenticates with your Mastodon instance via OAuth. You click
"Authorize" in your browser and the token is saved automatically.

---

## Automated setup

```bash
scholarposter auth mastodon --config /path/to/config.toml
```

The command:
- Prompts for your instance URL (or reads `MASTODON_INSTANCE` from `.env`)
- Registers a "scholarposter" app with your instance
- Opens your browser to the Mastodon authorization page
- Sends a random `state` value and rejects a callback with another one
- Captures the authorization code and exchanges it for an access token
- Saves the token to `pytooter_usercred.secret` and updates `config.toml`

On headless servers (no display), the command prints the authorization URL. Mastodon
displays the code directly on the page. Paste it into the terminal prompt.

2FA works without extra steps: the browser handles it.

---

## Token lifecycle

Mastodon tokens do not expire unless you revoke them from Settings → Authorized apps.
If a token is revoked, scholarposter detects the 401 error and asks you to re-run
`scholarposter auth mastodon`. `run` and `retry` also send this message to your
notification backends, at most once a day. The date is kept in `state.json` under
`mastodon`. `--dry-run` sends no notification.

There is no automatic token re-creation, because the OAuth flow requires browser interaction.

---

## Troubleshooting

| Symptom | Fix |
|---------|-----|
| `Mastodon token revoked` | Re-run `scholarposter auth mastodon` |
| `Could not reach {instance}` | Check the URL. It must be HTTPS |
| `Authorization timed out. Run the auth command again.` | Click "Authorize" within 120 seconds |
| `Invalid state parameter` | The callback did not match this run (possible CSRF). Run the command again |
| `Token exchange failed` | The authorization code may have expired. Try again |

---

## Security notes

- `.secret` files contain plain-text tokens. `scholarposter auth mastodon` writes them with mode 600.
- Only `MASTODON_INSTANCE` is stored in `.env`, with no email or password.
- The OAuth scope is `read` only, so scholarposter cannot post to or modify your Mastodon account.

## Migration from older versions

Versions before the OAuth rewrite used `MASTODON_EMAIL` and `MASTODON_PASSWORD` in `.env`. These variables are now ignored, because Mastodon 4.4.0 removed the password grant. If your `.env` still has them, they cause no harm (no code reads them) but you should remove them and re-run `scholarposter auth mastodon` to obtain an OAuth token.
