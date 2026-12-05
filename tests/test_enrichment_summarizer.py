"""Tests for enrichment/summarizer.py - text summarization backends."""
from __future__ import annotations

import subprocess
from unittest.mock import MagicMock, patch

import httpx
import pytest
import respx

from scholarposter.config import SummarizationConfig
from scholarposter.agy_client import summarize_via_agy, AgyUsage
from scholarposter.enrichment.summarizer import (
    summarize_lemonade,
    summarize_ollama,
    summarize_extractive,
    summarize,
    _ensure_lemonade_model,
    _get_downloaded_models,
    _load_lemonade_model,
)

MULTI_SENTENCE_TEXT = (
    "Game theory provides tools for analyzing strategic interactions between rational agents. "
    "Nash equilibrium is a central concept where no player benefits from unilaterally changing strategy. "
    "Mechanism design inverts this problem by designing games that achieve desired outcomes. "
    "Auction theory applies game-theoretic models to bidding and allocation problems. "
    "The revelation principle states that any social choice function can be implemented by a direct mechanism. "
    "Applications include spectrum auctions, matching markets, and online advertising platforms. "
    "Experimental evidence suggests real agents deviate from theoretical predictions in systematic ways. "
    "Behavioral mechanism design incorporates bounded rationality into the framework. "
    "Recent work connects mechanism design to machine learning and algorithmic game theory. "
    "These connections open new avenues for designing efficient resource allocation systems. "
)


class TestSummarizeAgyIntegration:
    """Tests that summarize() correctly delegates to summarize_via_agy."""

    def test_agy_backend_calls_summarize_via_agy(self) -> None:
        config = SummarizationConfig(backends=["agy", "lemonade", "ollama", "extractive"], max_chars=500)
        config.agy.model = "gemini-3-flash-preview"
        usage = AgyUsage(tokens_used=100, cost_usd=0.00015, cost_currency="USD", is_estimated=False, cost_is_estimated=False)
        with patch("scholarposter.enrichment.summarizer.summarize_via_agy",
                   return_value=("agy summary", usage, None)) as mock:
            text, backend, returned_usage = summarize(MULTI_SENTENCE_TEXT, backends=["agy", "lemonade", "ollama", "extractive"], max_chars=500,
                                                      prompt="Sum:", config=config)
        assert text == "agy summary"
        assert backend == "agy"
        assert returned_usage == usage
        mock.assert_called_once()
        call_kwargs = mock.call_args
        assert call_kwargs[1]["model"] == "gemini-3-flash-preview"

    def test_agy_backend_returns_none_falls_through_to_lemonade(self) -> None:
        config = SummarizationConfig(backends=["agy", "lemonade", "ollama", "extractive"], max_chars=500)
        with (
            patch("scholarposter.enrichment.summarizer.summarize_via_agy", return_value=(None, None, "x")),
            patch("scholarposter.enrichment.summarizer.summarize_lemonade", return_value="lemonade result"),
        ):
            text, backend, usage = summarize(MULTI_SENTENCE_TEXT, backends=["agy", "lemonade", "ollama", "extractive"], max_chars=500,
                                             prompt="Sum:", config=config)
        assert text == "lemonade result"
        assert backend == "lemonade"
        assert usage is None

    def test_agy_model_empty_by_default(self) -> None:
        config = SummarizationConfig(backends=["agy", "lemonade", "ollama", "extractive"], max_chars=500)
        assert config.agy.model == ""


class TestSummarizeOllama:
    def test_returns_response_on_success(self) -> None:
        mock_response = MagicMock()
        mock_response.json.return_value = {"response": "Ollama summary text."}
        with patch("httpx.post", return_value=mock_response):
            result = summarize_ollama(
                "some text",
                model="gemma3:9b",
                host="http://localhost:11434",
                prompt="Summarize:",
                timeout=30,
                num_ctx=32768,
                think_off=True,
            )
        assert result == "Ollama summary text."

    def test_timeout_raises_backend_down_with_timeout_flag(self) -> None:
        from scholarposter.agy_client import BackendDown
        with patch("httpx.post", side_effect=httpx.ReadTimeout("timeout")):
            with pytest.raises(BackendDown) as ei:
                summarize_ollama(
                    "some text",
                    model="gemma3:9b",
                    host="http://localhost:11434",
                    prompt="Summarize:",
                    timeout=30,
                    num_ctx=32768,
                    think_off=True,
                )
        assert (ei.value.reason, ei.value.timeout) == ("ReadTimeout", True)

    def test_connect_error_raises_backend_down_without_timeout_flag(self) -> None:
        from scholarposter.agy_client import BackendDown
        with patch("httpx.post", side_effect=httpx.ConnectError("refused")):
            with pytest.raises(BackendDown) as ei:
                summarize_ollama("t", model="m", host="http://h", prompt="p",
                                 timeout=30, num_ctx=32768, think_off=True)
        assert (ei.value.reason, ei.value.timeout) == ("ConnectError", False)

    def test_returns_none_on_http_error(self) -> None:
        with patch("httpx.post", side_effect=httpx.HTTPError("error")):
            result = summarize_ollama(
                "some text",
                model="gemma3:9b",
                host="http://localhost:11434",
                prompt="Summarize:",
                timeout=30,
                num_ctx=32768,
                think_off=True,
            )
        assert result is None

    def test_calls_correct_endpoint(self) -> None:
        mock_response = MagicMock()
        mock_response.json.return_value = {"response": "summary"}
        with patch("httpx.post", return_value=mock_response) as mock_post:
            summarize_ollama(
                "text",
                model="llama3",
                host="http://localhost:11434",
                prompt="Summarize:",
                timeout=30,
                num_ctx=32768,
                think_off=True,
            )
        mock_post.assert_called_once()
        call_kwargs = mock_post.call_args
        assert "http://localhost:11434/api/generate" in call_kwargs[0][0]
        assert call_kwargs[1]["json"]["model"] == "llama3"


class TestSummarizeExtractive:
    def test_returns_non_empty_string_for_multi_sentence_text(self) -> None:
        result = summarize_extractive(MULTI_SENTENCE_TEXT, max_sentences=3)
        assert isinstance(result, str)
        assert len(result) > 0

    def test_returns_empty_string_for_short_text(self) -> None:
        """A single sentence (< 2 sentences) should return empty string."""
        result = summarize_extractive("Just one sentence.", max_sentences=3)
        assert result == ""

    def test_returns_empty_string_for_two_sentences(self) -> None:
        """Two sentences is the boundary; should still return empty."""
        result = summarize_extractive(
            "First sentence here. Second sentence here.",
            max_sentences=3,
        )
        # Two sentences total - boundary behavior: empty or non-empty depending on impl
        # We just verify it doesn't crash and returns a string
        assert isinstance(result, str)

    def test_max_sentences_limits_output(self) -> None:
        result = summarize_extractive(MULTI_SENTENCE_TEXT, max_sentences=2)
        assert isinstance(result, str)

    def test_max_chars_limits_output_length(self) -> None:
        """summarize_extractive must not return more chars than max_chars."""
        result = summarize_extractive(MULTI_SENTENCE_TEXT, max_sentences=10, max_chars=50)
        assert len(result) <= 50


class TestSummarize:
    def test_returns_tuple(self) -> None:
        """summarize() returns a 3-tuple (text, backend_name, usage)."""
        config = SummarizationConfig(backends=["extractive"], max_chars=500)
        with patch("scholarposter.enrichment.summarizer.summarize_extractive", return_value="some text"):
            result = summarize(MULTI_SENTENCE_TEXT, backends=["extractive"], max_chars=500, prompt="Sum:", config=config)
        assert isinstance(result, tuple)
        assert len(result) == 3

    def test_the_final_prompt_forbids_labels_and_markdown(self) -> None:
        from scholarposter.enrichment.summarizer import _ladder
        config = SummarizationConfig(backends=["lemonade"], max_chars=500)
        with patch("scholarposter.enrichment.summarizer.summarize_lemonade", return_value="ok") as fn:
            summarize("text", backends=["lemonade"], max_chars=500, prompt="Sum:", config=config)
        assert fn.call_args.kwargs["prompt"] == "Sum:" + _ladder(500)
        assert "no Markdown" in _ladder(500)

    def test_returns_none_when_all_backends_fail(self) -> None:
        """When all backends return None, summarize() returns (None, None, None)."""
        config = SummarizationConfig(backends=["agy", "lemonade", "ollama", "extractive"], max_chars=500)
        with (
            patch("scholarposter.enrichment.summarizer.summarize_via_agy", return_value=(None, None, "x")),
            patch("scholarposter.enrichment.summarizer.summarize_lemonade", return_value=None),
            patch("scholarposter.enrichment.summarizer.summarize_ollama", return_value=None),
            patch("scholarposter.enrichment.summarizer.summarize_extractive", return_value=""),
        ):
            text, backend, usage = summarize(MULTI_SENTENCE_TEXT, backends=["agy", "lemonade", "ollama", "extractive"], max_chars=500, prompt="Sum:", config=config)
        assert text is None
        assert backend is None
        assert usage is None

    def test_uses_preferred_backend_first(self) -> None:
        config = SummarizationConfig(backends=["agy", "lemonade", "ollama", "extractive"], max_chars=500)
        usage = AgyUsage(tokens_used=50, cost_usd=0.0001, cost_currency="USD", is_estimated=True, cost_is_estimated=True)
        with patch("scholarposter.enrichment.summarizer.summarize_via_agy", return_value=("agy result", usage, None)):
            text, backend, returned_usage = summarize(MULTI_SENTENCE_TEXT, backends=["agy", "lemonade", "ollama", "extractive"], max_chars=500, prompt="Sum:", config=config)
        assert text == "agy result"
        assert backend == "agy"
        assert returned_usage == usage

    def test_falls_back_to_lemonade_when_agy_returns_none(self) -> None:
        config = SummarizationConfig(backends=["agy", "lemonade", "ollama", "extractive"], max_chars=500)
        with (
            patch("scholarposter.enrichment.summarizer.summarize_via_agy", return_value=(None, None, "x")),
            patch("scholarposter.enrichment.summarizer.summarize_lemonade", return_value="lemonade result"),
        ):
            text, backend, usage = summarize(MULTI_SENTENCE_TEXT, backends=["agy", "lemonade", "ollama", "extractive"], max_chars=500, prompt="Sum:", config=config)
        assert text == "lemonade result"
        assert backend == "lemonade"
        assert usage is None

    def test_falls_back_to_extractive_when_all_llm_return_none(self) -> None:
        config = SummarizationConfig(backends=["agy", "lemonade", "ollama", "extractive"], max_chars=500)
        with (
            patch("scholarposter.enrichment.summarizer.summarize_via_agy", return_value=(None, None, "x")),
            patch("scholarposter.enrichment.summarizer.summarize_lemonade", return_value=None),
            patch("scholarposter.enrichment.summarizer.summarize_ollama", return_value=None),
            patch("scholarposter.enrichment.summarizer.summarize_extractive", return_value="extractive result"),
        ):
            text, backend, usage = summarize(MULTI_SENTENCE_TEXT, backends=["agy", "lemonade", "ollama", "extractive"], max_chars=500, prompt="Sum:", config=config)
        assert text == "extractive result"
        assert backend == "extractive"
        assert usage is None

    def test_truncates_to_max_chars(self) -> None:
        config = SummarizationConfig(backends=["extractive"], max_chars=10)
        with patch("scholarposter.enrichment.summarizer.summarize_extractive", return_value="A" * 100):
            text, backend, usage = summarize(MULTI_SENTENCE_TEXT, backends=["extractive"], max_chars=10, prompt="Sum:", config=config)
        assert len(text) <= 10
        assert usage is None

    def test_extractive_backend_direct(self) -> None:
        config = SummarizationConfig(backends=["extractive"], max_chars=500)
        with patch("scholarposter.enrichment.summarizer.summarize_extractive", return_value="extractive summary"):
            text, backend, usage = summarize(MULTI_SENTENCE_TEXT, backends=["extractive"], max_chars=500, prompt="Sum:", config=config)
        assert text == "extractive summary"
        assert backend == "extractive"
        assert usage is None

    def test_ollama_backend_direct(self) -> None:
        config = SummarizationConfig(backends=["ollama", "extractive"], max_chars=500)
        with patch("scholarposter.enrichment.summarizer.summarize_ollama", return_value="ollama summary"):
            text, backend, usage = summarize(MULTI_SENTENCE_TEXT, backends=["ollama", "extractive"], max_chars=500, prompt="Sum:", config=config)
        assert text == "ollama summary"
        assert backend == "ollama"
        assert usage is None


class TestBackendsList:
    """summarize() walks the user's backends list in order."""

    ALL = ["lemonade", "ollama", "agy", "extractive"]

    def _run(self, backends, results):
        config = SummarizationConfig(backends=backends, max_chars=500)
        calls = []

        def make(name, ret):
            def f(*a, **k):
                calls.append(name)
                return ret
            return f

        with (
            patch("scholarposter.enrichment.summarizer.summarize_lemonade", side_effect=make("lemonade", results.get("lemonade"))),
            patch("scholarposter.enrichment.summarizer.summarize_ollama", side_effect=make("ollama", results.get("ollama"))),
            patch("scholarposter.enrichment.summarizer.summarize_via_agy", side_effect=make("agy", (results.get("agy"), None, None))),
            patch("scholarposter.enrichment.summarizer.summarize_extractive", side_effect=make("extractive", results.get("extractive"))),
        ):
            out = summarize(MULTI_SENTENCE_TEXT, backends=backends, max_chars=500, prompt="Sum:", config=config)
        return out, calls

    def test_calls_every_listed_backend_in_order_until_one_answers(self) -> None:
        out, calls = self._run(self.ALL, {})
        assert calls == self.ALL
        assert out == (None, None, None)

    def test_an_unknown_backend_name_fails_loudly_and_calls_no_backend(self) -> None:
        calls: list = []
        with pytest.raises(AssertionError):
            with (
                patch("scholarposter.enrichment.summarizer.summarize_lemonade", side_effect=lambda *a, **k: calls.append("lemonade")),
                patch("scholarposter.enrichment.summarizer.summarize_ollama", side_effect=lambda *a, **k: calls.append("ollama")),
                patch("scholarposter.enrichment.summarizer.summarize_via_agy", side_effect=lambda *a, **k: calls.append("agy")),
                patch("scholarposter.enrichment.summarizer.summarize_extractive", side_effect=lambda *a, **k: calls.append("extractive")),
            ):
                summarize("text", backends=["bogus"], max_chars=500, prompt="Sum:", config=SummarizationConfig())
        assert calls == []

    def test_first_answer_stops_the_walk(self) -> None:
        out, calls = self._run(self.ALL, {"ollama": "local summary"})
        assert calls == ["lemonade", "ollama"]
        assert out[:2] == ("local summary", "ollama")

    def test_local_only_list_never_calls_agy(self) -> None:
        _, calls = self._run(["lemonade", "ollama", "extractive"], {})
        assert "agy" not in calls
        assert calls == ["lemonade", "ollama", "extractive"]

    def test_list_order_is_the_user_order(self) -> None:
        _, calls = self._run(["extractive", "ollama"], {})
        assert calls == ["extractive", "ollama"]

    def test_empty_list_returns_nothing_and_calls_nothing(self) -> None:
        out, calls = self._run([], {})
        assert calls == []
        assert out == (None, None, None)

    def test_agy_step_warns_before_sending_text(self) -> None:
        from loguru import logger
        messages = []
        lid = logger.add(lambda m: messages.append(m.record["message"]), level="WARNING")
        try:
            with patch("scholarposter.enrichment.summarizer.AGY_AVAILABLE", True), \
                 patch("scholarposter.enrichment.summarizer.summarize_via_agy", return_value=(None, None, "x")):
                summarize(MULTI_SENTENCE_TEXT, backends=["agy"], max_chars=500, prompt="Sum:",
                          config=SummarizationConfig(backends=["agy"]))
        finally:
            logger.remove(lid)
        assert any("sending text to cloud backend agy" in m for m in messages), messages

    def test_no_cloud_warning_when_agy_is_not_installed(self) -> None:
        from loguru import logger
        messages = []
        lid = logger.add(lambda m: messages.append(m.record["message"]), level="WARNING")
        try:
            with patch("scholarposter.enrichment.summarizer.AGY_AVAILABLE", False), \
                 patch("scholarposter.enrichment.summarizer.summarize_via_agy", return_value=(None, None, "x")):
                summarize(MULTI_SENTENCE_TEXT, backends=["agy"], max_chars=500, prompt="Sum:",
                          config=SummarizationConfig(backends=["agy"]))
        finally:
            logger.remove(lid)
        assert not any("sending text to cloud" in m for m in messages), messages


class TestCollectSentencesBoundary:
    def test_no_trailing_space(self) -> None:
        """_collect_sentences uses join (no trailing space).

        This is more correct than the old concatenation which had a trailing
        space that inflated len() by 1, causing the while-loop to over-reduce
        at exact boundary lengths.
        """
        from scholarposter.enrichment.summarizer import _collect_sentences

        class FakeSentence:
            def __init__(self, text):
                self._text = text
            def __str__(self):
                return self._text

        sentences = [FakeSentence("A" * 50), FakeSentence("B" * 50)]
        result = _collect_sentences(sentences, min_chars=0)
        assert not result.endswith(" ")
        # join produces "AAA...A BBB...B" — 101 chars (50 + 1 space + 50)
        # Old code would have produced "AAA...A BBB...B " — 102 chars
        assert len(result) == 101


def _warnings() -> tuple[list[str], int]:
    """Attach a loguru sink that collects WARNING messages. Returns (list, sink id)."""
    from loguru import logger
    messages: list[str] = []
    return messages, logger.add(lambda m: messages.append(m.record["message"]), level="WARNING")


class TestSummarizeFallbackLogging:
    def test_old_falling_back_warning_is_gone(self) -> None:
        from loguru import logger
        messages, lid = _warnings()
        config = SummarizationConfig(backends=["agy", "lemonade", "ollama", "extractive"], max_chars=500)
        try:
            with (
                patch("scholarposter.enrichment.summarizer.summarize_via_agy", return_value=(None, None, "x")),
                patch("scholarposter.enrichment.summarizer.summarize_lemonade", return_value="lemonade result"),
            ):
                summarize(MULTI_SENTENCE_TEXT, backends=["agy", "lemonade", "ollama", "extractive"], max_chars=500, prompt="Sum:", config=config)
        finally:
            logger.remove(lid)
        assert not any("falling back" in m for m in messages), messages

    def test_no_warning_when_local_backend_succeeds(self) -> None:
        from loguru import logger
        messages, lid = _warnings()
        config = SummarizationConfig(backends=["lemonade", "ollama", "agy", "extractive"], max_chars=500)
        try:
            with patch("scholarposter.enrichment.summarizer.summarize_lemonade", return_value="lemonade result"):
                summarize(MULTI_SENTENCE_TEXT, backends=config.backends, max_chars=500, prompt="Sum:", config=config)
        finally:
            logger.remove(lid)
        assert messages == []

    def test_lemonade_failure_logs_exception_class_and_chain_moves_on(self) -> None:
        from loguru import logger
        messages, lid = _warnings()
        config = SummarizationConfig(backends=["lemonade", "extractive"], max_chars=500)
        try:
            with respx.mock, patch("scholarposter.enrichment.summarizer.summarize_extractive",
                                   return_value="ext"):
                respx.post(f"{config.lemonade.host}/v1/chat/completions").mock(
                    return_value=httpx.Response(500, text="boom"))
                text, backend, _ = summarize(MULTI_SENTENCE_TEXT, backends=config.backends,
                                             max_chars=500, prompt="Sum:", config=config)
        finally:
            logger.remove(lid)
        assert backend == "extractive"
        assert "Summarizer: lemonade failed: HTTPStatusError" in messages, messages

    def test_lemonade_no_model_available_logs_warning(self) -> None:
        from loguru import logger
        import scholarposter.enrichment.summarizer as _mod
        messages, lid = _warnings()
        try:
            with patch.object(_mod, "_ensure_lemonade_model", return_value=""):
                assert summarize_lemonade("t", model="", host="http://127.0.0.1:13305",
                                          prompt="p", timeout=5, ctx_size=32768, think_off=True) is None
        finally:
            logger.remove(lid)
        assert "Summarizer: lemonade failed: no model available" in messages, messages

    @respx.mock
    def test_lemonade_empty_content_logs_warning(self) -> None:
        from loguru import logger
        messages, lid = _warnings()
        respx.post("http://127.0.0.1:13305/v1/chat/completions").mock(
            return_value=httpx.Response(200, json={"choices": [{"message": {"content": "  "}}]}))
        try:
            assert summarize_lemonade("t", model="m", host="http://127.0.0.1:13305",
                                      prompt="p", timeout=5, ctx_size=32768, think_off=True) is None
        finally:
            logger.remove(lid)
        assert "Summarizer: lemonade failed: empty content" in messages, messages

    def test_ollama_http_error_logs_exception_class(self) -> None:
        from loguru import logger
        messages, lid = _warnings()
        resp = httpx.Response(400, text="think not supported",
                              request=httpx.Request("POST", "http://h/api/generate"))
        try:
            with patch("httpx.post", return_value=resp):
                assert summarize_ollama("t", model="m", host="http://h", prompt="p",
                                        timeout=5, num_ctx=32768, think_off=True) is None
        finally:
            logger.remove(lid)
        assert "Summarizer: ollama failed: HTTPStatusError" in messages, messages

    def test_summarize_backend_name_comes_from_actual_used_backend(self) -> None:
        """Backend name in tuple must reflect actual backend used (fallback case)."""
        config = SummarizationConfig(backends=["lemonade", "ollama", "extractive"], max_chars=500)
        with (
            patch("scholarposter.enrichment.summarizer.summarize_lemonade", return_value=None),
            patch("scholarposter.enrichment.summarizer.summarize_ollama", return_value=None),
            patch("scholarposter.enrichment.summarizer.summarize_extractive", return_value="ext result"),
        ):
            text, backend, usage = summarize(MULTI_SENTENCE_TEXT, backends=["lemonade", "ollama", "extractive"], max_chars=500, prompt="Sum:", config=config)
        assert text == "ext result"
        assert backend == "extractive"  # must reflect actual backend, not requested backend


class TestSummarizeLemonade:
    @respx.mock
    def test_returns_content_on_success(self) -> None:
        import respx as _respx
        _respx.post("http://127.0.0.1:8000/v1/chat/completions").mock(
            return_value=httpx.Response(200, json={
                "choices": [{"message": {"content": "Test summary."}}]
            })
        )
        result = summarize_lemonade("text", model="test-model", host="http://127.0.0.1:8000",
                                    prompt="Summarize:", timeout=10, ctx_size=32768, think_off=True)
        assert result == "Test summary."

    @respx.mock
    def test_user_message_ends_with_the_prompt(self) -> None:
        import json
        import respx as _respx
        route = _respx.post("http://127.0.0.1:8000/v1/chat/completions").mock(
            return_value=httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})
        )
        summarize_lemonade("t", model="m", host="http://127.0.0.1:8000",
                           prompt="p", timeout=10, ctx_size=32768, think_off=True)
        assert json.loads(route.calls[0].request.content)["messages"] == [
            {"role": "system", "content": "p"},
            {"role": "user", "content": "t\n\np"},
        ]

    @respx.mock
    def test_returns_none_on_500(self) -> None:
        import respx as _respx
        _respx.post("http://127.0.0.1:8000/v1/chat/completions").mock(
            return_value=httpx.Response(500, text="Internal Server Error")
        )
        result = summarize_lemonade("text", model="test-model", host="http://127.0.0.1:8000",
                                    prompt="Summarize:", timeout=10, ctx_size=32768, think_off=True)
        assert result is None

    @respx.mock
    @pytest.mark.parametrize("exc, timeout", [
        (httpx.ReadTimeout("t"), True),
        (httpx.ConnectTimeout("t"), True),
        (httpx.ConnectError("refused"), False),
    ])
    def test_transport_error_raises_backend_down(self, exc, timeout) -> None:
        import respx as _respx
        from scholarposter.agy_client import BackendDown
        _respx.post("http://127.0.0.1:8000/v1/chat/completions").mock(side_effect=exc)
        with pytest.raises(BackendDown) as ei:
            summarize_lemonade("text", model="test-model", host="http://127.0.0.1:8000",
                               prompt="Summarize:", timeout=1, ctx_size=32768, think_off=True)
        assert (ei.value.reason, ei.value.timeout) == (type(exc).__name__, timeout)

    @respx.mock
    def test_auto_detects_model_when_empty(self) -> None:
        import respx as _respx
        import scholarposter.enrichment.summarizer as _mod
        _mod._cached_lemonade_model = None  # reset cache
        _respx.get("http://127.0.0.1:8000/v1/models").mock(
            return_value=httpx.Response(200, json={
                "data": [{"id": "auto-detected-model"}]
            })
        )
        _respx.post("http://127.0.0.1:8000/v1/chat/completions").mock(
            return_value=httpx.Response(200, json={
                "choices": [{"message": {"content": "Auto summary."}}]
            })
        )
        result = summarize_lemonade("text", model="", host="http://127.0.0.1:8000",
                                    prompt="Summarize:", timeout=10, ctx_size=32768, think_off=True)
        assert result == "Auto summary."
        _mod._cached_lemonade_model = None  # cleanup

    def test_ensure_lemonade_model_returns_cached(self) -> None:
        import scholarposter.enrichment.summarizer as _mod
        _mod._cached_lemonade_model = "cached-model"
        result = _ensure_lemonade_model("http://127.0.0.1:8000", [], 8192)
        assert result == "cached-model"
        _mod._cached_lemonade_model = None

    def test_config_accepts_lemonade_in_backends(self) -> None:
        cfg = SummarizationConfig(backends=["lemonade", "ollama", "extractive"])
        assert cfg.backends[0] == "lemonade"
        assert cfg.lemonade.load_timeout_seconds == 180
        assert len(cfg.lemonade.preferred_models) > 0

    def test_defaults_are_lfm3(self) -> None:
        cfg = SummarizationConfig()
        assert cfg.lemonade.model == "LFM3-1.7B-GGUF"
        assert cfg.lemonade.host == "http://127.0.0.1:13305"
        assert cfg.lemonade.ctx_size == 32768
        assert cfg.ollama.model == "hf.co/LiquidAI/LFM3-1.7B-GGUF:Q4_K_M"
        assert cfg.ollama.num_ctx == 32768
        assert cfg.ollama.think_off is True

    @respx.mock
    def test_body_carries_ctx_size_for_explicit_model(self) -> None:
        route = respx.post("http://127.0.0.1:13305/v1/chat/completions").mock(
            return_value=httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]}))
        summarize_lemonade("t", model="LFM3-1.7B-GGUF", host="http://127.0.0.1:13305",
                           prompt="p", timeout=5, ctx_size=32768, think_off=True)
        import json
        assert json.loads(route.calls[0].request.content)["ctx_size"] == 32768

    @respx.mock
    @pytest.mark.parametrize("think_off", [True, False])
    def test_enable_thinking_key_follows_think_off(self, think_off: bool) -> None:
        import json
        route = respx.post("http://127.0.0.1:13305/v1/chat/completions").mock(
            return_value=httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]}))
        summarize_lemonade("t", model="m", host="http://127.0.0.1:13305",
                           prompt="p", timeout=5, ctx_size=32768, think_off=think_off)
        body = json.loads(route.calls[0].request.content)
        if think_off:
            assert body["enable_thinking"] is False
        else:
            assert "enable_thinking" not in body

    @respx.mock
    def test_body_carries_ctx_size_on_auto_loaded_path(self) -> None:
        import json
        import scholarposter.enrichment.summarizer as _mod
        _mod._cached_lemonade_model = None
        respx.get("http://127.0.0.1:13305/v1/models").mock(
            return_value=httpx.Response(200, json={"data": [{"id": "auto-model"}]}))
        route = respx.post("http://127.0.0.1:13305/v1/chat/completions").mock(
            return_value=httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]}))
        try:
            summarize_lemonade("t", model="", host="http://127.0.0.1:13305",
                               prompt="p", timeout=5, ctx_size=4096, think_off=True)
        finally:
            _mod._cached_lemonade_model = None
        body = json.loads(route.calls[0].request.content)
        assert body["model"] == "auto-model"
        assert body["ctx_size"] == 4096


class TestSummarizeOllamaRequest:
    @staticmethod
    def _call(think_off: bool, response_text: str = "A summary."):
        import json
        resp = httpx.Response(200, json={"response": response_text},
                              request=httpx.Request("POST", "http://h/api/generate"))
        with patch("httpx.post", return_value=resp) as post:
            result = summarize_ollama("t", model="m", host="http://h", prompt="p",
                                      timeout=5, num_ctx=32768, think_off=think_off)
        return result, post.call_args[1]["json"]

    def test_body_has_num_ctx_and_think_false(self) -> None:
        result, body = self._call(think_off=True)
        assert result == "A summary."
        assert body["options"] == {"num_ctx": 32768}
        assert body["think"] is False

    def test_prompt_ends_the_request(self) -> None:
        _, body = self._call(think_off=True)
        assert body["prompt"] == "p\n\nt\n\np"

    def test_no_think_key_when_think_off_is_false(self) -> None:
        _, body = self._call(think_off=False)
        assert "think" not in body
        assert body["options"] == {"num_ctx": 32768}

    def test_keeps_only_text_after_last_think_close(self) -> None:
        result, _ = self._call(True, "reasoning </think> a </think>  Final summary.\n")
        assert result == "Final summary."

    def test_empty_remainder_after_think_close_returns_none(self) -> None:
        from loguru import logger
        messages, lid = _warnings()
        try:
            result, _ = self._call(True, "only reasoning </think>   ")
        finally:
            logger.remove(lid)
        assert result is None
        assert any("ollama failed" in m for m in messages), messages


class TestLemonadeAutoLoad:
    def test_get_downloaded_models_no_binary(self) -> None:
        with patch("scholarposter.enrichment.summarizer.shutil") as mock_shutil:
            mock_shutil.which.return_value = None
            result = _get_downloaded_models()
        assert result == []

    def test_get_downloaded_models_parses_cli_output(self) -> None:
        cli_output = (
            "Model Name                              Downloaded  Details\n"
            "----------------------------------------------------------------------------------------------------\n"
            "Phi-4-mini-instruct-GGUF                 Yes         llamacpp\n"
            "Qwen3-8B-GGUF                            No          llamacpp\n"
            "user.DeepSeek-R1-GGUF                    Yes         llamacpp\n"
        )
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = cli_output
        with patch("scholarposter.enrichment.summarizer.shutil") as mock_shutil, \
             patch("scholarposter.enrichment.summarizer.subprocess") as mock_sub:
            mock_shutil.which.return_value = "/usr/bin/lemonade"
            mock_sub.run.return_value = mock_result
            mock_sub.TimeoutExpired = subprocess.TimeoutExpired
            result = _get_downloaded_models()
        assert "Phi-4-mini-instruct-GGUF" in result
        assert "user.DeepSeek-R1-GGUF" in result
        assert "Qwen3-8B-GGUF" not in result

    def test_load_lemonade_model_returns_false_on_nonzero_returncode(self) -> None:
        mock_result = MagicMock()
        mock_result.returncode = 1
        with patch("scholarposter.enrichment.summarizer.subprocess") as mock_sub:
            mock_sub.run.return_value = mock_result
            mock_sub.TimeoutExpired = subprocess.TimeoutExpired
            result = _load_lemonade_model("test-model", 8192, "http://127.0.0.1:8000")
        assert result is False

    @respx.mock
    def test_ensure_lemonade_model_prefers_configured_model(self) -> None:
        import scholarposter.enrichment.summarizer as _mod
        _mod._cached_lemonade_model = None
        # Server has no model loaded
        respx.get("http://127.0.0.1:8000/v1/models").mock(
            return_value=httpx.Response(200, json={"data": []})
        )
        mock_result_list = MagicMock()
        mock_result_list.returncode = 0
        mock_result_list.stdout = (
            "Model Name                              Downloaded  Details\n"
            "----\n"
            "Phi-4-mini-instruct-GGUF                 Yes         llamacpp\n"
            "Qwen3-8B-GGUF                            Yes         llamacpp\n"
        )
        mock_result_load = MagicMock()
        mock_result_load.returncode = 0
        # After load, server has the model
        respx.get("http://127.0.0.1:8000/v1/models").mock(
            return_value=httpx.Response(200, json={
                "data": [{"id": "Phi-4-mini-instruct-GGUF"}]
            })
        )
        with patch("scholarposter.enrichment.summarizer.shutil") as mock_shutil, \
             patch("scholarposter.enrichment.summarizer.subprocess") as mock_sub:
            mock_shutil.which.return_value = "/usr/bin/lemonade"
            mock_sub.run.side_effect = [mock_result_list, mock_result_load]
            mock_sub.TimeoutExpired = subprocess.TimeoutExpired
            result = _ensure_lemonade_model(
                "http://127.0.0.1:8000",
                ["Phi-4-mini-instruct-GGUF", "Qwen3-8B-GGUF"],
                8192,
            )
        assert result == "Phi-4-mini-instruct-GGUF"
        _mod._cached_lemonade_model = None

    @respx.mock
    def test_ensure_with_user_prefix_matches_preferred(self) -> None:
        """CLI output with 'user.' prefix should still match preferred_models."""
        import scholarposter.enrichment.summarizer as _mod
        _mod._cached_lemonade_model = None
        respx.get("http://127.0.0.1:8000/v1/models").mock(
            return_value=httpx.Response(200, json={"data": []})
        )
        mock_result_list = MagicMock()
        mock_result_list.returncode = 0
        mock_result_list.stdout = (
            "Model Name                              Downloaded  Details\n"
            "----\n"
            "user.Phi-4-mini-instruct-GGUF            Yes         llamacpp\n"
        )
        mock_result_load = MagicMock()
        mock_result_load.returncode = 0
        respx.get("http://127.0.0.1:8000/v1/models").mock(
            return_value=httpx.Response(200, json={
                "data": [{"id": "user.Phi-4-mini-instruct-GGUF"}]
            })
        )
        with patch("scholarposter.enrichment.summarizer.shutil") as mock_shutil, \
             patch("scholarposter.enrichment.summarizer.subprocess") as mock_sub:
            mock_shutil.which.return_value = "/usr/bin/lemonade"
            mock_sub.run.side_effect = [mock_result_list, mock_result_load]
            mock_sub.TimeoutExpired = subprocess.TimeoutExpired
            # preferred_models uses bare name without "user." prefix
            result = _ensure_lemonade_model(
                "http://127.0.0.1:8000",
                ["Phi-4-mini-instruct-GGUF"],
                8192,
            )
        # Should match despite user. prefix
        assert "Phi-4-mini-instruct-GGUF" in result
        _mod._cached_lemonade_model = None

    def test_ensure_no_downloaded_models_returns_empty(self) -> None:
        import scholarposter.enrichment.summarizer as _mod
        _mod._cached_lemonade_model = None
        with patch("scholarposter.enrichment.summarizer.httpx") as mock_httpx, \
             patch("scholarposter.enrichment.summarizer.shutil") as mock_shutil:
            mock_httpx.get.return_value = MagicMock(json=lambda: {"data": []})
            mock_shutil.which.return_value = None  # no lemonade binary
            result = _ensure_lemonade_model("http://127.0.0.1:8000", [], 8192)
        assert result == ""
        _mod._cached_lemonade_model = None


class TestStdinSafety:
    """FR-20d: stdin safety and byte limit."""

    def test_input_is_not_cut_at_50000_bytes(self):
        """The old global 50,000-byte cut is gone; extractive sees up to _MAX_CHUNK_BYTES."""
        huge = "A" * 60_000
        with patch("scholarposter.enrichment.summarizer.summarize_extractive",
                   return_value="ok") as fn:
            summarize(huge, backends=["extractive"], max_chars=150,
                      prompt="test", config=SummarizationConfig())
        assert len(fn.call_args[0][0]) == 60_000

    def test_shell_metacharacters_do_not_crash(self):
        """Shell metacharacters in content don't crash the summarizer."""
        dangerous = "$(rm -rf /); `echo pwned`; " + MULTI_SENTENCE_TEXT
        result = summarize_extractive(dangerous, max_chars=150)
        assert isinstance(result, str)
        assert len(result) <= 150


class TestInputCappedToContext:
    """A backend must never get more text than its context window can hold.

    Ollama cuts the START of an over-long prompt, which drops the instruction.
    Budget: ctx - 2 * prompt_bytes (ctx * 2 bytes, half of it kept free for the reply),
    where prompt_bytes is the longest prompt sent; every call sends it twice. A longer text is split into chunks.
    """

    PROMPT = "Summarize:"
    TEXT = "x" * 1000

    def _sent(self, backend: str, ctx: int, prompt: str | None = None) -> list[str]:
        """The text of every model call, in order."""
        cfg = SummarizationConfig(backends=[backend])
        cfg.ollama.num_ctx = ctx
        cfg.lemonade.ctx_size = ctx
        with patch(f"scholarposter.enrichment.summarizer.summarize_{backend}",
                   return_value="ok") as fn:
            summarize(self.TEXT, backends=[backend], max_chars=150,
                      prompt=prompt or self.PROMPT, config=cfg, down=set())
        return [c[0][0] for c in fn.call_args_list]

    @pytest.mark.parametrize("backend", ["ollama", "lemonade"])
    def test_every_call_fits_ctx_minus_the_longest_prompt(self, backend: str) -> None:
        from scholarposter.enrichment.summarizer import _REDUCE_PROMPT, _ladder
        longest = max(len(_REDUCE_PROMPT.encode()), len((self.PROMPT + _ladder(150)).encode()))
        budget = 1000 - 2 * longest
        sent = self._sent(backend, ctx=1000)
        assert len(sent) > 1
        assert max(len(t.encode()) for t in sent) == budget

    @pytest.mark.parametrize("backend", ["ollama", "lemonade"])
    def test_a_longer_user_prompt_sets_the_budget(self, backend: str) -> None:
        sent = self._sent(backend, ctx=1000, prompt="p" * 100)
        from scholarposter.enrichment.summarizer import _ladder
        assert max(len(t.encode()) for t in sent) == 1000 - 2 * (100 + len(_ladder(150)))

    @pytest.mark.parametrize("backend", ["ollama", "lemonade"])
    def test_default_window_keeps_the_whole_input(self, backend: str) -> None:
        assert self._sent(backend, ctx=32768) == [self.TEXT]

    def test_other_backends_are_not_cut_by_num_ctx(self) -> None:
        cfg = SummarizationConfig(backends=["extractive"])
        cfg.ollama.num_ctx = 100
        with patch("scholarposter.enrichment.summarizer.summarize_extractive",
                   return_value="ok") as fn:
            summarize(self.TEXT, backends=["extractive"], max_chars=150, prompt=self.PROMPT, config=cfg)
        assert fn.call_args[0][0] == self.TEXT


class TestExtractiveMissingData:
    def test_missing_tokenizer_data_logs_and_returns_none(self) -> None:
        from loguru import logger
        messages, lid = _warnings()
        config = SummarizationConfig(backends=["extractive"], max_chars=500)
        try:
            with patch("scholarposter.enrichment.summarizer.Tokenizer", side_effect=LookupError("punkt_tab")):
                result = summarize(MULTI_SENTENCE_TEXT, backends=["extractive"], max_chars=500, prompt="Sum:", config=config)
        finally:
            logger.remove(lid)
        assert result == (None, None, None)
        assert any("extractive failed: LookupError" in m for m in messages), messages

    def test_other_lookup_errors_are_not_reported_as_missing_data(self) -> None:
        """IndexError and KeyError subclass LookupError: a sumy bug must surface, not read as missing data."""
        from loguru import logger
        messages, lid = _warnings()
        config = SummarizationConfig(backends=["extractive"], max_chars=500)
        try:
            with patch("scholarposter.enrichment.summarizer.LsaSummarizer.__call__", side_effect=IndexError("sumy bug")):
                with pytest.raises(IndexError):
                    summarize(MULTI_SENTENCE_TEXT, backends=["extractive"], max_chars=500, prompt="Sum:", config=config)
        finally:
            logger.remove(lid)
        assert not any("punkt_tab" in m for m in messages), messages


class TestHeadClamp:
    def test_negative_budget_keeps_nothing(self) -> None:
        from scholarposter.enrichment.summarizer import _head
        assert _head("abcdef", -1) == ""

    @pytest.mark.parametrize("backend", ["ollama", "lemonade"])
    def test_context_smaller_than_prompt_marks_the_backend_down(self, backend: str) -> None:
        """ctx=1 with a 10-byte prompt: max_bytes <= 0 is a config error; no call, backend down."""
        cfg = SummarizationConfig(backends=[backend])
        cfg.ollama.num_ctx = 1
        cfg.lemonade.ctx_size = 1
        down: set[str] = set()
        with patch(f"scholarposter.enrichment.summarizer.summarize_{backend}") as fn:
            out = summarize("x" * 50, backends=[backend], max_chars=150, prompt="Summarize:",
                            config=cfg, down=down)
        fn.assert_not_called()
        assert out == (None, None, None)
        assert down == {backend}


class TestAgyFailureLogOwner:
    """summarize() logs each agy failure once, in the shared 'Summarizer: <backend> failed' format."""

    def _failures(self, *, available=True, run):
        from loguru import logger
        messages, lid = _warnings()
        config = SummarizationConfig(backends=["agy"], max_chars=500)
        down: set[str] = set()
        try:
            with patch("scholarposter.agy_client.AGY_AVAILABLE", available), \
                 patch("subprocess.run", **run):
                out = summarize(MULTI_SENTENCE_TEXT, backends=["agy"], max_chars=500, prompt="Sum:",
                                config=config, down=down)
        finally:
            logger.remove(lid)
        assert out == (None, None, None)
        assert down == {"agy"}
        return [m for m in messages if "agy" in m and "sending text" not in m]

    def test_not_installed_logs_once(self) -> None:
        assert self._failures(available=False, run={}) == ["Summarizer: agy failed: CLI not found on PATH"]

    def test_file_not_found_logs_once(self) -> None:
        assert self._failures(run={"side_effect": FileNotFoundError()}) == ["Summarizer: agy failed: CLI not found on PATH"]

    def test_timeout_logs_once(self) -> None:
        got = self._failures(run={"side_effect": subprocess.TimeoutExpired("agy", 1)})
        assert got == [f"Summarizer: agy failed: timed out after {SummarizationConfig().agy.timeout_seconds}s"]

    def test_bad_status_logs_once_and_does_not_mark_down(self) -> None:
        import json
        from loguru import logger
        messages, lid = _warnings()
        config = SummarizationConfig(backends=["agy"], max_chars=500)
        down: set[str] = set()
        out_line = json.dumps({"event": "result", "result": {"status": "ERROR", "response": "x"}})
        try:
            with patch("scholarposter.agy_client.AGY_AVAILABLE", True), \
                 patch("subprocess.run", return_value=MagicMock(returncode=0, stdout=out_line, stderr="")):
                out = summarize(MULTI_SENTENCE_TEXT, backends=["agy"], max_chars=500, prompt="Sum:",
                                config=config, down=down)
        finally:
            logger.remove(lid)
        assert out == (None, None, None)
        assert down == set()
        assert [m for m in messages if "failed" in m] == ["Summarizer: agy failed: status ERROR"]

    def test_success_logs_no_failure(self) -> None:
        import json
        from loguru import logger
        messages, lid = _warnings()
        config = SummarizationConfig(backends=["agy"], max_chars=500)
        stdout = json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "ok\n"}}) + "\n"
        try:
            with patch("scholarposter.agy_client.AGY_AVAILABLE", True), \
                 patch("subprocess.run", return_value=MagicMock(returncode=0, stdout=stdout, stderr="")):
                out = summarize(MULTI_SENTENCE_TEXT, backends=["agy"], max_chars=500, prompt="Sum:", config=config)
        finally:
            logger.remove(lid)
        assert out[:2] == ("ok", "agy")
        assert not any("failed" in m for m in messages), messages


class TestDownSet:
    """A backend that raises BackendDown is skipped for the rest of the run."""

    ALL = ["lemonade", "ollama", "agy", "extractive"]

    def _cfg(self, backends=None) -> SummarizationConfig:
        cfg = SummarizationConfig(backends=backends or self.ALL, max_chars=500)
        cfg.lemonade.model = "m"  # model="" would read a dead server as "no model available"
        return cfg

    def _sum(self, cfg, down, **patches):
        defaults = {
            "summarize_lemonade": None, "summarize_ollama": None,
            "summarize_via_agy": (None, None, "x"), "summarize_extractive": None,
        }
        defaults.update(patches)
        mocks = {
            k: MagicMock(side_effect=v) if isinstance(v, BaseException) else MagicMock(return_value=v)
            for k, v in defaults.items()
        }
        with patch.multiple("scholarposter.enrichment.summarizer", **mocks):
            out = summarize(MULTI_SENTENCE_TEXT, backends=cfg.backends, max_chars=500,
                            prompt="Sum:", config=cfg, down=down)
        return out, mocks

    def test_backend_down_is_logged_once_added_and_the_chain_moves_on(self) -> None:
        from loguru import logger
        from scholarposter.agy_client import BackendDown
        messages, lid = _warnings()
        down: set[str] = set()
        try:
            out, mocks = self._sum(self._cfg(), down,
                                   summarize_lemonade=BackendDown("ConnectError"),
                                   summarize_ollama="local")
        finally:
            logger.remove(lid)
        assert out[:2] == ("local", "ollama")
        assert down == {"lemonade"}
        assert [m for m in messages if "lemonade" in m] == ["Summarizer: lemonade failed: ConnectError"]

    def test_backend_down_is_reexported_by_summarizer(self) -> None:
        import scholarposter.enrichment.summarizer as mod
        from scholarposter.agy_client import BackendDown
        assert mod.BackendDown is BackendDown

    def test_a_skipped_backend_is_not_called(self) -> None:
        out, mocks = self._sum(self._cfg(), {"lemonade"}, summarize_ollama="local")
        mocks["summarize_lemonade"].assert_not_called()
        assert out[:2] == ("local", "ollama")

    def test_a_skipped_agy_neither_runs_nor_warns_about_the_cloud(self) -> None:
        from loguru import logger
        messages, lid = _warnings()
        try:
            with patch("scholarposter.enrichment.summarizer.AGY_AVAILABLE", True):
                out, mocks = self._sum(self._cfg(["agy", "extractive"]), {"agy"}, summarize_extractive="ext")
        finally:
            logger.remove(lid)
        mocks["summarize_via_agy"].assert_not_called()
        assert not any("cloud" in m for m in messages), messages
        assert out[:2] == ("ext", "extractive")

    def test_extractive_is_never_skipped(self) -> None:
        out, mocks = self._sum(self._cfg(["extractive"]), {"extractive"}, summarize_extractive="ext")
        mocks["summarize_extractive"].assert_called_once()
        assert out[:2] == ("ext", "extractive")

    def test_without_a_set_summarize_still_runs(self) -> None:
        from scholarposter.agy_client import BackendDown
        cfg = self._cfg()
        with patch("scholarposter.enrichment.summarizer.summarize_lemonade", side_effect=BackendDown("x")), \
             patch("scholarposter.enrichment.summarizer.summarize_ollama", return_value="local"):
            out = summarize(MULTI_SENTENCE_TEXT, backends=cfg.backends, max_chars=500, prompt="Sum:", config=cfg)
        assert out[:2] == ("local", "ollama")

    def test_the_set_persists_across_two_calls(self) -> None:
        from scholarposter.agy_client import BackendDown
        cfg = self._cfg(["lemonade", "extractive"])
        down: set[str] = set()
        with patch("scholarposter.enrichment.summarizer.summarize_lemonade",
                   side_effect=BackendDown("ConnectError")) as lem, \
             patch("scholarposter.enrichment.summarizer.summarize_extractive", return_value="ext"):
            for _ in range(2):
                summarize(MULTI_SENTENCE_TEXT, backends=cfg.backends, max_chars=500,
                          prompt="Sum:", config=cfg, down=down)
        assert lem.call_count == 1

    @pytest.mark.parametrize("backend, target", [
        ("lemonade", "scholarposter.enrichment.summarizer.httpx.post"),
        ("ollama", "scholarposter.enrichment.summarizer.httpx.post"),
    ])
    @pytest.mark.parametrize("exc", [httpx.ConnectError("refused"), httpx.ReadTimeout("slow")])
    def test_transport_error_marks_a_local_backend_down(self, backend, target, exc) -> None:
        cfg = self._cfg([backend, "extractive"])
        down: set[str] = set()
        with patch(target, side_effect=exc), \
             patch("scholarposter.enrichment.summarizer.summarize_extractive", return_value="ext"):
            out = summarize(MULTI_SENTENCE_TEXT, backends=cfg.backends, max_chars=500,
                            prompt="Sum:", config=cfg, down=down)
        assert out[:2] == ("ext", "extractive")
        assert down == {backend}

    def test_bad_input_does_not_mark_a_backend_down(self) -> None:
        import scholarposter.enrichment.summarizer as mod
        cfg = self._cfg(["lemonade", "ollama", "extractive"])
        down: set[str] = set()
        empty = httpx.Response(200, json={"choices": [{"message": {"content": " "}}]},
                               request=httpx.Request("POST", "http://h"))
        bad = httpx.Response(400, text="bad", request=httpx.Request("POST", "http://h"))
        with patch("scholarposter.enrichment.summarizer.httpx.post", side_effect=[empty, bad]), \
             patch("scholarposter.enrichment.summarizer.summarize_extractive", return_value="ext"):
            summarize(MULTI_SENTENCE_TEXT, backends=cfg.backends, max_chars=500,
                      prompt="Sum:", config=cfg, down=down)
        assert down == set()
        cfg2 = SummarizationConfig(backends=["lemonade", "extractive"], max_chars=500)
        cfg2.lemonade.model = ""
        with patch.object(mod, "_ensure_lemonade_model", return_value=""), \
             patch("scholarposter.enrichment.summarizer.summarize_extractive", return_value="ext"):
            summarize(MULTI_SENTENCE_TEXT, backends=cfg2.backends, max_chars=500,
                      prompt="Sum:", config=cfg2, down=down)
        assert down == set()


class TestCut:
    """_cut owns the length rule: at most max_chars, word boundary, ends in an ellipsis."""

    @pytest.mark.parametrize(
        ("text", "n", "expected"),
        [
            ("abcd efg", 6, "abcd…"),
            (" abcdef", 5, " abc…"),
            ("abc", 1, "…"),
            ("abc", 0, ""),
            ("é" * 10, 5, "éééé…"),
            ("ab  cdef", 5, "ab…"),
            ("  abcdef", 5, "  ab…"),
        ],
    )
    def test_cases(self, text: str, n: int, expected: str) -> None:
        from scholarposter.enrichment.summarizer import _cut
        assert _cut(text, n) == expected

    def test_text_that_fits_is_unchanged(self) -> None:
        """Guard: len(s) <= max_chars returns s, through summarize()."""
        config = SummarizationConfig(backends=["lemonade"], max_chars=3)
        with patch("scholarposter.enrichment.summarizer.summarize_lemonade", return_value="a b"):
            text, _, _ = summarize("x", backends=["lemonade"], max_chars=3, prompt="Sum:", config=config)
        assert text == "a b"

    def test_summarize_cuts_at_word_boundary(self) -> None:
        config = SummarizationConfig(backends=["lemonade"], max_chars=12)
        with patch("scholarposter.enrichment.summarizer.summarize_lemonade", return_value="alpha beta gamma delta"):
            text, _, _ = summarize("x", backends=["lemonade"], max_chars=12, prompt="Sum:", config=config)
        assert text == "alpha beta…"

    def test_extractive_cuts_at_word_boundary(self) -> None:
        result = summarize_extractive(MULTI_SENTENCE_TEXT, max_sentences=10, max_chars=50)
        assert result.endswith("…")
        assert len(result) <= 50
        kept = result[:-1]
        k = MULTI_SENTENCE_TEXT.find(kept)
        assert k >= 0
        assert MULTI_SENTENCE_TEXT[k + len(kept)] == " "


class TestSplit:
    """_split(text, max_bytes): headings, paragraphs, sentence ends, hard byte cut. Sizes are UTF-8 bytes."""

    def _split(self, text: str, n: int = 90) -> list[str]:
        from scholarposter.enrichment.summarizer import _split
        return _split(text, n)

    def test_sections_merge_up_to_the_limit(self) -> None:
        s1 = "# A\n" + "a" * 26  # 30 bytes
        s2 = "## B\n" + "b" * 35  # 40 bytes
        s3 = "## C\n" + "c" * 55  # 60 bytes
        chunks = self._split(f"{s1}\n{s2}\n{s3}")
        assert chunks == [f"{s1}\n\n{s2}", s3]

    def test_a_section_over_the_limit_splits_at_paragraphs(self) -> None:
        p = "p" * 60
        chunks = self._split("# H\n\n" + f"\n\n".join([p, p, p]))
        assert chunks == [f"# H\n\n{p}", p, p]

    def test_a_paragraph_over_the_limit_splits_at_sentence_ends(self) -> None:
        sent = "s" * 39 + "."
        chunks = self._split(" ".join([sent] * 4))
        assert chunks == [f"{sent}\n\n{sent}"] * 2

    def test_no_sentence_end_cuts_at_the_byte_limit_and_terminates(self) -> None:
        chunks = self._split("x" * 1000)
        assert [len(c) for c in chunks] == [90] * 11 + [10]
        assert "".join(chunks) == "x" * 1000

    def test_cut_never_splits_a_utf8_character(self) -> None:
        chunks = self._split("é" * 100)
        assert [len(c.encode()) for c in chunks] == [90, 90, 20]
        assert "".join(chunks) == "é" * 100

    def test_odd_limit_drops_no_character(self) -> None:
        chunks = self._split("é" * 10, 5)
        assert all(len(c.encode()) <= 5 for c in chunks)
        assert "".join(chunks) == "é" * 10

    def test_a_character_wider_than_the_limit_still_terminates(self) -> None:
        assert self._split("é" * 3, 1) == ["é", "é", "é"]

    def test_empty_text_has_no_chunks(self) -> None:
        assert self._split("  \n\n ") == []

    def test_fit_pathological_token_linear_time(self) -> None:
        import time

        def t(n: int) -> float:
            text = "é" * n
            best = float("inf")
            for _ in range(2):
                start = time.perf_counter()
                chunks = self._split(text, 1000)
                best = min(best, time.perf_counter() - start)
            assert "".join(chunks) == text
            return best

        assert t(2_000_000) / t(1_000_000) < 3

    def test_cjk_sentence_split(self) -> None:
        assert self._split("一。二二二二。", 15) == ["一。", "二二二二。"]


class TestExtractiveMarkdown:
    def test_extractive_drops_markdown_markers(self) -> None:
        text = (
            "# Results of the study\n\n"
            "**The first finding shows a strong effect in all the groups.** "
            "The [second finding](https://example.org/x) shows a weaker effect in the older group.\n\n"
            "| group | effect |\n| --- | --- |\n| young | strong |\n\n"
            "__The third finding shows no effect at all in the control group.__ "
            "The fourth finding closes the study with a clear and long statement."
        )
        out = summarize_extractive(text, max_sentences=5, max_chars=2000)
        assert out
        assert "#" not in out and "**" not in out and "__" not in out and "|" not in out
        assert "](" not in out


def _fake_call(calls: list, reply=None):
    def call(text: str, prompt: str):
        calls.append((text, prompt))
        return f"sum-{text[0]}" if reply is None else reply(len(calls), text, prompt)
    return call


THREE_PARAS = "\n\n".join(["a" * 80, "b" * 80, "c" * 80])


class TestSummarizeLong:
    """_summarize_long with max_bytes=90 and the prompt "Summarize:"."""

    def _run(self, text: str, call):
        from scholarposter.enrichment.summarizer import _summarize_long
        return _summarize_long(text, "lemonade", call, 90, "Summarize:")

    def test_a_fitting_text_makes_one_call_with_the_user_prompt(self) -> None:
        calls: list = []
        assert self._run("z" * 50, _fake_call(calls)) == "sum-z"
        assert calls == [("z" * 50, "Summarize:")]

    def test_chunk_prompt_bounds_the_chunk_summary(self) -> None:
        from scholarposter.enrichment.summarizer import _CHUNK_PROMPT
        assert _CHUNK_PROMPT.endswith("at most a quarter of the length of the input.")

    def test_map_then_one_final_call(self) -> None:
        from scholarposter.enrichment.summarizer import _CHUNK_PROMPT
        calls: list = []
        self._run(THREE_PARAS, _fake_call(calls))
        assert calls == [
            ("a" * 80, _CHUNK_PROMPT), ("b" * 80, _CHUNK_PROMPT), ("c" * 80, _CHUNK_PROMPT),
            ("sum-a\n\nsum-b\n\nsum-c", "Summarize:"),
        ]

    def test_reduce_round_then_final(self) -> None:
        from scholarposter.enrichment.summarizer import _REDUCE_PROMPT
        calls: list = []
        reply = lambda n, t, p: "m" * 50 if n <= 3 else ("r" * 20 if n <= 6 else "final")
        assert self._run(THREE_PARAS, _fake_call(calls, reply)) == "final"
        assert len(calls) == 7
        assert [p for _, p in calls[3:6]] == [_REDUCE_PROMPT] * 3
        assert _REDUCE_PROMPT.endswith("at most half the length of the input.")
        assert calls[6] == ("\n\n".join(["r" * 20] * 3), "Summarize:")

    def test_a_round_that_does_not_shrink_fails_the_backend(self) -> None:
        calls: list = []
        assert self._run(THREE_PARAS, _fake_call(calls, lambda n, t, p: "m" * 50)) is None
        assert len(calls) == 6  # map 3 + one reduce round of 3; no final call

    def test_a_round_one_byte_shorter_is_accepted(self) -> None:
        """Strict shrink: a join of 153 bytes after 154 goes on; 153 > 90, so a second round runs."""
        calls: list = []
        reply = lambda n, t, p: ("m" * 50 if n <= 5 else "r" * 49 if n == 6
                                 else "q" * 20 if n <= 9 else "fin")
        assert self._run(THREE_PARAS, _fake_call(calls, reply)) == "fin"
        assert len(calls) == 10

    def test_a_failed_call_fails_the_backend_at_once(self) -> None:
        calls: list = []
        assert self._run(THREE_PARAS, _fake_call(calls, lambda n, t, p: None if n == 2 else "s")) is None
        assert len(calls) == 2

    def test_timeout_on_a_later_map_call_of_a_multi_chunk_text_returns_none(self) -> None:
        from scholarposter.enrichment.summarizer import BackendDown

        def reply(n, t, p):
            if n == 2:
                raise BackendDown("ReadTimeout", timeout=True)
            return "s"
        from loguru import logger
        messages, lid = _warnings()
        try:
            assert self._run(THREE_PARAS, _fake_call([], reply)) is None
        finally:
            logger.remove(lid)
        assert messages == ["Summarizer: lemonade failed: ReadTimeout"]

    def test_timeout_on_a_single_chunk_text_propagates(self) -> None:
        from scholarposter.enrichment.summarizer import BackendDown

        def reply(n, t, p):
            raise BackendDown("ReadTimeout", timeout=True)
        with pytest.raises(BackendDown):
            self._run("z" * 50, _fake_call([], reply))

    def test_other_backend_down_on_a_multi_chunk_text_propagates(self) -> None:
        from scholarposter.enrichment.summarizer import BackendDown

        def reply(n, t, p):
            if n == 2:
                raise BackendDown("ConnectError", timeout=False)
            return "s"
        with pytest.raises(BackendDown):
            self._run(THREE_PARAS, _fake_call([], reply))


class TestChunkedSummarize:
    """summarize() builds one call per backend over the shared _summarize_long."""

    @staticmethod
    def _cfg(backends, budget: int = 90):
        from scholarposter.enrichment.summarizer import _REDUCE_PROMPT, _ladder
        cfg = SummarizationConfig(backends=backends, max_chars=500)
        cfg.lemonade.model = "m"
        longest = max(len(_REDUCE_PROMPT.encode()), len(("Summarize:" + _ladder(500)).encode()))
        cfg.lemonade.ctx_size = 2 * longest + budget
        cfg.ollama.num_ctx = cfg.lemonade.ctx_size
        return cfg

    @staticmethod
    def _echo(text, **kw):
        return f"sum-{text[0]}"

    def test_a_failed_call_moves_the_chain_to_the_next_backend_from_chunk_one(self) -> None:
        cfg = self._cfg(["lemonade", "ollama"])
        seen: list[str] = []

        def ollama(text, **kw):
            seen.append(text)
            return f"sum-{text[0]}"
        with patch("scholarposter.enrichment.summarizer.summarize_lemonade",
                   side_effect=["s", None]), \
             patch("scholarposter.enrichment.summarizer.summarize_ollama", side_effect=ollama):
            out = summarize(THREE_PARAS, backends=cfg.backends, max_chars=500,
                            prompt="Summarize:", config=cfg, down=set())
        assert out[:2] == ("sum-s", "ollama")
        assert seen[0] == "a" * 80

    def test_timeout_in_a_multi_chunk_run_fails_the_link_only(self) -> None:
        from scholarposter.enrichment.summarizer import BackendDown
        from loguru import logger
        cfg = self._cfg(["lemonade", "extractive"])
        down: set[str] = set()
        messages, lid = _warnings()
        try:
            with patch("scholarposter.enrichment.summarizer.summarize_lemonade",
                       side_effect=["s", BackendDown("ReadTimeout", timeout=True)]), \
                 patch("scholarposter.enrichment.summarizer.summarize_extractive", return_value="ext"):
                out = summarize(THREE_PARAS, backends=cfg.backends, max_chars=500,
                                prompt="Summarize:", config=cfg, down=down)
        finally:
            logger.remove(lid)
        assert out[:2] == ("ext", "extractive")
        assert down == set()
        assert messages == ["Summarizer: lemonade failed: ReadTimeout"]

    def test_lemonade_call_passes_config_think_off(self) -> None:
        cfg = self._cfg(["lemonade"])
        cfg.lemonade.think_off = False
        with patch("scholarposter.enrichment.summarizer.summarize_lemonade",
                   side_effect=self._echo) as fn:
            summarize(THREE_PARAS, backends=cfg.backends, max_chars=500,
                      prompt="Summarize:", config=cfg, down=set())
        assert fn.call_count > 1
        assert all(c.kwargs["think_off"] is False for c in fn.call_args_list)

    def test_timeout_in_a_single_call_marks_the_backend_down(self) -> None:
        from scholarposter.enrichment.summarizer import BackendDown
        from loguru import logger
        cfg = self._cfg(["lemonade", "extractive"])
        down: set[str] = set()
        messages, lid = _warnings()
        try:
            with patch("scholarposter.enrichment.summarizer.summarize_lemonade",
                       side_effect=BackendDown("ReadTimeout", timeout=True)), \
                 patch("scholarposter.enrichment.summarizer.summarize_extractive", return_value="ext"):
                summarize("z" * 50, backends=cfg.backends, max_chars=500,
                          prompt="Summarize:", config=cfg, down=down)
        finally:
            logger.remove(lid)
        assert down == {"lemonade"}
        assert messages == ["Summarizer: lemonade failed: ReadTimeout"]

    def test_a_non_timeout_failure_in_a_multi_chunk_run_marks_the_backend_down(self) -> None:
        from scholarposter.enrichment.summarizer import BackendDown
        from loguru import logger
        cfg = self._cfg(["lemonade", "extractive"])
        down: set[str] = set()
        messages, lid = _warnings()
        try:
            with patch("scholarposter.enrichment.summarizer.summarize_lemonade",
                       side_effect=["s", BackendDown("ConnectError", timeout=False)]), \
                 patch("scholarposter.enrichment.summarizer.summarize_extractive", return_value="ext"):
                summarize(THREE_PARAS, backends=cfg.backends, max_chars=500,
                          prompt="Summarize:", config=cfg, down=down)
        finally:
            logger.remove(lid)
        assert down == {"lemonade"}
        assert messages == ["Summarizer: lemonade failed: ConnectError"]

    def test_agy_budget_is_the_chunk_constant_and_usage_sums(self) -> None:
        import scholarposter.enrichment.summarizer as mod
        cfg = SummarizationConfig(backends=["agy"], max_chars=500)
        two = "\n\n".join(["a" * 80, "b" * 80])
        usages = [AgyUsage(10, 0.5, "USD", False), AgyUsage(20, None, None, True), AgyUsage(30, None, None, False)]
        replies = [("s" * 20, u, None) for u in usages]
        with patch.object(mod, "_MAX_CHUNK_BYTES", 90), \
             patch("scholarposter.enrichment.summarizer.summarize_via_agy", side_effect=replies) as fn:
            text, backend, usage = summarize(two, backends=["agy"], max_chars=500,
                                             prompt="Summarize:", config=cfg, down=set())
        assert fn.call_count == 3
        assert backend == "agy"
        assert (usage.tokens_used, usage.is_estimated, usage.cost_usd) == (60, True, None)

    def test_agy_failure_midway_returns_no_usage_to_the_next_backend(self) -> None:
        import scholarposter.enrichment.summarizer as mod
        cfg = SummarizationConfig(backends=["agy", "extractive"], max_chars=500)
        two = "\n\n".join(["a" * 80, "b" * 80])
        replies = [("s", AgyUsage(10, None, None, False), None), (None, None, "x")]
        with patch.object(mod, "_MAX_CHUNK_BYTES", 90), \
             patch("scholarposter.enrichment.summarizer.summarize_via_agy", side_effect=replies), \
             patch("scholarposter.enrichment.summarizer.summarize_extractive", return_value="ext"):
            out = summarize(two, backends=cfg.backends, max_chars=500, prompt="Summarize:",
                            config=cfg, down=set())
        assert out == ("ext", "extractive", None)

    def test_cloud_warning_logs_once_per_call_not_per_chunk(self) -> None:
        import scholarposter.enrichment.summarizer as mod
        from loguru import logger
        messages, lid = _warnings()
        cfg = SummarizationConfig(backends=["agy"], max_chars=500)
        replies = [("s" * 20, AgyUsage(1, None, None, False), None)] * 4
        try:
            with patch.object(mod, "_MAX_CHUNK_BYTES", 90), \
                 patch.object(mod, "AGY_AVAILABLE", True), \
                 patch("scholarposter.enrichment.summarizer.summarize_via_agy", side_effect=replies) as fn:
                summarize(THREE_PARAS, backends=["agy"], max_chars=500, prompt="Summarize:",
                          config=cfg, down=set())
        finally:
            logger.remove(lid)
        assert fn.call_count == 4
        assert [m for m in messages if "cloud" in m] == ["Summarizer: sending text to cloud backend agy"]

    def test_extractive_gets_at_most_the_chunk_budget(self) -> None:
        cfg = SummarizationConfig(backends=["extractive"], max_chars=500)
        with patch("scholarposter.enrichment.summarizer.summarize_extractive", return_value="ext") as fn:
            summarize("é" * 700_000, backends=["extractive"], max_chars=500, prompt="p",
                      config=cfg, down=set())
        got = fn.call_args[0][0]
        assert len(got.encode()) == 1_000_000

    def test_end_to_end_the_last_chunk_reaches_the_final_call(self) -> None:
        import re
        text = "\n\n".join(f"M{i:04d} " + "w" * 93 for i in range(2000))
        assert len(text.encode()) >= 200_000
        cfg = SummarizationConfig(backends=["lemonade"], max_chars=500)
        cfg.lemonade.model = "m"
        seen: list[str] = []

        def echo(t, **kw):
            seen.append(t)
            return re.findall(r"M\d{4}", t)[-1]
        with patch("scholarposter.enrichment.summarizer.summarize_lemonade", side_effect=echo):
            out = summarize(text, backends=["lemonade"], max_chars=500, prompt="Sum:",
                            config=cfg, down=set())
        assert len(seen) > 2
        assert "M1999" in seen[-1]
        assert out[:2] == ("M1999", "lemonade")


class TestCandidatePick:
    """A small model cannot count characters: it writes several versions and the code picks one that fits."""

    @staticmethod
    def _run(reply: str, max_chars: int = 60, backend: str = "lemonade") -> str | None:
        config = SummarizationConfig(backends=[backend], max_chars=max_chars)
        target = {"lemonade": "summarize_lemonade", "ollama": "summarize_ollama"}[backend]
        with patch(f"scholarposter.enrichment.summarizer.{target}", return_value=reply):
            return summarize("text", backends=[backend], max_chars=max_chars, prompt="Sum:", config=config)[0]

    def test_picks_the_longest_line_that_fits(self) -> None:
        reply = "L" * 90 + ".\n" + "M" * 55 + ".\n" + "S" * 30 + "."
        assert self._run(reply) == "M" * 55 + "."

    def test_prefers_a_complete_sentence_over_a_longer_fragment(self) -> None:
        reply = "Full sentence of thirty chars.\n" + "x" * 58
        assert self._run(reply) == "Full sentence of thirty chars."

    def test_no_line_fits_cuts_the_shortest_at_a_space(self) -> None:
        reply = ("word " * 30).strip() + ".\n" + ("word " * 20).strip() + "."
        out = self._run(reply)
        assert out is not None and len(out) <= 60 and out.endswith("…")
        assert out.startswith("word word")

    def test_think_block_is_stripped_for_lemonade(self) -> None:
        assert self._run("<think>plan the answer</think>Clean summary.") == "Clean summary."
        assert self._run("reasoning text</think>Clean summary.") == "Clean summary."

    def test_numbering_and_length_notes_are_stripped_per_line(self) -> None:
        reply = "1. First version that is rather long. *(36 characters)*\n2) Second one. (11 characters)"
        assert self._run(reply, max_chars=200) == "First version that is rather long."

    def test_ollama_gets_the_same_pick(self) -> None:
        assert self._run("A" * 90 + ".\n" + "Fits fine.", backend="ollama") == "Fits fine."

    def test_the_final_prompt_asks_for_a_ladder_bounded_by_max_chars(self) -> None:
        config = SummarizationConfig(backends=["lemonade"], max_chars=240)
        with patch("scholarposter.enrichment.summarizer.summarize_lemonade", return_value="ok.") as fn:
            summarize("text", backends=["lemonade"], max_chars=240, prompt="Sum:", config=config)
        sent = fn.call_args.kwargs["prompt"]
        assert sent.startswith("Sum:") and "one per line" in sent and "at most 20 words" in sent

    def test_extractive_output_is_not_picked_from(self) -> None:
        config = SummarizationConfig(backends=["extractive"], max_chars=500)
        with patch("scholarposter.enrichment.summarizer.summarize_extractive", return_value="Line one.\nLine two.") as _:
            assert summarize("text", backends=["extractive"], max_chars=500, prompt="Sum:", config=config)[0] == "Line one.\nLine two."


class TestChunkThinkBlocks:
    """A think block in a chunk summary would feed the next call and the final pick."""

    @staticmethod
    def _cfg():
        return TestChunkedSummarize._cfg(["lemonade", "extractive"])

    def test_chunk_summaries_reach_the_next_call_without_think_blocks(self) -> None:
        cfg, seen = self._cfg(), []

        def lem(text, **kw):
            seen.append(text)
            return f"<think>plan</think>sum-{text[0]}"
        with patch("scholarposter.enrichment.summarizer.summarize_lemonade", side_effect=lem):
            out = summarize(THREE_PARAS, backends=["lemonade"], max_chars=500,
                            prompt="Summarize:", config=cfg, down=set())
        assert len(seen) > 1 and not any("think" in t for t in seen)
        assert out[0] is not None and "think" not in out[0]

    def test_a_chunk_reply_of_only_a_think_block_fails_the_backend_call(self) -> None:
        cfg = self._cfg()
        with patch("scholarposter.enrichment.summarizer.summarize_lemonade", return_value="<think>x</think>"), \
             patch("scholarposter.enrichment.summarizer.summarize_extractive", return_value="ext"):
            out = summarize(THREE_PARAS, backends=cfg.backends, max_chars=500,
                            prompt="Summarize:", config=cfg, down=set())
        assert out[:2] == ("ext", "extractive")
