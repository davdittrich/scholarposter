"""Content filtering and text transformation for scholarposter."""
from __future__ import annotations

from dataclasses import dataclass

from loguru import logger

from scholarposter.config import FilterConfig, HashtagRule
from scholarposter.models import UnifiedPost


@dataclass
class FilterResult:
    passed: bool
    reason: str = ""


def _tag_set(tags: list[str]) -> set[str]:
    """Hashtags compared without a leading '#' and without case."""
    return {t.lstrip("#").lower() for t in tags}


def evaluate_filters(post: UnifiedPost, cfg: FilterConfig) -> FilterResult:
    """Evaluate filter rules against a post. Returns FilterResult."""
    post_tags_lower = _tag_set(post.hashtags)

    # skip_hashtags check (case-insensitive)
    if cfg.skip_hashtags:
        skip_lower = _tag_set(cfg.skip_hashtags)
        logger.debug(f"Evaluating skip_hashtags: post_tags={post_tags_lower} vs skip={skip_lower}")
        matched = post_tags_lower & skip_lower
        if matched:
            tag = next(iter(matched))
            return FilterResult(passed=False, reason=f"skip_hashtag: {tag}")

    # skip_content_types check
    if cfg.skip_content_types:
        logger.debug(f"Evaluating skip_content_types: {cfg.skip_content_types}")
        if "sensitive" in cfg.skip_content_types and post.is_sensitive:
            return FilterResult(passed=False, reason="skip_content_type: sensitive")
        if "poll" in cfg.skip_content_types and post.has_poll:
            return FilterResult(passed=False, reason="skip_content_type: poll")
        if "media_only" in cfg.skip_content_types and post.is_media_only:
            return FilterResult(passed=False, reason="skip_content_type: media_only")
        if "reblog" in cfg.skip_content_types and post.is_reblog:
            return FilterResult(passed=False, reason="skip_content_type: reblog")
        if "reply" in cfg.skip_content_types and post.is_reply:
            return FilterResult(passed=False, reason="skip_content_type: reply")
        if "self_thread_reply" in cfg.skip_content_types and post.is_self_thread_reply:
            return FilterResult(passed=False, reason="skip_content_type: self_thread_reply")
        if "direct" in cfg.skip_content_types and post.visibility == "direct":
            return FilterResult(passed=False, reason="skip_content_type: direct")
        if "private" in cfg.skip_content_types and post.visibility == "private":
            return FilterResult(passed=False, reason="skip_content_type: private")
        if "unlisted" in cfg.skip_content_types and post.visibility == "unlisted":
            return FilterResult(passed=False, reason="skip_content_type: unlisted")
        if "content_warning" in cfg.skip_content_types and post.has_content_warning:
            return FilterResult(passed=False, reason="skip_content_type: content_warning")
        if "mention" in cfg.skip_content_types and post.has_mention:
            return FilterResult(passed=False, reason="skip_content_type: mention")

    # require_hashtags check (at least one must match; empty = post all)
    if cfg.require_hashtags:
        required_lower = _tag_set(cfg.require_hashtags)
        logger.debug(f"Evaluating require_hashtags: post_tags={post_tags_lower} vs required={required_lower}")
        if not (post_tags_lower & required_lower):
            return FilterResult(
                passed=False,
                reason=f"require_hashtags: none of {cfg.require_hashtags} found",
            )

    logger.debug(f"Toot {post.source_id} passed all filters")
    return FilterResult(passed=True, reason="")


def apply_hashtag_rules(text: str, hashtags: list[str], rules: list[HashtagRule]) -> str:
    """Prepend hashtags to text based on trigger rules.

    For each rule, if any of its if_any_hashtag values match a hashtag in the
    post (case-insensitive), prepend #add_hashtag to the post text.
    Multiple matching rules each contribute their hashtag, space-separated on
    a single prefix line.
    """
    if not rules:
        return text
    post_tags_lower = _tag_set(hashtags)
    to_prepend: list[str] = []
    for rule in rules:
        if post_tags_lower & _tag_set(rule.if_any_hashtag):
            to_prepend.append(f"#{rule.add_hashtag.lstrip('#')}")
    if not to_prepend:
        return text
    return " ".join(to_prepend) + "\n" + text
