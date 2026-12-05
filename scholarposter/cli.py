"""CLI entry point for scholarposter."""
from __future__ import annotations

import difflib
import importlib.metadata
import importlib.resources
import os
import re
import sys
import time
import tomllib
from contextlib import contextmanager
from datetime import date, datetime, timezone
from functools import partial
from pathlib import Path
from typing import Any, Callable, Iterator, NoReturn, Optional

import typer
from dotenv import load_dotenv
from loguru import logger
from mastodon import Mastodon, MastodonAPIError

from scholarposter.audit.log import build_audit_record
from scholarposter.collector import MastodonCollector
from pydantic import ValidationError

from scholarposter.config import ConfigError, EnrichmentConfig, NotificationBackendConfig, PlatformConfig, ScholarposterConfig, load_config
from scholarposter.enrichment.pipeline import EnrichmentPipeline
from scholarposter.filters import evaluate_filters
from scholarposter.models import BibliographyEntry, PlatformState, PostResult, PostStatus, UnifiedPost
from scholarposter.notifications.base import BaseNotifier
from scholarposter.notifications.ntfy import NtfyNotifier
from scholarposter.auth.cli import auth_app
from scholarposter.discovery.digest import format_table, send_digest
from scholarposter.discovery.ranking import rank
from scholarposter.state import StateManager, atomic_write, parse_utc, read_records

app = typer.Typer(help="Mastodon cross-poster for academics.")
app.add_typer(auth_app, name="auth")

VALID_PLATFORMS = {"bluesky", "linkedin", "all"}
_POSTING_PLATFORMS = VALID_PLATFORMS - {"all"}
_CONFIG_NOT_FOUND = (
    "Config not found: {config}\n"
    "Run install.sh, or copy scholarposter/data/config.example.toml to config.toml. "
    "Later, run `scholarposter config-update` to add new options."
)

# FR-98: URL regex for extracting numeric toot ID from Mastodon URLs.
# Matches both /@<user>/<id> and /users/<user>/statuses/<id> formats.
_TOOT_URL_RE = re.compile(
    r"https?://[^/]+/(?:@[^/]+|users/[^/]+/statuses)/(\d+)"
)

_SET_WATERMARK_USAGE = (
    "Usage:\n"
    "  scholarposter set-watermark --toot-id 113456789012345678\n"
    "  scholarposter set-watermark --toot-url 'https://mastodon.social/@you/113456789012345678'\n"
    "  scholarposter set-watermark --date 2026-01-15"
)

_REDACT_BEARER = re.compile(r"Bearer \S+")
_REDACT_SECRETS = re.compile(
    r"(password|secret|token|api_key)=[^\s&]+", re.IGNORECASE
)
# FR-64: OAuth-specific redaction — scoped to OAuth context
_REDACT_OAUTH = re.compile(r"(code|state)=[^\s&]+")


def _redact(msg: str) -> str:
    """Redact sensitive patterns from a log message."""
    msg = _REDACT_BEARER.sub("Bearer [REDACTED]", msg)
    msg = _REDACT_SECRETS.sub(r"\1=[REDACTED]", msg)
    # FR-64: redact OAuth code/state only in OAuth-related contexts
    if "/oauth/" in msg or "/callback" in msg:
        msg = _REDACT_OAUTH.sub(r"\1=[REDACTED]", msg)
    return msg


def _redact_filter(record: dict[str, Any]) -> bool:
    record["message"] = _redact(record["message"])
    return True


def setup_logging(level: str = "INFO", log_file: Optional[str] = None,
                  rotation: str = "10 MB", retention: str = "30 days") -> None:
    logger.remove()
    logger.add(sys.stderr, level=level, filter=_redact_filter)  # type: ignore[arg-type]
    if log_file:
        logger.add(log_file, level=level, rotation=rotation, retention=retention,
                   filter=_redact_filter)  # type: ignore[arg-type]


# A present config file that fails to parse or validate must stop the command: falling back to defaults
# would give the default summarizer chain, which reaches cloud agy.
_REJECTED_CONFIG = (ConfigError, ValidationError, tomllib.TOMLDecodeError)


def _exit_on_config_error(exc: Exception) -> NoReturn:
    """One owner of the rule: a config that fails validation prints one message and exits 1."""
    typer.echo(f"Config error: {exc}", err=True)
    raise typer.Exit(code=1)


def _require_config(config: Path) -> ScholarposterConfig:
    """One owner of the load rule for the commands that need a config: a missing or invalid file exits 1."""
    try:
        return load_config(config)
    except FileNotFoundError:
        typer.echo(_CONFIG_NOT_FOUND.format(config=config), err=True)
        raise typer.Exit(code=1)
    except Exception as e:
        _exit_on_config_error(e)


@contextmanager
def _locked_command(
    config: Path, verbose: bool, quiet: bool, dry_run: bool, busy_msg: str,
) -> Iterator[tuple[ScholarposterConfig, StateManager, Path]]:
    """The preamble of `run` and `retry`: config, logging, state and the process lock.

    Yields (cfg, state_mgr, env_path) with the lock held and releases it on exit. A held lock exits 0:
    another instance is running, which is no error for cron (FR-40).
    """
    env_path = config.parent.resolve() / ".env"
    load_dotenv(dotenv_path=env_path)
    cfg = _require_config(config)
    log_level = "DEBUG" if verbose else ("WARNING" if quiet else cfg.logging.level)
    # Resolve against the config directory like the state files; an absolute path stays absolute.
    log_file = None if dry_run or not cfg.logging.file else str(config.parent.resolve() / cfg.logging.file)
    setup_logging(level=log_level, log_file=log_file)
    _check_env_permissions(cfg, env_path)
    state_mgr = StateManager.from_config(cfg, config.parent.resolve())
    if not state_mgr.acquire_lock():
        logger.info(busy_msg)
        raise typer.Exit(code=0)
    try:
        yield cfg, state_mgr, env_path
    finally:
        state_mgr.release_lock()


def _alerting(
    cfg: ScholarposterConfig, state_mgr: StateManager, dry_run: bool,
) -> tuple[list[BaseNotifier], Optional[Callable[[str, str], None]]]:
    """(notifiers, alert) for a command that holds the lock. A dry run sends no notice and writes no state: it gets neither."""
    if dry_run:
        return [], None
    notifiers = _build_notifiers(cfg.notifications.backends)
    return notifiers, partial(_alert_once_per_day, state_mgr, notifiers)


def _load_config_and_state(config: Path) -> tuple[StateManager, Optional[Any]]:
    """Load config and construct StateManager.

    Returns (state_mgr, cfg). A present config that fails validation exits 1 (no default-chain fallback).
    On any other config failure, returns (StateManager(), None).
    """
    try:
        cfg = load_config(config)
    except _REJECTED_CONFIG as e:
        _exit_on_config_error(e)
    except Exception:
        return StateManager(), None
    return StateManager.from_config(cfg, config.parent.resolve()), cfg


def _load_bibliography_or_exit(state_mgr: StateManager) -> list[dict]:
    """A corrupt bibliography file was moved to .bak: print that message and exit 1."""
    try:
        return state_mgr.load_bibliography()
    except ValueError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(code=1)


def _check_env_permissions(cfg, env_path: Path) -> None:
    """Warn if the config-directory .env or the credentials file is world- or group-readable."""
    paths_to_check: list[str] = []
    if env_path.exists():
        paths_to_check.append(str(env_path))
    if cfg:
        cred = Path(cfg.mastodon.credentials_file)
        if cred.exists():
            paths_to_check.append(str(cred))
    for path in paths_to_check:
        mode = os.stat(path).st_mode
        if mode & 0o077:
            logger.warning(
                f"{path} has unsafe permissions "
                f"(mode {oct(mode & 0o777)}). Recommend: chmod 600 {path}"
            )


def _build_notifiers(backends: list[NotificationBackendConfig]) -> list[BaseNotifier]:
    notifiers: list[BaseNotifier] = []
    for cfg in backends:
        if cfg.type == "ntfy":
            if not cfg.topic:
                logger.warning("ntfy backend configured without a topic, skipping.")
                continue
            notifiers.append(NtfyNotifier(
                topic=cfg.topic,
                server=cfg.server or "https://ntfy.sh",
            ))
        elif cfg.type == "signal":
            if not cfg.api_url or not cfg.phone_number or not cfg.recipients:
                logger.warning("signal backend missing api_url, phone_number, or recipients, skipping.")
                continue
            from scholarposter.notifications.signal import SignalNotifier
            notifiers.append(SignalNotifier(
                api_url=cfg.api_url,
                phone_number=cfg.phone_number,
                recipients=cfg.recipients,
            ))
        elif cfg.type != "email":
            logger.warning(f"Unknown notification backend type: {cfg.type}")
    from scholarposter.notifications.email import EmailNotifier
    notifiers.extend(
        EmailNotifier(smtp_host=cfg.smtp_host, smtp_port=cfg.smtp_port, from_addr=cfg.from_addr, to_addr=cfg.to_addr)
        for cfg in _email_backends(backends)
    )
    return notifiers


def _email_backends(backends: list[NotificationBackendConfig]) -> Iterator[NotificationBackendConfig]:
    """The email backends that can send: the one rule for the notifier build and the discovery digest."""
    for cfg in backends:
        if cfg.type != "email":
            continue
        if not cfg.smtp_host or not cfg.from_addr or not cfg.to_addr:
            logger.warning("email backend missing smtp_host, from_addr, or to_addr, skipping.")
            continue
        yield cfg


@app.command()
def run(
    config: Path = typer.Option(Path("config.toml"), "--config", help="Path to config.toml"),
    platform: str = typer.Option("all", "--platform", help="Platform to post to: bluesky, linkedin, all"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Simulate posting without making API calls"),
    verbose: bool = typer.Option(False, "--verbose", help="Enable DEBUG logging"),
    quiet: bool = typer.Option(False, "--quiet", help="Suppress INFO logging"),
) -> None:
    """Cross-post the oldest unprocessed Mastodon toot to configured platforms."""
    if platform not in VALID_PLATFORMS:
        typer.echo(f"Invalid platform '{platform}'. Choose from: {', '.join(sorted(VALID_PLATFORMS))}", err=True)
        raise typer.Exit(code=2)

    with _locked_command(
        config, verbose, quiet, dry_run, "Another instance is already running. Exiting cleanly.",
    ) as (cfg, state_mgr, _):
        # Dry-run writes no durable state beyond the audit line and the caches: it keeps old audit records.
        if not dry_run:
            state_mgr.prune_audit()
        notifiers, alert = _alerting(cfg, state_mgr, dry_run)

        mastodon = _build_mastodon_client(cfg, alert)
        collector = MastodonCollector(mastodon)
        pipeline = EnrichmentPipeline(config=cfg.enrichment, cache=state_mgr)
        enriched: dict[str, UnifiedPost] = {}  # one enrichment per toot, however many platforms post it

        platforms_to_run = (
            list(cfg.platforms.keys()) if platform == "all" else [platform]
        )

        # B1: lazy init — only call mastodon.me() when a first enabled platform is reached
        user_id: Optional[str] = None

        # FR-60: LinkedIn refresh token expiry warning (7 days)
        _check_linkedin_token_expiry(alert)

        for plat in platforms_to_run:
            if plat not in cfg.platforms:
                logger.warning(f"Platform '{plat}' not configured, skipping.")
                continue
            plat_cfg = cfg.platforms[plat]
            if not plat_cfg.enabled:
                continue

            if user_id is None:
                user_id = mastodon.me()["id"]

            _run_platform(
                plat, plat_cfg, user_id, cfg=cfg, state_mgr=state_mgr, collector=collector,
                pipeline=pipeline, enriched=enriched, notifiers=notifiers, dry_run=dry_run,
            )


def _run_platform(
    plat: str,
    plat_cfg: PlatformConfig,
    user_id: str,
    *,
    cfg: ScholarposterConfig,
    state_mgr: StateManager,
    collector: MastodonCollector,
    pipeline: EnrichmentPipeline,
    enriched: dict[str, UnifiedPost],
    notifiers: list[BaseNotifier],
    dry_run: bool,
) -> None:
    """One platform of a `run`: pick the oldest toot that passes the filters, enrich it, post it, record the outcome."""
    since_id = state_mgr.get_since_id(plat)
    posts = collector.fetch_unprocessed(user_id=user_id, since_id=since_id)
    if not posts:
        logger.info(f"[{plat}] No unprocessed toots found.")
        return

    # FR-8: evaluate filters BEFORE enrichment (fail fast, don't waste API calls)
    post = None
    for candidate in posts:
        filter_result = evaluate_filters(candidate, plat_cfg.filters)
        if filter_result.passed:
            post = candidate
            break
        logger.info(f"[{plat}] Toot {candidate.source_id} filtered: {filter_result.reason}")
    if post is None:
        newest = max(int(p.source_id) for p in posts)
        if not dry_run and _is_newer(state_mgr, plat, newest):
            state_mgr.update_platform_state(plat, PlatformState(last_toot_id=newest, last_status="skipped"))
        return

    if post.source_id not in enriched:
        enriched[post.source_id] = pipeline.enrich(post)
    post = enriched[post.source_id]

    result = _dispatch_with_retry(plat, post, plat_cfg, dry_run, cfg=cfg, state_mgr=state_mgr)

    repeat = _is_repeat_failure(state_mgr, plat, post, result)
    _record_outcome(state_mgr, cfg, plat, post, result, dry_run)

    if result.status == PostStatus.POSTED:
        logger.info(f"[{plat}] Posted {post.source_id}: {result.post_url}")
    else:
        logger.error(f"[{plat}] Failed to post {post.source_id}: {result.error}")
        for notifier in [] if repeat else notifiers:
            try:
                notifier.notify(plat, post.source_id, result.error or "unknown error")
            except Exception as e:
                logger.warning(f"Notification dispatch failed: {e}")


def _is_newer(state_mgr: StateManager, platform: str, toot_id: int) -> bool:
    """The watermark rule: `last_toot_id` only moves forward."""
    current = state_mgr.get_since_id(platform)
    return current is None or toot_id > current


def _is_repeat_failure(state_mgr: StateManager, platform: str, post: UnifiedPost, result: PostResult) -> bool:
    """True when state already holds this error for this toot: the notice went out on an earlier run."""
    entry = state_mgr.load_state().get(platform, {})
    last = (entry.get("recent_errors") or [{}])[-1]
    return entry.get("last_error") == result.error and last.get("toot_id") == post.source_id


def _record_outcome(
    state_mgr: StateManager,
    cfg: ScholarposterConfig,
    platform: str,
    post: UnifiedPost,
    result: PostResult,
    dry_run: bool,
) -> None:
    """Audit, then (not in dry-run) write state and bibliography. The one owner of the watermark.

    SKIPPED means no post was attempted, and a retryable FAILED means no post exists: neither
    moves `last_toot_id`, so the next run tries the toot again. POSTED and a permanent FAILED
    move it only to a newer toot, so a retry of an older toot cannot rewind it.
    """
    # FR-90: audit log — one record per (toot, platform), outside dry_run guard
    if cfg.audit.enabled:
        state_mgr.append_audit(build_audit_record(
            toot_id=post.source_id, platform=platform, post=post, result=result, dry_run=dry_run,
        ))
    if dry_run:
        return

    toot_id = int(post.source_id)
    fields: dict[str, Any] = {}
    unsent = result.status == PostStatus.SKIPPED or (result.status == PostStatus.FAILED and result.retryable)
    if not unsent and _is_newer(state_mgr, platform, toot_id):
        fields["last_toot_id"] = toot_id
    if result.auth_expired:
        fields["auth_status"] = "auth_expired"
    # FR-37: set last_posted_at on success only (an unset field keeps the stored value); last_error on failure
    if result.status == PostStatus.POSTED:
        fields["last_posted_at"] = datetime.now(timezone.utc)
    state_mgr.update_platform_state(platform, PlatformState(
        last_status=result.status.value,
        last_error=result.error,
        **fields,
    ), toot_id=toot_id)

    if result.status == PostStatus.POSTED:
        # The toot is already posted: a bibliography failure must not abort the run.
        try:
            for link in post.links:
                if link.doi and link.title:
                    authors: list[str] = []
                    pub_year: Optional[int] = None
                    cached = state_mgr.cache_get(f"doi:{link.doi}")
                    if cached:
                        authors = cached.get("authors", [])
                        pub_year = cached.get("year")
                    state_mgr.append_bibliography(BibliographyEntry(
                        doi=link.doi,
                        title=link.title,
                        authors=authors,
                        abstract=link.description or "",
                        url=link.resolved_url or link.original_url,
                        shared_at=datetime.now(timezone.utc),
                        publication_year=pub_year,
                        platforms=[platform],
                        source_toot_id=post.source_id,
                    ))
        except Exception as e:
            logger.error(f"[{platform}] Bibliography not updated for toot {post.source_id}: {e}")


def _build_mastodon_client(
    cfg: ScholarposterConfig,
    alert: Optional[Callable[[str, str], None]] = None,
) -> Mastodon:
    """Construct Mastodon client with token validation. Exits 1 on 401 with re-auth instructions (and `alert`, once a day)."""
    mastodon_client = Mastodon(
        access_token=cfg.mastodon.credentials_file,
        api_base_url=cfg.mastodon.instance,
    )
    try:
        mastodon_client.account_verify_credentials()
        return mastodon_client
    except MastodonAPIError as e:
        if getattr(getattr(e, "response", None), "status_code", None) == 401:
            msg = "Mastodon token revoked. Run `scholarposter auth mastodon` to re-authorize."
            logger.error(msg)
            if alert:
                alert("mastodon", msg)
            raise typer.Exit(code=1)
        else:
            logger.warning(f"Mastodon verify_credentials failed: {_redact(str(e))}")
            return mastodon_client
    except Exception as e:
        logger.warning(f"Mastodon verify_credentials failed (non-API): {_redact(str(e))}")
        return mastodon_client


def _dispatch_post(
    platform: str,
    post: UnifiedPost,
    plat_cfg: PlatformConfig,
    dry_run: bool,
    cfg: Optional[ScholarposterConfig] = None,
    state_mgr: Optional[StateManager] = None,
) -> PostResult:
    """Instantiate adapter and post. Validates credentials before API calls."""
    if platform == "bluesky":
        email = os.environ.get("BLUESKY_EMAIL")
        password = os.environ.get("BLUESKY_PASSWORD")
        if not email or not password:
            return PostResult(
                platform=platform,
                status=PostStatus.SKIPPED,
                error="Missing BLUESKY_EMAIL or BLUESKY_PASSWORD env vars",
            )
        from atproto import Client
        from scholarposter.adapters.bluesky import BlueskyAdapter
        client = Client()
        try:
            client.login(email, password)
        except Exception as e:
            return PostResult(platform=platform, status=PostStatus.SKIPPED,
                              error=f"Bluesky login failed: {_redact(str(e))}")
        adapter = BlueskyAdapter(client=client, hashtag_rules=plat_cfg.hashtag_rules, media_config=plat_cfg.media, include_source_link=plat_cfg.include_source_link)
    elif platform == "linkedin":
        # FR-63: check auth state (expired token)
        if state_mgr:
            li_state = state_mgr.load_state().get("linkedin", {})
            if li_state.get("auth_status") == "auth_expired":
                return PostResult(platform=platform, status=PostStatus.SKIPPED,
                    error="LinkedIn token expired. Run: scholarposter auth linkedin")

        token = os.environ.get("LINKEDIN_ACCESS_TOKEN")
        owner = os.environ.get("LINKEDIN_OWNER_URN")
        if not token or not owner:
            return PostResult(
                platform=platform,
                status=PostStatus.SKIPPED,
                error="Missing LINKEDIN_ACCESS_TOKEN or LINKEDIN_OWNER_URN env vars",
            )
        from scholarposter.adapters.linkedin import LinkedInAdapter
        adapter = LinkedInAdapter(
            access_token=token,
            owner_urn=owner,
            media_config=plat_cfg.media,
            enrichment_cfg=cfg.enrichment if cfg else None,
        )
    else:
        return PostResult(platform=platform, status=PostStatus.SKIPPED)

    return adapter.post(post, dry_run=dry_run)


def _dispatch_with_retry(platform: str, *args: Any, **kwargs: Any) -> PostResult:
    """`_dispatch_post`, plus up to 2 retries (1s, 2s) while the result says `retryable`. Used by run and retry."""
    result = _dispatch_post(platform, *args, **kwargs)
    for attempt in range(2):
        if not result.retryable:
            break
        logger.info(f"[{platform}] Retrying ({attempt+1}/2) after transient error: {result.error}")
        time.sleep(2 ** attempt)
        result = _dispatch_post(platform, *args, **kwargs)
    return result


_EXPIRY_WARN_DAYS = 7


def _linkedin_expiry() -> Optional[tuple[datetime, int]]:
    """(expiry, whole days left) from LINKEDIN_TOKEN_EXPIRES_AT; None when it is unset or unreadable."""
    expires = parse_utc(os.environ.get("LINKEDIN_TOKEN_EXPIRES_AT"))
    if expires is None:
        return None
    return expires, (expires - datetime.now(timezone.utc)).days


def _check_linkedin_token_expiry(alert: Optional[Callable[[str, str], None]]) -> None:
    """FR-60: Warn 7 days before LinkedIn access token expiry. Without an `alert` it only logs."""
    expiry = _linkedin_expiry()
    if expiry is None or expiry[1] > _EXPIRY_WARN_DAYS:
        return
    msg = f"LinkedIn token expires on {expiry[0].date()}. Run `scholarposter auth linkedin` to re-authorize."
    logger.warning(msg)
    if alert:
        alert("linkedin", msg)


def _alert_once_per_day(
    state_mgr: StateManager, notifiers: list[BaseNotifier], platform: str, message: str,
) -> None:
    """Send `message` to every notifier unless this platform's alert already went out today (UTC)."""
    today = datetime.now(timezone.utc).date()
    last_sent = state_mgr.load_state().get(platform, {}).get("refresh_warning_last_sent")
    try:
        if last_sent and date.fromisoformat(last_sent) == today:
            return
    except (ValueError, TypeError):
        pass
    for notifier in notifiers:
        try:
            notifier.notify(platform, "token-refresh", message)
        except Exception as e:
            logger.warning(f"Refresh notification failed: {e}")
    state_mgr.update_platform_state(platform, PlatformState(refresh_warning_last_sent=today))


@app.command()
def status(
    config: Path = typer.Option(Path("config.toml"), "--config", help="Path to config.toml"),
    verbose: bool = typer.Option(False, "--verbose", help="Enable DEBUG logging"),
    quiet: bool = typer.Option(False, "--quiet", help="Suppress INFO logging"),
) -> None:
    """Show last posted toot ID per platform."""
    try:
        cfg = load_config(config)
    except _REJECTED_CONFIG as e:
        _exit_on_config_error(e)
    except Exception as e:
        typer.echo(f"Warning: config load failed ({e}). Showing local state only.", err=True)
        cfg = None

    log_level = "DEBUG" if verbose else ("WARNING" if quiet else (cfg.logging.level if cfg else "INFO"))
    setup_logging(level=log_level)

    state_mgr = StateManager.from_config(cfg, config.parent.resolve()) if cfg else StateManager()
    # Only posting platforms: state also holds the "mastodon" alert date, which is no platform.
    state = {p: d for p, d in state_mgr.load_state().items() if p in _POSTING_PLATFORMS}

    if not state:
        typer.echo("No state recorded yet.")
        return

    # Try to get pending counts via Mastodon API
    pending_counts: dict[str, str] = {}
    if cfg:
        try:
            mastodon = _build_mastodon_client(cfg)
            user_id = mastodon.me()["id"]
            for plat, data in state.items():
                last_id = data.get("last_toot_id")
                if last_id:
                    kwargs: dict = {"exclude_replies": True, "limit": 50, "min_id": last_id}
                    toots = mastodon.account_statuses(user_id, **kwargs)
                    count = len(toots)
                    pending_counts[plat] = f"{count}+" if count >= 50 else str(count)
                else:
                    pending_counts[plat] = "?"
        except Exception as e:
            logger.debug(f"Could not fetch pending counts: {e}")

    # Load .env for token expiry display
    env_path = config.parent.resolve() / ".env"
    load_dotenv(dotenv_path=env_path)

    for plat, data in state.items():
        pending = pending_counts.get(plat, "?")

        # FR-62: LinkedIn auth status display
        if plat == "linkedin" and data.get("auth_status") == "auth_expired":
            typer.echo(f"{plat}: token expired — run `scholarposter auth linkedin`")
        else:
            extra = ""
            if plat == "linkedin" and (expiry := _linkedin_expiry()):
                extra = f", token_expires_in={expiry[1]}d"
                if expiry[1] <= _EXPIRY_WARN_DAYS:
                    extra += " (WARNING: expiring soon)"
            typer.echo(
                f"{plat}: last_toot_id={data.get('last_toot_id')}, "
                f"status={data.get('last_status')}, "
                f"pending={pending}, "
                f"last_error={data.get('last_error')}{extra}"
            )
        if errors := data.get("recent_errors"):
            typer.echo(f"  Recent failures ({len(errors)}):")
            for e in errors[-10:]:
                ts = e.get("timestamp", "")[:16]
                tid = e.get("toot_id", "?")
                err = (e.get("error") or "?")[:120]
                typer.echo(f"    [{ts}] toot {tid}: {err}")


@app.command()
def retry(
    config: Path = typer.Option(Path("config.toml"), "--config", help="Path to config.toml"),
    platform: str = typer.Option(..., "--platform", help="Platform to retry: bluesky or linkedin"),
    toot_id: int = typer.Option(..., "--toot-id", help="Toot ID to retry"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Simulate posting without making API calls"),
    verbose: bool = typer.Option(False, "--verbose", help="Enable DEBUG logging"),
    quiet: bool = typer.Option(False, "--quiet", help="Suppress INFO logging"),
) -> None:
    """Retry posting a specific toot to a single platform."""
    if platform not in {"bluesky", "linkedin"}:
        typer.echo(f"Invalid platform '{platform}'. Choose from: bluesky, linkedin", err=True)
        raise typer.Exit(code=2)

    with _locked_command(
        config, verbose, quiet, dry_run, "Another instance is already running. Retry after current run completes.",
    ) as (cfg, state_mgr, _):
        # Validate config before any API calls
        if platform not in cfg.platforms:
            typer.echo(f"Platform '{platform}' not configured.", err=True)
            raise typer.Exit(code=1)
        plat_cfg = cfg.platforms[platform]

        _, alert = _alerting(cfg, state_mgr, dry_run)
        mastodon = _build_mastodon_client(cfg, alert)
        collector = MastodonCollector(mastodon)
        pipeline = EnrichmentPipeline(config=cfg.enrichment, cache=state_mgr)

        # Fetch the specific toot directly (bypasses timeline pagination)
        raw_toot = mastodon.status(toot_id)
        post = collector.toot_to_unified_post(raw_toot)
        post = pipeline.enrich(post)
        result = _dispatch_with_retry(platform, post, plat_cfg, dry_run, cfg=cfg, state_mgr=state_mgr)

        _record_outcome(state_mgr, cfg, platform, post, result, dry_run)

        if result.status == PostStatus.POSTED:
            logger.info(f"[{platform}] Retried {post.source_id}: {result.post_url}")
            typer.echo(f"OK: {result.post_url}")
        else:
            logger.error(f"[{platform}] Retry failed {post.source_id}: {result.error}")
            typer.echo(f"FAILED: {result.error}", err=True)
            raise typer.Exit(code=1)


@app.command(name="config")
def config_cmd(
    config: Path = typer.Option(Path("config.toml"), "--config", help="Path to config.toml"),
    action: str = typer.Argument("validate", help="Action: validate"),
) -> None:
    """Config management subcommands (currently: validate)."""
    if action != "validate":
        typer.echo(f"Unknown action '{action}'. Available: validate", err=True)
        raise typer.Exit(code=2)

    cfg = _require_config(config)
    _print_masked_config(cfg.model_dump())


_SENSITIVE_FIELDS = frozenset({
    "credentials_file", "access_token", "password", "smtp_password",
    "secret", "api_key",
})


def _print_masked_config(data: Any, indent: int = 0) -> None:
    prefix = "  " * indent
    if isinstance(data, dict):
        for key, value in data.items():
            if key in _SENSITIVE_FIELDS:
                typer.echo(f"{prefix}{key}: [REDACTED]")
            elif isinstance(value, (dict, list)):
                typer.echo(f"{prefix}{key}:")
                _print_masked_config(value, indent + 1)
            else:
                typer.echo(f"{prefix}{key}: {value}")
    elif isinstance(data, list):
        for item in data:
            if isinstance(item, dict):
                # First key of a dict-in-list gets the "- " bullet; remaining keys align
                for i, (key, value) in enumerate(item.items()):
                    bullet = "- " if i == 0 else "  "
                    if key in _SENSITIVE_FIELDS:
                        typer.echo(f"{prefix}{bullet}{key}: [REDACTED]")
                    elif isinstance(value, (dict, list)):
                        typer.echo(f"{prefix}{bullet}{key}:")
                        _print_masked_config(value, indent + 1)
                    else:
                        typer.echo(f"{prefix}{bullet}{key}: {value}")
            else:
                typer.echo(f"{prefix}- {item}")


# ---------------------------------------------------------------------------
# config-update helpers (US-017)
# ---------------------------------------------------------------------------

def _load_example_config() -> tuple[str, dict]:
    """Load shipped config.example.toml. Returns (raw_text, parsed_dict)."""
    resource = importlib.resources.files("scholarposter.data").joinpath("config.example.toml")
    raw = resource.read_bytes().decode("utf-8")
    return raw, tomllib.loads(raw)


def _collect_missing_keys(
    user: dict, example: dict, prefix: str = ""
) -> list[tuple[str, str, Any]]:
    """Return [(section_path, key, value)] for all leaf keys in example absent from user."""
    missing: list[tuple[str, str, Any]] = []
    for k, v in example.items():
        new_prefix = k if not prefix else f"{prefix}.{k}"
        if isinstance(v, dict):
            user_sub = user.get(k, {}) if isinstance(user, dict) else {}
            missing.extend(_collect_missing_keys(user_sub, v, new_prefix))
        else:
            if not isinstance(user, dict) or k not in user:
                missing.append((prefix, k, v))
    return missing


def _is_key_commented(raw: str, section: str, key: str) -> bool:
    """Return True if '# key =' appears within one of this section's config-update blocks.

    A block runs from its sentinel line to the next sentinel line. Blocks of other sections are
    skipped (no cross-section matches); every block of this section counts, wherever it sits
    (cross-version appends interleave with other sections' blocks).
    """
    sentinel = f"# --- config-update: {section} ---"
    in_block = False
    for line in raw.splitlines():
        stripped = line.strip()
        if stripped.startswith("# --- config-update:"):
            in_block = stripped == sentinel
        elif in_block and (stripped.startswith(f"# {key} =") or stripped.startswith(f"# {key}=")):
            return True
    return False


def _get_config_update_version() -> str:
    try:
        return importlib.metadata.version("scholarposter")
    except importlib.metadata.PackageNotFoundError:
        return "dev"


def _format_toml_value(v: Any) -> str:
    """Return a TOML-valid string representation of v (no quoting of non-strings)."""
    if isinstance(v, bool):
        return "true" if v else "false"
    elif isinstance(v, (int, float)):
        return str(v)
    elif isinstance(v, str):
        escaped = v.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    elif isinstance(v, list):
        items = ", ".join(_format_toml_value(item) for item in v)
        return f"[{items}]"
    else:
        escaped = str(v).replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'


def _redact_toml_value(key: str, formatted_value: str) -> str:
    """Replace sensitive field values with '<redacted>' (TOML-quoted)."""
    if key in _SENSITIVE_FIELDS:
        return '"<redacted>"'
    return formatted_value


def _section_absent(user_parsed: dict, section_path: str) -> bool:
    """Return True if the section path is not present in user_parsed."""
    parts = section_path.split(".")
    d: Any = user_parsed
    for part in parts:
        if not isinstance(d, dict) or part not in d:
            return True
        d = d[part]
    return False


def _build_append_block(
    missing: list[tuple[str, str, Any]],
    user_raw: str,
    user_parsed: dict,
    version: str,
) -> str:
    """Build the text block to append to config.toml for all missing keys."""
    if not missing:
        return ""

    # Group by section_path, preserving order
    sections: dict[str, list[tuple[str, Any]]] = {}
    for section_path, key, value in missing:
        if section_path not in sections:
            sections[section_path] = []
        sections[section_path].append((key, value))

    lines: list[str] = [""]  # leading blank line separator

    for section_path, keys in sections.items():
        remaining = [
            (k, v) for k, v in keys
            if not _is_key_commented(user_raw, section_path, k)
        ]
        if not remaining:
            continue

        absent = _section_absent(user_parsed, section_path)
        lines.append(f"# --- config-update: {section_path} ---")
        lines.append(f"# Added by scholarposter config-update {version} — {section_path}")
        if absent:
            lines.append(f"# [{section_path}]")
        for k, v in remaining:
            lines.append(f"# {k} = {_redact_toml_value(k, _format_toml_value(v))}")
        lines.append("")

    if len(lines) <= 1:
        return ""
    return "\n".join(lines)


@app.command(name="config-update")
def config_update_cmd(
    config: Path = typer.Option(Path("config.toml"), "--config"),
    dry_run: bool = typer.Option(False, "--dry-run"),
    diff: bool = typer.Option(False, "--diff"),
) -> None:
    """Append missing config keys (commented out) from config.example.toml."""
    try:
        _, example_parsed = _load_example_config()
    except FileNotFoundError:
        typer.echo("Shipped example config not found — reinstall the package", err=True)
        raise typer.Exit(code=1)

    if config.exists():
        raw_bytes = config.read_bytes()
        user_raw = raw_bytes.decode("utf-8")
        user_parsed: dict = tomllib.loads(user_raw)
    else:
        user_parsed = {}
        user_raw = ""

    version = _get_config_update_version()
    missing = _collect_missing_keys(user_parsed, example_parsed)
    block = _build_append_block(missing, user_raw, user_parsed, version)

    if not block:
        typer.echo(f"{config} is up to date")
        return

    new_content = user_raw + block

    if diff or dry_run:
        if diff:
            old_lines = user_raw.splitlines(keepends=True)
            new_lines = new_content.splitlines(keepends=True)
            for line in difflib.unified_diff(
                old_lines, new_lines,
                fromfile="config.toml", tofile="config.toml (updated)",
                lineterm="",
            ):
                typer.echo(line)
        else:
            typer.echo(block)
        return

    atomic_write(config, new_content.encode("utf-8"))
    key_count = sum(
        1 for line in block.splitlines()
        if line.startswith("# ") and " = " in line
    )
    typer.echo(f"Appended {key_count} missing key(s) to {config}")


@app.command()
def bibliography(
    output_format: str = typer.Option("bibtex", "--format", help="bibtex, json, or markdown"),
    output: Optional[Path] = typer.Option(None, "--output", "-o", help="Output file"),
    config: Path = typer.Option(Path("config.toml"), "--config"),
) -> None:
    """Export bibliography of shared papers."""
    state_mgr, _ = _load_config_and_state(config)
    raw = _load_bibliography_or_exit(state_mgr)
    if not raw:
        typer.echo("No bibliography entries yet.")
        return

    entries: list[BibliographyEntry] = []
    for d in raw:
        try:
            entries.append(BibliographyEntry.model_validate(d))
        except Exception as e:
            logger.warning(f"Skipping malformed bibliography entry: {e}")
    if not entries:
        typer.echo("No valid bibliography entries found.")
        return

    if output_format == "bibtex":
        from scholarposter.bibliography import to_bibtex
        text = to_bibtex(entries)
    elif output_format == "markdown":
        from scholarposter.bibliography import to_markdown
        text = to_markdown(entries)
    elif output_format == "json":
        import json as json_mod
        text = json_mod.dumps([e.model_dump(mode="json") for e in entries], indent=2, default=str)
    else:
        typer.echo(f"Unknown format: {output_format}", err=True)
        raise typer.Exit(code=2)

    if output:
        output.write_text(text)
        typer.echo(f"Written to {output}")
    else:
        typer.echo(text)


@app.command()
def enrich(
    url: str = typer.Argument(help="URL to enrich"),
    config: Path = typer.Option(Path("config.toml"), "--config"),
    summarize: bool = typer.Option(True, help="Include summary"),
    json_output: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """Enrich a URL: resolve, extract metadata, look up DOI, summarize."""
    state_mgr, cfg = _load_config_and_state(config)
    enrichment_cfg = cfg.enrichment if cfg else EnrichmentConfig()

    if not summarize:
        enrichment_cfg = enrichment_cfg.model_copy(
            update={"summarization": enrichment_cfg.summarization.model_copy(
                update={"enabled": False}
            )}
        )

    pipeline = EnrichmentPipeline(config=enrichment_cfg, cache=state_mgr)

    dummy_post = UnifiedPost(
        source_id="enrich-cli",
        text="",
        source_url="",
        created_at=datetime.now(timezone.utc),
        urls=[url],
    )
    enriched = pipeline.enrich(dummy_post)

    link = enriched.links[0] if enriched.links else None
    if link is None:
        typer.echo("No enrichment data found.", err=True)
        raise typer.Exit(code=1)

    has_metadata = any([link.title, link.doi, link.description, link.summary])

    if json_output:
        import json as json_mod
        typer.echo(json_mod.dumps(
            link.model_dump(mode="json", exclude={"body_text", "thumbnail_bytes"}),
            indent=2, default=str,
        ))
    else:
        if link.title:
            typer.echo(f"Title:    {link.title}")
        if link.doi:
            typer.echo(f"DOI:      {link.doi}")
        if link.description:
            desc = link.description[:200] + ("…" if len(link.description) > 200 else "")
            typer.echo(f"Abstract: {desc}")
        if link.resolved_url and link.resolved_url != link.original_url:
            typer.echo(f"Resolved: {link.resolved_url}")
        if link.summary:
            typer.echo(f"\nSummary:\n{link.summary}")
        if not has_metadata:
            typer.echo("No structured metadata found.")


_DISCOVER_MODES = {"cited-by", "cites", "co-cited", "all"}
_TITLE_WIDTH = 40  # truncate at 40 chars for 120-col table


@app.command()
def discover(
    config: Path = typer.Option(Path("config.toml"), "--config"),
    mode: Optional[str] = typer.Option(None, "--mode",
        help="Discovery mode: cited-by | cites | co-cited | all (default: config modes)"),
    since: Optional[str] = typer.Option(None, "--since",
        help="Only show papers from YYYY-MM-DD onwards"),
    days: Optional[int] = typer.Option(None, "--days",
        help="[Deprecated] Look back N days — use --since instead"),
    limit: int = typer.Option(10, "--limit", min=1, max=100, help="Max suggestions"),
    json_output: bool = typer.Option(False, "--json", help="Output as JSON"),
    wide: bool = typer.Option(False, "--wide", help="Don't truncate titles"),
    email_digest: bool = typer.Option(False, "--email-digest",
        help="Send digest email to discovery.digest_email"),
) -> None:
    """Discover related papers via OpenAlex citation graph (US-014)."""
    import json as json_mod

    from scholarposter.discovery.graph import cited_by as _cited_by, cites as _cites, co_cited as _co_cited
    from scholarposter.doi_norm import normalize_doi

    state_mgr, cfg = _load_config_and_state(config)
    email = cfg.enrichment.crossref.etiquette_email if cfg else ""
    disc_cfg = cfg.discovery if cfg else None

    # --days deprecation
    if days is not None:
        typer.echo("Warning: --days is deprecated. Use --since.", err=True)
        if since is None:
            from datetime import timedelta
            since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")

    # Resolve modes
    resolved_modes: list[str]
    if mode is None:
        resolved_modes = (disc_cfg.modes if disc_cfg else ["cited-by", "cites"])
    elif mode not in _DISCOVER_MODES:
        typer.echo(f"Unknown --mode '{mode}'. Choose from: {', '.join(sorted(_DISCOVER_MODES))}",
                   err=True)
        raise typer.Exit(code=1)
    elif mode == "all":
        resolved_modes = ["cited-by", "cites", "co-cited"]
    else:
        resolved_modes = [mode]

    bib = _load_bibliography_or_exit(state_mgr)
    if not bib:
        typer.echo("No bibliography found. Share papers first with `scholarposter run`.",
                   err=True)
        raise typer.Exit(code=1)

    seed_dois = list(dict.fromkeys(normalize_doi(e["doi"]) for e in bib if e.get("doi")))
    bib_doi_set = set(seed_dois)

    # Parse since year for filtering
    since_year: Optional[int] = None
    if since:
        try:
            since_year = int(since[:4])
        except (ValueError, IndexError):
            typer.echo(f"Invalid --since date: {since}", err=True)
            raise typer.Exit(code=2)

    import httpx as _httpx
    from scholarposter.config import DiscoveryConfig as _DiscoveryConfig
    from scholarposter.discovery.cache import DiscoveryCache as _DiscoveryCache
    effective_cfg = disc_cfg if disc_cfg is not None else _DiscoveryConfig(limit=limit)
    client = _httpx.Client(timeout=10.0)

    # Wire cache — resolved relative to the config file's parent directory
    disc_cache: Optional[_DiscoveryCache] = None
    if effective_cfg.cache_ttl_hours > 0:
        cache_path = config.parent.resolve() / "discovery_cache.json"
        disc_cache = _DiscoveryCache(cache_path)

    results = []
    try:
        for m in resolved_modes:
            if m == "cited-by":
                results.extend(_cited_by(seed_dois, effective_cfg, email, client,
                                         bibliography_dois=bib_doi_set,
                                         cache=disc_cache))
            elif m == "cites":
                results.extend(_cites(seed_dois, effective_cfg, email, client,
                                      bibliography_dois=bib_doi_set,
                                      cache=disc_cache))
            elif m == "co-cited":
                results.extend(_co_cited(seed_dois, effective_cfg, email, client,
                                         bibliography_dois=bib_doi_set,
                                         cache=disc_cache))
    finally:
        client.close()

    # Filter by since_year
    if since_year:
        results = [p for p in results if p.year is None or p.year >= since_year]

    # Rank: deduplicate by DOI (highest score wins), sort descending, top N
    unique = rank(results, effective_cfg.ranking, limit)

    if not unique:
        typer.echo("No new papers found matching your interests.")
        return

    if json_output:
        import dataclasses
        typer.echo(json_mod.dumps([dataclasses.asdict(p) for p in unique], indent=2))
        return

    # Tabular output (120-col, 40-char title truncation unless --wide)
    typer.echo(f"Paper Discovery — {len(unique)} suggestions\n")
    typer.echo(format_table(unique, wide=wide))
    typer.echo()

    # Same backend rule as the notifier build; the localhost defaults apply only when no backend is usable.
    smtp_host, smtp_port, from_addr = "localhost", 25, "scholarposter@localhost"
    backend = next(_email_backends(cfg.notifications.backends), None) if cfg else None
    if backend:
        smtp_host, smtp_port, from_addr = backend.smtp_host, backend.smtp_port, backend.from_addr

    # --email-digest
    if email_digest:
        disc_email = effective_cfg.digest_email
        if not disc_email:
            typer.echo(
                "Error: --email-digest requires discovery.digest_email to be set in config.toml",
                err=True,
            )
            raise typer.Exit(code=1)
        try:
            send_digest(
                unique, effective_cfg, date.today(),
                smtp_host=smtp_host, smtp_port=smtp_port, from_addr=from_addr,
            )
            typer.echo(f"Digest sent to {disc_email}.")
        except Exception as e:
            typer.echo(f"Error sending digest: {e}", err=True)
            raise typer.Exit(code=1)

    if effective_cfg.digest_auto and not email_digest:
        disc_email = effective_cfg.digest_email
        if disc_email:
            try:
                send_digest(
                    unique, effective_cfg, date.today(),
                    smtp_host=smtp_host, smtp_port=smtp_port, from_addr=from_addr,
                )
                logger.info("Auto-digest sent to {}.", disc_email)
            except Exception as e:
                logger.warning("Auto-digest failed: {}", e)
        else:
            logger.warning(
                "digest_auto is true but discovery.digest_email is not set; skipping digest."
            )


@app.command(name="audit")
def audit_cmd(
    config: Path = typer.Option(Path("config.toml"), "--config", help="Path to config.toml"),
    platform: Optional[str] = typer.Option(None, "--platform", help="Filter by platform"),
    since: Optional[str] = typer.Option(None, "--since", help="Filter from date (YYYY-MM-DD)"),
    until: Optional[str] = typer.Option(None, "--until", help="Filter until date (YYYY-MM-DD, inclusive)"),
    status_filter: Optional[str] = typer.Option(None, "--status", help="Filter by status: posted|failed|dry_run"),
    limit: Optional[int] = typer.Option(None, "--limit", help="Max records to show"),
    json_output: bool = typer.Option(False, "--json", help="Emit raw JSON-lines"),
    csv_output: bool = typer.Option(False, "--csv", help="Emit CSV"),
) -> None:
    """Query the audit log (FR-92)."""
    import csv
    import io
    import json as json_mod

    cfg = _require_config(config)

    if not cfg.audit.enabled or cfg.audit.resolved_file is None:
        typer.echo("Audit logging is disabled. Set [audit] enabled = true in config.toml.", err=True)
        raise typer.Exit(code=1)

    audit_path = cfg.audit.resolved_file
    if not audit_path.exists():
        typer.echo("No audit records matching filter.")
        return

    # Parse since/until date boundaries
    since_dt: Optional[datetime] = None
    until_dt: Optional[datetime] = None
    if since:
        try:
            since_dt = datetime.fromisoformat(since).replace(tzinfo=timezone.utc)
        except ValueError:
            typer.echo(f"Invalid --since date: {since}", err=True)
            raise typer.Exit(code=2)
    if until:
        try:
            until_dt = datetime.fromisoformat(until).replace(
                hour=23, minute=59, second=59, tzinfo=timezone.utc
            )
        except ValueError:
            typer.echo(f"Invalid --until date: {until}", err=True)
            raise typer.Exit(code=2)

    # Read and filter records
    records: list[dict] = []
    for rec in read_records(audit_path):
        if isinstance(rec, str):  # a corrupt line: not a record
            continue
        if platform and rec.get("platform") != platform:
            continue
        if status_filter and rec.get("status") != status_filter:
            continue
        ts = parse_utc(rec.get("timestamp"))
        if ts is not None:  # an undatable record stays
            if since_dt and ts < since_dt:
                continue
            if until_dt and ts > until_dt:
                continue
        records.append(rec)

    if limit is not None:
        records = records[:limit]

    if not records:
        typer.echo("No audit records matching filter.")
        return

    if json_output:
        for rec in records:
            typer.echo(json_mod.dumps(rec))
        return

    if csv_output:
        columns = [
            "timestamp", "toot_id", "platform", "status", "doi",
            "llm_backend_used", "llm_tokens", "llm_cost_usd", "llm_cost_currency", "llm_usage_is_estimated", "llm_cost_is_estimated", "summary_chars", "bluesky_likes",
            "bluesky_reposts", "engagement_synced_at",
        ]
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for rec in records:
            writer.writerow(rec)
        typer.echo(buf.getvalue().rstrip())
        return

    # Default: tabular output
    # Columns: timestamp | toot_id | platform | status | doi | llm_backend | summary_chars | engagement
    header = f"{'timestamp':<22} {'toot_id':<20} {'platform':<10} {'status':<8} {'doi':<20} {'backend':<12} {'sc':<4} {'tok':<6} {'cost':<8} engagement"
    typer.echo(header)
    typer.echo("-" * len(header))
    for rec in records:
        ts = rec.get("timestamp", "")[:19]
        toot_id = str(rec.get("toot_id", ""))[:20]
        plat = str(rec.get("platform", ""))[:10]
        st = str(rec.get("status", ""))[:8]
        doi = str(rec.get("doi") or "")[:20]
        backend = str(rec.get("llm_backend_used") or "")[:12]
        sc = str(rec.get("summary_chars") or "")[:4]
        tok = str(rec.get("llm_tokens") or "")[:6]
        cost_val = rec.get("llm_cost_usd")
        cost = f"{cost_val:.4f}" if cost_val is not None else ""
        
        likes = rec.get("bluesky_likes")
        reposts = rec.get("bluesky_reposts")
        if likes is None and reposts is None:
            engagement = "unsynced"
        else:
            engagement = f"likes={likes} reposts={reposts}"
        typer.echo(
            f"{ts:<22} {toot_id:<20} {plat:<10} {st:<8} {doi:<20} {backend:<12} {sc:<4} {tok:<6} {cost:<8} {engagement}"
        )


@app.command(name="sync-engagement")
def sync_engagement_cmd(
    config: Path = typer.Option(Path("config.toml"), "--config", help="Path to config.toml"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print planned updates without writing"),
    force: bool = typer.Option(False, "--force", help="Also re-sync posts older than 7 days that are already synced"),
) -> None:
    """Sync Bluesky likes/reposts into audit.jsonl (FR-93)."""
    from scholarposter.audit.engagement import sync_engagement

    cfg = _require_config(config)

    env_path = Path(config).parent.resolve() / ".env"
    load_dotenv(dotenv_path=env_path)

    if not cfg.audit.enabled or cfg.audit.resolved_file is None:
        typer.echo("Audit logging is disabled. Set [audit] enabled = true in config.toml.", err=True)
        raise typer.Exit(code=1)

    audit_path = cfg.audit.resolved_file

    # The run lock also guards audit.jsonl: both commands rewrite it. Exit nonzero on contention.
    state_mgr = StateManager.from_config(cfg, config.parent.resolve())
    if not state_mgr.acquire_lock():
        typer.echo(
            "Could not acquire lock — another process is running. "
            "Try again shortly.",
            err=True,
        )
        raise typer.Exit(code=1)

    try:
        email = os.environ.get("BLUESKY_EMAIL")
        password = os.environ.get("BLUESKY_PASSWORD")
        if not email or not password:
            typer.echo("Missing BLUESKY_EMAIL or BLUESKY_PASSWORD env vars.", err=True)
            raise typer.Exit(code=1)

        from atproto import Client
        client = Client()
        try:
            client.login(email, password)
        except Exception as e:
            typer.echo(f"Bluesky login failed: {_redact(str(e))}", err=True)
            raise typer.Exit(code=1)

        synced, skipped, errors = sync_engagement(
            audit_path=audit_path,
            client=client,
            dry_run=dry_run,
            force=force,
        )
    finally:
        state_mgr.release_lock()

    prefix = "[dry-run] " if dry_run else ""
    typer.echo(
        f"{prefix}Synced engagement for {synced} posts "
        f"({skipped} skipped, {errors} errors)."
    )
    if errors:
        raise typer.Exit(code=1)


# ---------------------------------------------------------------------------
# US-016: set-watermark — helper and command
# ---------------------------------------------------------------------------

def _find_watermark_for_date(
    mastodon: Mastodon,
    account_id: int,
    target_date: date,
) -> Optional[int]:
    """Page newest-first through account_statuses to find the last toot before midnight UTC.

    Returns the toot ID (int) of the most recent toot created strictly before
    midnight UTC on target_date, or None if no such toot exists within 500 pages.

    Two distinct None paths:
    - Empty page: account has no toots before the cutoff (or account is empty).
    - 500-page cap: 20,000+ toots exist but none before the cutoff date.
    Both cause the caller to delete last_toot_id from state.
    """
    cutoff = datetime(
        target_date.year, target_date.month, target_date.day, tzinfo=timezone.utc
    )
    max_id: Optional[int] = None
    for _ in range(500):  # hard cap: 500 pages × 40 toots = 20,000 toots
        try:
            kwargs: dict[str, Any] = {"limit": 40}
            if max_id is not None:
                kwargs["max_id"] = max_id
            toots = mastodon.account_statuses(account_id, **kwargs)
        except Exception as e:
            logger.warning(f"set-watermark: API error during date lookup: {e}")
            raise  # caller handles exit-1
        if not toots:
            return None  # empty page → no toot before cutoff
        for toot in toots:
            if toot["created_at"] < cutoff:
                return int(toot["id"])
        max_id = int(toots[-1]["id"])
    return None  # 500-page cap reached without finding a toot before cutoff


@app.command(name="set-watermark")
def set_watermark_cmd(
    config: Path = typer.Option(Path("config.toml"), "--config",
        help="Path to config file."),
    platform: str = typer.Option("all", "--platform",
        help="Platform to update: bluesky, linkedin, or all."),
    toot_id: Optional[int] = typer.Option(None, "--toot-id",
        help="Toot ID to use as watermark (last-processed toot)."),
    toot_url: Optional[str] = typer.Option(None, "--toot-url",
        help="Toot URL; the numeric ID is extracted automatically."),
    date_str: Optional[str] = typer.Option(None, "--date",
        help="YYYY-MM-DD. Requires Mastodon credentials configured in config.toml."),
    dry_run: bool = typer.Option(False, "--dry-run",
        help="Print what would happen without writing state."),
    yes: bool = typer.Option(False, "--yes", "-y",
        help="Skip confirmation prompt."),
    verbose: bool = typer.Option(False, "--verbose"),
    quiet: bool = typer.Option(False, "--quiet"),
) -> None:
    """Set the last_toot_id watermark in state.json.

    The next 'run' will process toots strictly after the watermark.
    Exactly one of --toot-id, --toot-url, or --date is required.
    """
    setup_logging(level="DEBUG" if verbose else ("WARNING" if quiet else "INFO"))

    # Validate: exactly one anchor flag required
    anchor_count = sum(x is not None for x in [toot_id, toot_url, date_str])
    if anchor_count != 1:
        typer.echo(
            f"Error: exactly one of --toot-id, --toot-url, or --date is required\n\n"
            f"{_SET_WATERMARK_USAGE}",
            err=True,
        )
        raise typer.Exit(code=2)

    # Validate platform
    if platform not in VALID_PLATFORMS:
        typer.echo("Error: --platform must be bluesky, linkedin, or all", err=True)
        raise typer.Exit(code=2)

    platforms_to_write = ["bluesky", "linkedin"] if platform == "all" else [platform]

    # --- Load config once (needed for StateManager in all modes; mastodon in --date mode) ---
    cfg = _require_config(config)

    state_mgr = StateManager.from_config(cfg, config.parent.resolve())

    # --- Resolve the watermark ID ---
    resolved_id: Optional[int]

    if toot_id is not None:
        resolved_id = toot_id

    elif toot_url is not None:
        m = _TOOT_URL_RE.match(toot_url)
        if not m:
            typer.echo(f"Cannot parse toot ID from URL: {toot_url}", err=True)
            raise typer.Exit(code=2)
        resolved_id = int(m.group(1))

    else:  # date_str
        try:
            target = datetime.strptime(date_str, "%Y-%m-%d").date()  # type: ignore[arg-type]
        except ValueError:
            typer.echo(
                f"Invalid date format: {date_str!r}. Expected YYYY-MM-DD", err=True
            )
            raise typer.Exit(code=2)

        mastodon_client = _build_mastodon_client(cfg)
        account_id = mastodon_client.me()["id"]
        try:
            resolved_id = _find_watermark_for_date(mastodon_client, account_id, target)
        except Exception as e:
            typer.echo(f"Error fetching timeline: {e}", err=True)
            raise typer.Exit(code=1)

    # --- Dry-run: print and return without touching state or lock ---
    if dry_run:
        for plat in platforms_to_write:
            typer.echo(f"[dry-run] Would set {plat} last_toot_id = {resolved_id}")
        return

    # --- Confirmation prompt ---
    if not yes:
        for plat in platforms_to_write:
            confirmed = typer.confirm(
                f"Set watermark for {plat}: last_toot_id = {resolved_id}\n"
                f"The next 'run' will process toots after this. Continue?"
            )
            if not confirmed:
                return

    # --- Acquire lock ---
    if not state_mgr.acquire_lock():
        typer.echo("Another scholarposter process is running", err=True)
        raise typer.Exit(code=1)

    try:
        for plat in platforms_to_write:
            state_mgr.update_platform_state(plat, PlatformState(last_toot_id=resolved_id))
            typer.echo(f"Set {plat} last_toot_id = {resolved_id}")
    finally:
        state_mgr.release_lock()
