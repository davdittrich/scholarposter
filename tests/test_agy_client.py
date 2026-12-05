"""Tests for scholarposter.agy_client (agy subprocess backend)."""
from __future__ import annotations

import json
import subprocess
from unittest.mock import patch, MagicMock

import pytest


def stream(response="ok\n", status="SUCCESS", usage="default"):
    """NDJSON stdout of one agy call: init event, step_update, then the result event."""
    if usage == "default":
        usage = {"total_tokens": 3230}
    result = {"status": status, "response": response}
    if usage is not None:
        result["usage"] = usage
    events = [{"event": "init", "session": "s1"}, {"event": "step_update", "step": 1},
              {"event": "result", "result": result}]
    return "\n".join(json.dumps(e) for e in events) + "\n"


def ok(stdout=None):
    return MagicMock(returncode=0, stdout=stream() if stdout is None else stdout, stderr="")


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



class TestBackendDown:
    def test_carries_reason_and_timeout_flag(self):
        from scholarposter.agy_client import BackendDown
        e = BackendDown("ConnectError")
        assert (e.reason, e.timeout, str(e)) == ("ConnectError", False, "ConnectError")
        assert BackendDown("x", timeout=True).timeout is True


class TestSummarizeViaAgy:
    def test_returns_text_and_real_usage_from_the_result_event(self):
        from scholarposter.agy_client import summarize_via_agy, AgyUsage
        with patch("scholarposter.agy_client.AGY_AVAILABLE", True), \
             patch("subprocess.run", return_value=ok()):
            text, usage, reason = summarize_via_agy("input", "summarize this", timeout=30)
        assert text == "ok"
        assert isinstance(usage, AgyUsage)
        assert usage.tokens_used == 3230
        assert usage.is_estimated is False
        assert reason is None

    def test_missing_usage_keeps_the_estimate(self):
        from scholarposter.agy_client import summarize_via_agy
        with patch("scholarposter.agy_client.AGY_AVAILABLE", True), \
             patch("subprocess.run", return_value=ok(stream(response="summary text", usage=None))):
            text, usage, _ = summarize_via_agy("input", "summarize this", timeout=30)
        assert text == "summary text"
        assert usage.tokens_used == (len("summarize this\n\ninput") + len("summary text")) // 4
        assert usage.is_estimated is True

    def test_usage_without_total_tokens_keeps_the_estimate(self):
        from scholarposter.agy_client import summarize_via_agy
        with patch("scholarposter.agy_client.AGY_AVAILABLE", True), \
             patch("subprocess.run", return_value=ok(stream(usage={"input_tokens": 5}))):
            _, usage, _ = summarize_via_agy("input", "prompt", timeout=30)
        assert usage.is_estimated is True

    def test_malformed_usage_keeps_the_estimate_and_the_text(self):
        from scholarposter.agy_client import summarize_via_agy
        with patch("scholarposter.agy_client.AGY_AVAILABLE", True), \
             patch("subprocess.run", return_value=ok(stream(usage=5))):
            text, usage, reason = summarize_via_agy("input", "prompt", timeout=30)
        assert (text, reason) == ("ok", None)
        assert usage.is_estimated is True

    def test_last_result_event_wins_and_non_json_lines_are_skipped(self):
        from scholarposter.agy_client import summarize_via_agy
        first = json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "old"}})
        out = "banner, not json\n" + first + "\n" + stream(response="new")
        with patch("scholarposter.agy_client.AGY_AVAILABLE", True), \
             patch("subprocess.run", return_value=ok(out)):
            assert summarize_via_agy("input", "prompt", timeout=30)[0] == "new"

    def test_status_other_than_success_is_a_failure(self):
        from scholarposter.agy_client import summarize_via_agy
        with patch("scholarposter.agy_client.AGY_AVAILABLE", True), \
             patch("subprocess.run", return_value=ok(stream(response="partial", status="ERROR"))):
            text, usage, reason = summarize_via_agy("input", "prompt", timeout=30)
        assert (text, usage) == (None, None)
        assert reason == "status ERROR"

    def test_empty_response_is_a_failure(self):
        from scholarposter.agy_client import summarize_via_agy
        with patch("scholarposter.agy_client.AGY_AVAILABLE", True), \
             patch("subprocess.run", return_value=ok(stream(response="  \n"))):
            assert summarize_via_agy("input", "prompt", timeout=30) == (None, None, "empty content")

    def test_stream_without_a_result_event_is_a_failure(self):
        from scholarposter.agy_client import summarize_via_agy
        out = json.dumps({"event": "init"}) + "\n"
        with patch("scholarposter.agy_client.AGY_AVAILABLE", True), \
             patch("subprocess.run", return_value=ok(out)):
            assert summarize_via_agy("input", "prompt", timeout=30) == (None, None, "no result event")

    def test_missing_cli_raises_backend_down(self):
        from scholarposter.agy_client import summarize_via_agy, BackendDown
        with patch("scholarposter.agy_client.AGY_AVAILABLE", False):
            with pytest.raises(BackendDown) as ei:
                summarize_via_agy("input", "prompt", timeout=30)
        assert ei.value.timeout is False

    def test_returns_none_on_nonzero_exit(self):
        from scholarposter.agy_client import summarize_via_agy
        mock_result = MagicMock(returncode=1, stdout="", stderr="error")
        with patch("scholarposter.agy_client.AGY_AVAILABLE", True), \
             patch("subprocess.run", return_value=mock_result):
            text, usage, _ = summarize_via_agy("input", "prompt", timeout=30)
        assert text is None
        assert usage is None

    def test_timeout_raises_backend_down_with_timeout_flag(self):
        from scholarposter.agy_client import summarize_via_agy, BackendDown
        with patch("scholarposter.agy_client.AGY_AVAILABLE", True), \
             patch("subprocess.run", side_effect=subprocess.TimeoutExpired("agy", 30)):
            with pytest.raises(BackendDown) as ei:
                summarize_via_agy("input", "prompt", timeout=30)
        assert ei.value.timeout is True

    def test_passes_model_flag_when_set(self):
        from scholarposter.agy_client import summarize_via_agy
        with patch("scholarposter.agy_client.AGY_AVAILABLE", True), \
             patch("subprocess.run", return_value=ok()) as mock_run:
            summarize_via_agy("input", "prompt", model="gemini-2.5-flash", timeout=30)
        cmd = mock_run.call_args[0][0]
        assert cmd[cmd.index("--model") + 1] == "gemini-2.5-flash"

    def test_runs_sandboxed_with_cwd_in_add_dir(self):
        from scholarposter.agy_client import summarize_via_agy
        with patch("scholarposter.agy_client.AGY_AVAILABLE", True), \
             patch("subprocess.run", return_value=ok()) as mock_run:
            summarize_via_agy("input", "prompt", timeout=30)
        cmd = mock_run.call_args[0][0]
        add_dir = cmd[cmd.index("--add-dir") + 1]
        assert mock_run.call_args.kwargs["cwd"] == add_dir
        assert "--sandbox" in cmd
        assert cmd[cmd.index("--mode") + 1] == "plan"

    def test_prompt_and_text_go_to_stdin_as_one_stream_json_line(self):
        from scholarposter.agy_client import summarize_via_agy
        text = "SECRETPAPERTOKEN line one\nline two"
        with patch("scholarposter.agy_client.AGY_AVAILABLE", True), \
             patch("subprocess.run", return_value=ok()) as mock_run:
            summarize_via_agy(text, "the prompt", timeout=30)
        cmd = mock_run.call_args[0][0]
        line = mock_run.call_args.kwargs["input"]
        assert json.loads(line) == {"event": "user", "message": {"content": f"the prompt\n\n{text}"}}
        assert "\n" not in line
        assert cmd[cmd.index("--print") + 1] == ""
        assert cmd[cmd.index("--input-format") + 1] == "stream-json"
        assert cmd[cmd.index("--output-format") + 1] == "stream-json"
        assert not any("SECRETPAPERTOKEN" in a or "the prompt" in a for a in cmd)


class TestAgyEnv:
    """agy is a cloud agent: the child gets an allowlisted environment, never secrets."""

    def test_agy_env_excludes_secrets(self, monkeypatch):
        from scholarposter.agy_client import summarize_via_agy
        for k, v in {"BLUESKY_PASSWORD": "pw", "LINKEDIN_ACCESS_TOKEN": "tok",
                     "HOME": "/home/x", "PATH": "/usr/bin", "LC_ALL": "C",
                     "XDG_CONFIG_HOME": "/home/x/.config", "GEMINI_API_KEY": "g",
                     "HTTPS_PROXY": "http://p:1"}.items():
            monkeypatch.setenv(k, v)
        with patch("scholarposter.agy_client.AGY_AVAILABLE", True), \
             patch("subprocess.run", return_value=ok()) as mock_run:
            summarize_via_agy("input", "prompt", timeout=30)
        env = mock_run.call_args.kwargs["env"]
        assert "BLUESKY_PASSWORD" not in env and "LINKEDIN_ACCESS_TOKEN" not in env
        assert env["PATH"] == "/usr/bin" and env["HOME"] == "/home/x"
        assert {k: env[k] for k in ("LC_ALL", "XDG_CONFIG_HOME", "GEMINI_API_KEY", "HTTPS_PROXY")} == {
            "LC_ALL": "C", "XDG_CONFIG_HOME": "/home/x/.config", "GEMINI_API_KEY": "g",
            "HTTPS_PROXY": "http://p:1"}


class TestLengthNote:
    """agy sometimes appends a length note such as '*(152 characters)*'."""

    @staticmethod
    def _run(response: str):
        from scholarposter.agy_client import summarize_via_agy
        with patch("scholarposter.agy_client.AGY_AVAILABLE", True), \
             patch("subprocess.run", return_value=ok(stream(response=response))):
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
    def _call(*, available=True, run=None):
        """Run the call with a loguru sink. Returns (result or BackendDown, messages)."""
        from loguru import logger
        from scholarposter.agy_client import summarize_via_agy, BackendDown
        messages = []
        lid = logger.add(lambda m: messages.append(m.record["message"]), level="WARNING")
        try:
            with patch("scholarposter.agy_client.AGY_AVAILABLE", available), \
                 patch("subprocess.run", **(run or {})):
                try:
                    out = summarize_via_agy("input", "prompt", timeout=30)
                except BackendDown as e:
                    out = e
        finally:
            logger.remove(lid)
        assert messages == []
        return out

    @classmethod
    def _run(cls, **kw):
        text, usage, reason = cls._call(**kw)
        assert (text, usage) == (None, None)
        return reason

    def test_not_installed(self):
        assert self._call(available=False).reason == "CLI not found on PATH"

    def test_file_not_found_has_the_same_reason(self):
        e = self._call(run={"side_effect": FileNotFoundError()})
        assert (e.reason, e.timeout) == ("CLI not found on PATH", False)

    def test_timeout(self):
        e = self._call(run={"side_effect": subprocess.TimeoutExpired("agy", 30)})
        assert (e.reason, e.timeout) == ("timed out after 30s", True)

    def test_generic_error_names_the_class_only(self):
        assert self._run(run={"side_effect": RuntimeError("secret prompt text")}) == "RuntimeError"

    def test_nonzero_exit(self):
        r = MagicMock(returncode=2, stdout="", stderr="bad flag")
        assert self._run(run={"return_value": r}) == "exited 2: bad flag"

    def test_empty_output(self):
        assert self._run(run={"return_value": ok(stream(response="*(150 characters)*"))}) == "empty content"

    def test_success_has_no_reason(self):
        from scholarposter.agy_client import summarize_via_agy
        with patch("scholarposter.agy_client.AGY_AVAILABLE", True), patch("subprocess.run", return_value=ok()):
            assert summarize_via_agy("input", "prompt", timeout=30)[2] is None
