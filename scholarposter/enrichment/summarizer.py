"""Text summarization backends: Lemonade, Ollama, agy (cloud CLI), and extractive (sumy)."""
from __future__ import annotations

import re
import shutil
import subprocess
import time as _time
from math import sqrt
from typing import Any, Callable, Optional, assert_never

import httpx
from loguru import logger
from sumy.nlp.tokenizers import Tokenizer
from sumy.parsers.plaintext import PlaintextParser
from sumy.summarizers.kl import KLSummarizer
from sumy.summarizers.lsa import LsaSummarizer

from scholarposter.config import SummarizationConfig, SummarizerBackend
from scholarposter.agy_client import AGY_AVAILABLE, AgyUsage, BackendDown, _LENGTH_NOTE, summarize_via_agy

_LANGUAGE = "english"
# Minimum sentence count before extractive summarization is attempted
_MIN_SENTENCES = 3
_MIN_SENTENCE_CHARS = 40  # Minimum chars to include a sentence in summary

# One chunk for agy (about 500,000 tokens at the worst case, half of the default model's window)
# and the input cap of the extractive backend.
_MAX_CHUNK_BYTES = 1_000_000
_DETAIL_PROMPT = (
    "Summarize this part of a document in detail. "
    "Keep every claim, number, method and result."
)
# A bound keeps the joined chunk summaries well under the budget: without it they filled it.
_CHUNK_PROMPT = _DETAIL_PROMPT + " Write at most a quarter of the length of the input."
_REDUCE_PROMPT = _DETAIL_PROMPT + " Write at most half the length of the input."
_CHARS_PER_WORD = 12  # a safe 12 characters per word: the last, shortest version then fits max_chars
_THINK = re.compile(r"(?s)<think>.*?</think>")
_LIST_MARK = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+")


def _ladder(max_chars: int) -> str:
    """The suffix of the final prompt.

    A small model cannot count characters (LFM3-1.7B wrote 2-3 times the limit however the limit was worded),
    so it writes five versions of falling length and _pick takes the longest that fits. Without labels:
    LFM3 otherwise opens with a label line and Markdown.
    """
    return (
        " Write 5 different versions, one per line, from the most detailed to the shortest."
        " Each version is shorter than the one before; the last has at most"
        f" {max(1, max_chars // _CHARS_PER_WORD)} words."
        " Reply with the lines only: no numbering, no label, no Markdown."
    )
_SECTION = re.compile(r"(?m)^(?=#{1,6}\s)")
_PARAGRAPH = re.compile(r"\n\s*\n")
_SENTENCE = re.compile(r"(?<=[.!?])\s+|(?<=[。！？])")
_MARKDOWN = (  # table rows, heading markers, bold markers, links to their text
    (re.compile(r"(?m)^[ \t]*\|.*\n?"), ""),
    (re.compile(r"(?m)^[ \t]{0,3}#{1,6}[ \t]+"), ""),
    (re.compile(r"\*\*|__"), ""),
    (re.compile(r"\[([^\]]*)\]\([^)]*\)"), r"\1"),
)
_SEPARATOR = "\n\n"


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
    head = text[: max(text.rfind(" ", 0, max_chars), 0)].rstrip()
    return (head or text[: max_chars - 1]) + "…"


def _strip_think(text: str) -> str:
    """Remove think blocks, and everything before a closing tag with no opening one. The one owner of the rule."""
    return _THINK.sub("", text).rsplit("</think>", 1)[-1].strip()


def _pick(text: str, max_chars: int) -> str:
    """Pick the summary from the lines of a model reply. The one owner of the choice among versions.

    Takes the longest line that fits max_chars, a complete sentence before a fragment. When none fits it
    cuts the shortest line, which loses the least. Think blocks, list marks and length notes are stripped.
    """
    text = _strip_think(text)
    lines = [_LIST_MARK.sub("", _LENGTH_NOTE.sub("", ln.strip())).strip() for ln in text.split("\n")]
    lines = [ln for ln in lines if ln]
    if not lines:
        return ""
    fits = [ln for ln in lines if len(ln) <= max_chars]
    if fits:
        return max(fits, key=lambda ln: (ln.endswith((".", "!", "?")), len(ln)))
    return _cut(min(lines, key=len), max_chars)


def _fail(backend: str, reason: str) -> None:
    """Log why a backend gave no summary. The one owner of the failure message."""
    logger.warning("Summarizer: {} failed: {}", backend, reason)


def _backend_down(exc: httpx.TransportError) -> BackendDown:
    """Map a transport error to BackendDown. The one owner of the reason text and the timeout flag."""
    return BackendDown(type(exc).__name__, timeout=isinstance(exc, httpx.TimeoutException))


def _blen(text: str) -> int:
    """Return the length of text in UTF-8 bytes."""
    return len(text.encode("utf-8"))


def _with_instruction(text: str, prompt: str) -> str:
    """Put the instruction after the text: a small model ignores one that only precedes long input."""
    return f"{text}{_SEPARATOR}{prompt}"


def _fit(piece: str, max_bytes: int, levels: tuple[re.Pattern[str], ...]) -> list[str]:
    """Break piece into parts of at most max_bytes: split at the first level, recurse, else cut by bytes."""
    piece = piece.strip()
    if not piece:
        return []
    if _blen(piece) <= max_bytes:
        return [piece]
    if levels:
        return [a for part in levels[0].split(piece) for a in _fit(part, max_bytes, levels[1:])]
    data = piece.encode("utf-8")  # encode once: the cut is linear in len(data)
    parts, i = [], 0
    while i < len(data):
        j = min(i + max(max_bytes, 0), len(data))
        while i < j < len(data) and data[j] & 0xC0 == 0x80:  # back off to a character start
            j -= 1
        if j == i:  # a character wider than the limit still goes out
            j = i + 1
            while j < len(data) and data[j] & 0xC0 == 0x80:
                j += 1
        parts.append(data[i:j].decode("utf-8"))
        i = j
    return parts


def _split(text: str, max_bytes: int) -> list[str]:
    """Split text into chunks of at most max_bytes UTF-8 bytes, separators included.

    Splits at Markdown headings, then paragraphs, then sentence ends, then by bytes;
    neighbouring pieces merge up to max_bytes. Always terminates.
    """
    chunks: list[str] = []
    cur, size = "", 0
    for atom in _fit(text, max_bytes, (_SECTION, _PARAGRAPH, _SENTENCE)):
        n = _blen(atom)
        if cur and size + len(_SEPARATOR) + n <= max_bytes:
            cur, size = cur + _SEPARATOR + atom, size + len(_SEPARATOR) + n
        else:
            if cur:
                chunks.append(cur)
            cur, size = atom, n
    if cur:
        chunks.append(cur)
    return chunks


def _map(chunks: list[str], call: Callable[[str, str], Optional[str]], prompt: str) -> Optional[str]:
    """Summarize each chunk in order and join the summaries; None if any call returns None or only a think block."""
    parts = []
    for chunk in chunks:
        summary = call(chunk, prompt)
        summary = _strip_think(summary) if summary else None  # the next call must not read the model's thoughts
        if not summary:
            return None
        parts.append(summary)
    return _SEPARATOR.join(parts)


def _summarize_long(
    text: str,
    backend: str,
    call: Callable[[str, str], Optional[str]],
    max_bytes: int,
    prompt: str,
) -> Optional[str]:
    """Summarize text of any length with call(text, prompt), one chunk per call (map-reduce).

    A text that fits max_bytes is one call with prompt. Otherwise each chunk is summarized
    with _CHUNK_PROMPT, the summaries are joined and reduced in rounds until the join fits,
    and one last call with prompt gives the result. Returns None if any call returns None
    or a reduce round does not shrink. BackendDown with timeout=True returns None when the
    text has more than one chunk, after one WARNING for backend through _fail; every other
    BackendDown propagates.
    """
    chunks = _split(text, max_bytes) if _blen(text) > max_bytes else [text]
    if len(chunks) == 1:
        return call(chunks[0], prompt)
    try:
        joined = _map(chunks, call, _CHUNK_PROMPT)
        while joined is not None and _blen(joined) > max_bytes:
            shorter = _map(_split(joined, max_bytes), call, _REDUCE_PROMPT)
            if shorter is not None and _blen(shorter) >= _blen(joined):
                logger.warning("Summarizer: reduce round did not shrink ({} bytes)", _blen(shorter))
                return None
            joined = shorter
        return None if joined is None else call(joined, prompt)
    except BackendDown as exc:
        if exc.timeout:
            _fail(backend, exc.reason)
            return None
        raise


def _sum_usage(usages: list[AgyUsage]) -> Optional[AgyUsage]:
    """One call keeps its usage as is; several add tokens, and the cost is unknown."""
    if len(usages) < 2:
        return usages[0] if usages else None
    return AgyUsage(
        tokens_used=sum(u.tokens_used for u in usages),
        cost_usd=None,
        cost_currency=None,
        is_estimated=any(u.is_estimated for u in usages),
        cost_is_estimated=False,
    )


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
    think_off: bool,
    preferred_models: list[str] | None = None,
    load_timeout: int = 180,
) -> Optional[str]:
    """Summarize text via Lemonade's OpenAI-compatible API.

    POSTs to {host}/v1/chat/completions with system/user messages and ctx_size;
    the prompt is the system message and ends the user message.
    think_off adds enable_thinking:false so a reasoning model returns the summary only.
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
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": _with_instruction(text, prompt)},
        ],
        "stream": False,
        "ctx_size": ctx_size,
    }
    if think_off:
        body["enable_thinking"] = False
    try:
        response = httpx.post(f"{host}/v1/chat/completions", json=body, timeout=timeout)
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"].strip()
    except httpx.TransportError as exc:
        raise _backend_down(exc) from exc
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

    POSTs to {host}/api/generate, the prompt before and after the text, with
    stream=False, options.num_ctx and, when think_off, think=false. A response that still holds "</think>" keeps only
    the text after the last one. Returns None after a WARNING on failure. A
    transport error (connection, timeout) raises BackendDown instead.
    """
    body: dict[str, Any] = {
        "model": model,
        "prompt": f"{prompt}{_SEPARATOR}{_with_instruction(text, prompt)}",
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
        raise _backend_down(exc) from exc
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
    for pattern, repl in _MARKDOWN:
        text = pattern.sub(repl, text)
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
    prompt += _ladder(max_chars)
    # The longest prompt any local call sends takes room out of the context twice: before and after the text.
    prompt_bytes = 2 * max(_blen(prompt), _blen(_REDUCE_PROMPT))

    result: Optional[str] = None
    used_backend: Optional[str] = None
    usage: Optional[AgyUsage] = None

    down = set() if down is None else down

    for b in backends:
        if b != "extractive" and b in down:
            continue
        usages: list[AgyUsage] = []
        usage = None  # only the backend that wins reports usage
        try:
            if b == "extractive":
                result = summarize_extractive(
                    _head(text, _MAX_CHUNK_BYTES),
                    max_sentences=config.extractive.max_sentences,
                    max_chars=max_chars,
                )
            else:
                if b == "agy":
                    max_bytes = _MAX_CHUNK_BYTES

                    def call(t: str, p: str) -> Optional[str]:
                        out, used, reason = summarize_via_agy(
                            t, prompt=p, model=config.agy.model, timeout=config.agy.timeout_seconds,
                        )
                        if used:
                            usages.append(used)
                        if not out:
                            _fail("agy", reason)
                        return out or None

                    if AGY_AVAILABLE:
                        logger.warning("Summarizer: sending text to cloud backend agy")
                elif b == "lemonade":
                    # ctx is in tokens. At the worst case of 2 bytes per token (math-heavy or non-English
                    # text) the window holds 2 * ctx bytes; half stays free for the reply: ctx bytes.
                    max_bytes = config.lemonade.ctx_size - prompt_bytes

                    def call(t: str, p: str) -> Optional[str]:
                        return summarize_lemonade(
                            t,
                            model=config.lemonade.model,
                            host=config.lemonade.host,
                            prompt=p,
                            timeout=config.lemonade.timeout_seconds,
                            preferred_models=config.lemonade.preferred_models,
                            ctx_size=config.lemonade.ctx_size,
                            think_off=config.lemonade.think_off,
                            load_timeout=config.lemonade.load_timeout_seconds,
                        )
                elif b == "ollama":
                    max_bytes = config.ollama.num_ctx - prompt_bytes

                    def call(t: str, p: str) -> Optional[str]:
                        return summarize_ollama(
                            t,
                            model=config.ollama.model,
                            host=config.ollama.host,
                            prompt=p,
                            timeout=config.ollama.timeout_seconds,
                            num_ctx=config.ollama.num_ctx,
                            think_off=config.ollama.think_off,
                        )
                else:
                    assert_never(b)
                if max_bytes <= 0:
                    raise BackendDown("context size too small for the prompt")
                result = _summarize_long(text, b, call, max_bytes, prompt)
                usage = _sum_usage(usages)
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

    # Extractive output is one text of at most max_chars already; only a model reply holds versions to pick from.
    summary = _cut(result, max_chars) if used_backend == "extractive" else _pick(result, max_chars)
    return (summary, used_backend, usage) if summary else (None, None, None)
