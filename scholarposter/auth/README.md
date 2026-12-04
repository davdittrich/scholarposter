# auth

## Overview
OAuth setup for LinkedIn and Mastodon. It holds the Typer sub-app `auth`, the local callback receiver, and the LinkedIn token exchange.

## Interface
- [cli.py:auth_app] - `typer.Typer`; mounted as `auth` in [../cli.py:app].
- [cli.py:linkedin] - command `auth linkedin` (`--config`, `--port` default 8080).
- [cli.py:mastodon_auth] - command `auth mastodon` (`--config`, `--port` default 8080).
- [cli.py:SETUP_INSTRUCTIONS] - text shown when prerequisites are missing.
- [callback.py:OAuthError] - carries `exit_code` (default 2).
- [callback.py:wait_for_callback_desktop] - `(port, expected_state=None, timeout=120.0) -> code`.
- [callback.py:wait_for_callback_headless] - `(expected_state=None) -> code`; reads a pasted URL from stdin.
- [callback.py:is_headless] - true when none of `DISPLAY`, `WAYLAND_DISPLAY`, `BROWSER` is set.
- [oauth.py:exchange_code] - `(code, redirect_uri, client_id, client_secret) -> dict`.
- [oauth.py:fetch_member_urn] - `(access_token) -> "urn:li:person:<sub>"`.
- [oauth.py:OAuthHardError] - non-recoverable OAuth error.

## Invariants
- The desktop callback server binds `127.0.0.1` only [callback.py:wait_for_callback_desktop].
- A `state` mismatch raises `OAuthError` in both desktop and headless modes (CSRF guard) when `expected_state` is not `None` [callback.py].
- The desktop handler also requires both `code` and `state` in the callback, else `OAuthError` "Invalid callback: missing code or state parameter" [callback.py:_CallbackHandler.do_GET]. `mastodon_auth` passes `expected_state=None` and its authorization URL has no `state`: the desktop Mastodon flow has no CSRF guard, and a callback without `state` is rejected [cli.py:mastodon_auth].
- A busy port, timeout, or denied authorization raises `OAuthError` [callback.py:wait_for_callback_desktop].
- A non-200 token or userinfo response raises `OAuthHardError`; a userinfo body without `sub` raises it too [oauth.py].
- LinkedIn authorization requests scope `openid profile w_member_social` [cli.py:linkedin].
- Mastodon authorization requests scope `read` [cli.py:mastodon_auth].
- Credential files get mode 0o600; `config.toml` update is atomic, keeps other sections, and creates its temp file at 0o600, so a newly created temp file leaves `config.toml` at 0o600 [cli.py:mastodon_auth] [cli.py:_update_config_toml].
- Successful LinkedIn re-auth replaces the whole `PlatformState` (`auth_status="normal"`, `refresh_warning_last_sent=None`) under the state lock [cli.py:linkedin].
- `auth linkedin` maps only `OAuthError` to an exit code. `OAuthHardError` from the token or userinfo call, or a `KeyError` on `tokens["access_token"]`, surfaces as a traceback [cli.py:linkedin].
- Mastodon: the instance URL is normalized to `https://`; `http://` exits 2. Headless mode uses redirect URI `urn:ietf:wg:oauth:2.0:oob` and `typer.prompt` for the code. Credential files are `pytooter_clientcred.secret` and `pytooter_usercred.secret` beside the config. An interactive re-run (no `MASTODON_INSTANCE` in `.env`) with existing user credentials asks before overwriting [cli.py:mastodon_auth].

## Side Effects
- Opens a browser (`webbrowser.open`) in desktop mode [cli.py].
- Opens a local HTTP listener [callback.py:_OAuthHTTPServer].
- HTTPS calls to `https://www.linkedin.com/oauth/v2/accessToken` and `https://api.linkedin.com/v2/userinfo` [oauth.py].
- Network calls `Mastodon.create_app` and `Mastodon.log_in` to the instance [cli.py:mastodon_auth].
- Writes `.env` next to the config via [../env_writer.py:write_env] (`LINKEDIN_ACCESS_TOKEN`, `LINKEDIN_OWNER_URN`, `LINKEDIN_TOKEN_EXPIRES_AT`; `MASTODON_INSTANCE`), the Mastodon client and user credential files, and `config.toml` (`[mastodon].instance`, `credentials_file`) [cli.py].
- Mutates `state.json` via [../state.py:StateManager.update_platform_state] [cli.py:linkedin].

## Verification
- Run: `source .venv/bin/activate && pytest`
