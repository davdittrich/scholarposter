"""Tests for scholarposter.agy_client (agy subprocess backend)."""
from __future__ import annotations

from unittest.mock import patch, MagicMock
import subprocess


class TestPublicApi:
    def test_summarize_via_agy_importable(self):
        from scholarposter.agy_client import summarize_via_agy
        assert callable(summarize_via_agy)

    def test_agy_available_importable(self):
        from scholarposter.agy_client import AGY_AVAILABLE
        assert isinstance(AGY_AVAILABLE, bool)

    def test_acp_available_removed(self):
        import scholarposter.agy_client as m
        assert not hasattr(m, "ACP_AVAILABLE")

    def test_agy_usage_importable(self):
        from scholarposter.agy_client import AgyUsage
        u = AgyUsage(tokens_used=10, cost_usd=None, cost_currency=None)
        assert u.tokens_used == 10
        assert u.is_estimated is True


class TestSummarizeViaAgy:
    def test_returns_text_and_usage_on_success(self):
        from scholarposter.agy_client import summarize_via_agy, AgyUsage
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = "summary text"
        mock_result.stderr = ""
        with patch("scholarposter.agy_client.AGY_AVAILABLE", True), \
             patch("subprocess.run", return_value=mock_result):
            text, usage, _ = summarize_via_agy("input", "summarize this", timeout=30)
        assert text == "summary text"
        assert isinstance(usage, AgyUsage)
        assert usage.tokens_used > 0
        assert usage.is_estimated is True

    def test_returns_none_when_agy_unavailable(self):
        from scholarposter.agy_client import summarize_via_agy
        with patch("scholarposter.agy_client.AGY_AVAILABLE", False):
            text, usage, _ = summarize_via_agy("input", "prompt", timeout=30)
        assert text is None
        assert usage is None

    def test_returns_none_on_nonzero_exit(self):
        from scholarposter.agy_client import summarize_via_agy
        mock_result = MagicMock()
        mock_result.returncode = 1
        mock_result.stdout = ""
        mock_result.stderr = "error"
        with patch("scholarposter.agy_client.AGY_AVAILABLE", True), \
             patch("subprocess.run", return_value=mock_result):
            text, usage, _ = summarize_via_agy("input", "prompt", timeout=30)
        assert text is None
        assert usage is None

    def test_returns_none_on_timeout(self):
        from scholarposter.agy_client import summarize_via_agy
        with patch("scholarposter.agy_client.AGY_AVAILABLE", True), \
             patch("subprocess.run", side_effect=subprocess.TimeoutExpired("agy", 30)):
            text, usage, _ = summarize_via_agy("input", "prompt", timeout=30)
        assert text is None
        assert usage is None

    def test_passes_model_flag_when_set(self):
        from scholarposter.agy_client import summarize_via_agy
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = "result"
        mock_result.stderr = ""
        with patch("scholarposter.agy_client.AGY_AVAILABLE", True), \
             patch("subprocess.run", return_value=mock_result) as mock_run:
            summarize_via_agy("input", "prompt", model="gemini-2.5-flash", timeout=30)
        cmd = mock_run.call_args[0][0]
        assert "--model" in cmd
        assert "gemini-2.5-flash" in cmd

    def test_runs_sandboxed_with_cwd_in_add_dir(self):
        from scholarposter.agy_client import summarize_via_agy
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = "result"
        mock_result.stderr = ""
        with patch("scholarposter.agy_client.AGY_AVAILABLE", True), \
             patch("subprocess.run", return_value=mock_result) as mock_run:
            summarize_via_agy("input", "prompt", timeout=30)
        cmd = mock_run.call_args[0][0]
        add_dir = cmd[cmd.index("--add-dir") + 1]
        assert mock_run.call_args.kwargs["cwd"] == add_dir
        assert "--sandbox" in cmd
        assert cmd[cmd.index("--mode") + 1] == "plan"


class TestLengthNote:
    """agy sometimes appends a length note such as '*(152 characters)*'."""

    @staticmethod
    def _run(stdout: str):
        from scholarposter.agy_client import summarize_via_agy
        mock_result = MagicMock(returncode=0, stdout=stdout, stderr="")
        with patch("scholarposter.agy_client.AGY_AVAILABLE", True), \
             patch("subprocess.run", return_value=mock_result):
            return summarize_via_agy("input", "prompt", timeout=30)[0]

    def test_strips_asterisk_note_after_blank_line(self):
        assert self._run("Summary.\n\n*(152 characters)*") == "Summary."

    def test_strips_inline_note(self):
        assert self._run("Summary. (148 characters)") == "Summary."

    def test_keeps_normal_text_and_parentheses(self):
        assert self._run("It trains faster (see Table 2).") == "It trains faster (see Table 2)."

    def test_note_only_output_is_none(self):
        assert self._run("*(150 characters)*") is None


class TestFailureReason:
    """summarize_via_agy returns why it failed and never logs: summarize() owns the log."""

    @staticmethod
    def _run(*, available=True, run=None):
        from loguru import logger
        from scholarposter.agy_client import summarize_via_agy
        messages = []
        lid = logger.add(lambda m: messages.append(m.record["message"]), level="WARNING")
        try:
            with patch("scholarposter.agy_client.AGY_AVAILABLE", available), \
                 patch("subprocess.run", **(run or {})):
                text, usage, reason = summarize_via_agy("input", "prompt", timeout=30)
        finally:
            logger.remove(lid)
        assert (text, usage) == (None, None)
        assert messages == []
        return reason

    def test_not_installed(self):
        assert self._run(available=False) == "CLI not found on PATH"

    def test_file_not_found_has_the_same_reason(self):
        assert self._run(run={"side_effect": FileNotFoundError()}) == "CLI not found on PATH"

    def test_timeout(self):
        assert self._run(run={"side_effect": subprocess.TimeoutExpired("agy", 30)}) == "timed out after 30s"

    def test_generic_error_names_the_class_only(self):
        assert self._run(run={"side_effect": RuntimeError("secret prompt text")}) == "RuntimeError"

    def test_nonzero_exit(self):
        r = MagicMock(returncode=2, stdout="", stderr="bad flag")
        assert self._run(run={"return_value": r}) == "exited 2: bad flag"

    def test_empty_output(self):
        r = MagicMock(returncode=0, stdout="*(150 characters)*", stderr="")
        assert self._run(run={"return_value": r}) == "empty content"

    def test_success_has_no_reason(self):
        from scholarposter.agy_client import summarize_via_agy
        r = MagicMock(returncode=0, stdout="ok", stderr="")
        with patch("scholarposter.agy_client.AGY_AVAILABLE", True), patch("subprocess.run", return_value=r):
            assert summarize_via_agy("input", "prompt", timeout=30)[2] is None
