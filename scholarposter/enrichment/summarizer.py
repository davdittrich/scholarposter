"""Text summarization backends: Lemonade, Ollama, agy (cloud CLI), and extractive (sumy)."""
from __future__ import annotations

import re
import shutil
import subprocess
import time as _time
from math import sqrt
from typing import Any, Optional

import httpx
from loguru import logger
from sumy.nlp.tokenizers import Tokenizer
from sumy.parsers.plaintext import PlaintextParser
from sumy.summarizers.kl import KLSummarizer
from sumy.summarizers.lsa import LsaSummarizer

from scholarposter.config import SummarizationConfig, SummarizerBackend
from scholarposter.agy_client import AGY_AVAILABLE, AgyUsage, BackendDown, summarize_via_agy

_LANGUAGE = "english"
# Minimum sentence count before extractive summarization is attempted
_MIN_SENTENCES = 3
_MIN_SENTENCE_CHARS = 40  # Minimum chars to include a sentence in summary

_MAX_STDIN_BYTES = 50_000  # 50 KB — safe for LLM context windows
# Worst case for math-heavy or non-English text. English is about 4 bytes per token.
_BYTES_PER_TOKEN = 2


def _head(text: str, max_bytes: int) -> str:
    """Return the first max_bytes UTF-8 bytes of text, cut on a character boundary."""
    data = text.encode("utf-8")
    max_bytes = max(0, max_bytes)  # a negative slice would keep almost all of the text
    return text if len(data) <= max_bytes else data[:max_bytes].decode("utf-8", errors="ignore")


def _cut(text: str, max_chars: int) -> str:
    """Cut text to at most max_chars at a space, ending in an ellipsis. The one owner of the length rule."""
    if max_chars < 1:
        return ""
    if len(text) <= max_chars:
        return text
    i = text.rfind(" ", 0, max_chars)
    if i > 0:
        return text[:i].rstrip() + "\u2026"
    return text[: max_chars - 1] + "\u2026"


def _fail(backend: str, reason: str) -> None:
    """Log why a backend gave no summary. The one owner of the failure message."""
    logger.warning("Summarizer: {} failed: {}", backend, reason)


def _collect_sentences(sentences, min_chars: int = _MIN_SENTENCE_CHARS) -> str:
    """Join sentences exceeding min_chars, stripping parenthesized text."""
    parts = [str(s) for s in sentences if len(str(s)) > min_chars]
    text = " ".join(parts)
    return re.sub(r"\([^()]*\)", "", text)


_cached_lemonade_model: Optional[str] = None


def _get_downloaded_models() -> list[str]:
    """Get list of downloaded model names from lemonade CLI."""
    if not shutil.which("lemonade"):
        return []
    try:
        result = subprocess.run(
            ["lemonade", "list", "--downloaded"],
            capture_output=True, text=True, timeout=10,
        )
        if result.returncode != 0:
            return []
        models = []
        for line in result.stdout.strip().split("\n")[2:]:
            line = line.strip()
            if not line or line.startswith("-"):
                continue
            parts = line.split()
            if len(parts) >= 2 and parts[1] == "Yes":
                models.append(parts[0])
        return models
    except Exception:
        return []


def _load_lemonade_model(model: str, ctx_size: int, host: str,
                         load_timeout: int = 180) -> bool:
    """Load a model via lemonade CLI. Returns True when model is ready."""
    try:
        result = subprocess.run(
            ["lemonade", "load", model, "--ctx-size", str(ctx_size)],
            capture_output=True, text=True, timeout=load_timeout,
        )
    except Exception:
        return False

    if result.returncode != 0:
        logger.warning(f"lemonade load exited with code {result.returncode}")
        return False

    # Readiness poll — verify model is actually serving
    deadline = _time.monotonic() + min(30, load_timeout)
    while _time.monotonic() < deadline:
        try:
            resp = httpx.get(f"{host}/v1/models", timeout=5)
            if resp.json().get("data"):
                return True
        except Exception:
            pass
        _time.sleep(2)
    return False


def _ensure_lemonade_model(
    host: str,
    preferred_models: list[str],
    ctx_size: int,
    load_timeout: int = 180,
) -> str:
    """Ensure a model is loaded on Lemonade. Returns model ID or empty string.

    1. Return cached model if available
    2. Check /v1/models for already-loaded model
    3. Find best downloaded model matching preferred_models
    4. Load it with configured ctx_size
    """
    global _cached_lemonade_model
    if _cached_lemonade_model is not None:
        return _cached_lemonade_model or ""

    # Check if a model is already loaded
    try:
        resp = httpx.get(f"{host}/v1/models", timeout=5)
        models = resp.json().get("data", [])
        if models:
            _cached_lemonade_model = models[0]["id"]
            return _cached_lemonade_model or ""
    except Exception:
        pass

    # No model loaded — find the best downloaded model
    downloaded = _get_downloaded_models()
    if not downloaded:
        logger.debug("No downloaded Lemonade models found")
        return ""

    # Match against preferred list (normalize user. prefix)
    downloaded_normalized = {
        d.removeprefix("user."): d for d in downloaded
    }
    chosen = ""
    for preferred in preferred_models:
        if preferred in downloaded_normalized:
            chosen = downloaded_normalized[preferred]
            break
    if not chosen:
        chosen = downloaded[0]

    logger.info(f"Loading Lemonade model '{chosen}' with ctx_size={ctx_size}")
    if _load_lemonade_model(chosen, ctx_size, host=host, load_timeout=load_timeout):
        # Query /v1/models for the actual model ID (may differ from CLI name)
        try:
            resp = httpx.get(f"{host}/v1/models", timeout=10)
            models = resp.json().get("data", [])
            if models:
                _cached_lemonade_model = models[0]["id"]
                return _cached_lemonade_model or ""
        except Exception:
            pass
        _cached_lemonade_model = chosen
        return chosen
    else:
        logger.warning(f"Failed to load Lemonade model '{chosen}'")
        return ""


def summarize_lemonade(
    text: str,
    model: str,
    host: str,
    prompt: str,
    timeout: int,
    ctx_size: int,
    preferred_models: list[str] | None = None,
    load_timeout: int = 180,
) -> Optional[str]:
    """Summarize text via Lemonade's OpenAI-compatible API.

    POSTs to {host}/v1/chat/completions with system/user messages and ctx_size.
    Auto-loads a model if none is loaded and model is empty.
    Returns the assistant's response text, or None after a WARNING on failure.
    A transport error (connection, timeout) raises BackendDown instead.
    """
    if not model:
        model = _ensure_lemonade_model(
            host, preferred_models or [], ctx_size,
            load_timeout=load_timeout,
        )
        if not model:
            _fail("lemonade", "no model available")
            return None
    try:
        response = httpx.post(
            f"{host}/v1/chat/completions",
            json={
                "model": model,
                "messages": [
                    {"role": "system", "content": prompt},
                    {"role": "user", "content": text},
                ],
                "stream": False,
                "ctx_size": ctx_size,
            },
            timeout=timeout,
        )
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"].strip()
    except httpx.TransportError as exc:
        raise BackendDown(type(exc).__name__, timeout=isinstance(exc, httpx.TimeoutException)) from exc
    except Exception as exc:
        _fail("lemonade", type(exc).__name__)
        return None
    if not content:
        _fail("lemonade", "empty content")
        return None
    return content


def summarize_ollama(
    text: str,
    model: str,
    host: str,
    prompt: str,
    timeout: int,
    num_ctx: int,
    think_off: bool,
) -> Optional[str]:
    """Summarize text via the Ollama REST API.

    POSTs to {host}/api/generate with stream=False, options.num_ctx and, when
    think_off, think=false. A response that still holds "</think>" keeps only
    the text after the last one. Returns None after a WARNING on failure. A
    transport error (connection, timeout) raises BackendDown instead.
    """
    body: dict[str, Any] = {
        "model": model,
        "prompt": f"{prompt}\n\n{text}",
        "stream": False,
        "options": {"num_ctx": num_ctx},
    }
    if think_off:
        body["think"] = False
    try:
        response = httpx.post(f"{host}/api/generate", json=body, timeout=timeout)
        response.raise_for_status()
        content = response.json()["response"]
    except httpx.TransportError as exc:
        raise BackendDown(type(exc).__name__, timeout=isinstance(exc, httpx.TimeoutException)) from exc
    except Exception as exc:
        _fail("ollama", type(exc).__name__)
        return None
    content = content.rsplit("</think>", 1)[-1].strip()
    if not content:
        _fail("ollama", "empty content")
        return None
    return content


def summarize_extractive(
    text: str,
    max_sentences: int = 5,
    max_chars: int = 1000,
) -> str:
    """Extractive summarization using sumy's KL summarizer.

    Ported from m2blusky.py getSummarytext(), with a two-pass reduction for
    very long documents (> 150 sentences) and a minimum sentence threshold.

    Returns empty string for text with fewer than _MIN_SENTENCES sentences.
    """
    try:
        parser = PlaintextParser.from_string(text, Tokenizer(_LANGUAGE))
    except LookupError:  # nltk punkt_tab data missing (install.sh downloads it)
        _fail("extractive", "LookupError: nltk punkt_tab data missing")
        return ""
    sc = len(parser.document.sentences)

    if sc < _MIN_SENTENCES:
        return ""

    kl_summ = KLSummarizer()
    lsa_summ = LsaSummarizer()

    full_text = ""

    # Stage 1: reduce very long documents
    if sc > 150:
        reduced_count = max(150, int(150 + sqrt(sc - 150)))
        full_text = _collect_sentences(kl_summ(parser.document, reduced_count))
        parser = PlaintextParser.from_string(full_text, Tokenizer(_LANGUAGE))
        sc = len(parser.document.sentences)
        full_text = ""

    pc = len(parser.document.paragraphs)
    nos = min(max(3, int(0.01 * sc), int(0.05 * pc)), max_sentences)

    full_text = _collect_sentences(lsa_summ(parser.document, nos))

    # Reduce further if still too long
    while len(full_text) > max_chars:
        nos -= 1
        if nos == 0:
            break
        full_text = _collect_sentences(lsa_summ(parser.document, nos), min_chars=0)

    return _cut(full_text.strip(), max_chars)


def summarize(
    text: str,
    backends: list[SummarizerBackend],
    max_chars: int,
    prompt: str,
    config: SummarizationConfig,
    down: set[str] | None = None,
) -> tuple[Optional[str], Optional[str], Optional[AgyUsage]]:
    """Summarize text with the backends in the given order.

    The first non-empty result wins. An empty list returns (None, None, None).
    Result is truncated to max_chars.
    A backend that raises BackendDown is logged once and added to down; a
    backend already in down is skipped. extractive is never skipped. The caller
    owns the set, so it lasts as long as the caller keeps it.
    Returns (text, backend_name, usage) where text is the summary (or None if all backends fail),
    backend_name is the backend used, and usage is an AgyUsage object (if agy was used).
    """
    # FR-20d: truncate input to safe byte limit
    text = _head(text, _MAX_STDIN_BYTES)
    prompt_bytes = len(prompt.encode("utf-8"))

    result: Optional[str] = None
    used_backend: Optional[str] = None
    usage: Optional[AgyUsage] = None

    down = set() if down is None else down

    for b in backends:
        if b != "extractive" and b in down:
            continue
        try:
            if b == "agy":
                if AGY_AVAILABLE:
                    logger.warning("Summarizer: sending text to cloud backend agy")
                result, usage, reason = summarize_via_agy(
                    text,
                    prompt=prompt,
                    model=config.agy.model,
                    timeout=config.agy.timeout_seconds,
                )
                if not result:
                    _fail("agy", reason)
            elif b == "lemonade":
                result = summarize_lemonade(
                    _head(text, config.lemonade.ctx_size * _BYTES_PER_TOKEN - prompt_bytes),
                    model=config.lemonade.model,
                    host=config.lemonade.host,
                    prompt=prompt,
                    timeout=config.lemonade.timeout_seconds,
                    preferred_models=config.lemonade.preferred_models,
                    ctx_size=config.lemonade.ctx_size,
                    load_timeout=config.lemonade.load_timeout_seconds,
                )
            elif b == "ollama":
                result = summarize_ollama(
                    _head(text, config.ollama.num_ctx * _BYTES_PER_TOKEN - prompt_bytes),
                    model=config.ollama.model,
                    host=config.ollama.host,
                    prompt=prompt,
                    timeout=config.ollama.timeout_seconds,
                    num_ctx=config.ollama.num_ctx,
                    think_off=config.ollama.think_off,
                )
            elif b == "extractive":
                result = summarize_extractive(
                    text,
                    max_sentences=config.extractive.max_sentences,
                    max_chars=max_chars,
                )
        except BackendDown as exc:
            _fail(b, exc.reason)
            down.add(b)
            continue

        if result:
            logger.debug(f"Summarizer: {b} produced {len(result)} chars")
            used_backend = b
            break

    if not result:
        return (None, None, None)

    return (_cut(result, max_chars), used_backend, usage)
