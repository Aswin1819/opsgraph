"""LLM provider selection, the Claude Code CLI adapter, and the JSON retry. All offline:
the CLI is replaced by a fake `runner`, so no login, network or subscription use."""

from __future__ import annotations

import json
import subprocess

import pytest

from opsgraph.config import Settings
from opsgraph.er.blocking import Rec
from opsgraph.er.tiebreak import llm_same_entity
from opsgraph.llm import (
    ClaudeCodeClient,
    FakeLLMClient,
    LLMError,
    claude_code_command,
    claude_code_env,
    complete_json,
    get_llm,
    parse_claude_code_output,
    resolve_provider,
)
from opsgraph.nlsql.service import NLSQLService, validate_reply


def cli_json(result="{}", is_error=False, **extra) -> str:
    return json.dumps(
        {
            "type": "result",
            "is_error": is_error,
            "result": result,
            "usage": {"input_tokens": 10, "cache_read_input_tokens": 5, "output_tokens": 7},
            **extra,
        }
    )


class FakeRunner:
    def __init__(self, *stdouts: str, returncode: int = 0):
        self.stdouts, self.returncode, self.calls = list(stdouts), returncode, []

    def __call__(self, cmd, **kw):
        self.calls.append({"cmd": cmd, **kw})
        with open(cmd[cmd.index("--system-prompt-file") + 1], encoding="utf-8") as f:
            self.calls[-1]["system"] = f.read()
        return subprocess.CompletedProcess(cmd, self.returncode, self.stdouts.pop(0), "")


def test_provider_selection():
    s = Settings(llm_provider="auto", anthropic_api_key=None)
    assert resolve_provider(s, which=lambda b: "/bin/claude") == "claude_code"
    assert resolve_provider(s, which=lambda b: None) == "fake"
    assert resolve_provider(Settings(llm_provider="auto", anthropic_api_key="k"), which=lambda b: None) == "anthropic"
    assert resolve_provider(Settings(llm_provider="FAKE")) == "fake"
    with pytest.raises(RuntimeError):
        resolve_provider(Settings(llm_provider="gpt"))


def test_old_llm_mode_env_name_still_works(monkeypatch):
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.setenv("LLM_MODE", "anthropic")
    assert Settings().llm_provider == "anthropic"


def test_get_llm_claude_code_models(monkeypatch):
    s = Settings(llm_provider="claude_code", claude_code_model="opus", claude_code_bulk_model="sonnet")
    assert get_llm(s).model == "opus"
    assert get_llm(s, purpose="bulk").model == "sonnet"


def test_child_env_drops_guard_and_api_key_but_keeps_oauth_token():
    env = claude_code_env(
        {
            "CLAUDECODE": "1",
            "ANTHROPIC_API_KEY": "sk-x",
            "CLAUDE_CODE_OAUTH_TOKEN": "t",
            "PATH": "p",
            "DATABASE_URL": "postgresql://owner:pw@db/x",
            "SAM_API_KEY": "k",
        }
    )
    assert "CLAUDECODE" not in env and "ANTHROPIC_API_KEY" not in env
    assert "DATABASE_URL" not in env and "SAM_API_KEY" not in env  # app secrets never reach the child
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "t" and env["PATH"] == "p"


def test_command_is_headless_single_turn_and_toolless():
    cmd = claude_code_command("claude", "opus", "sys.txt")
    assert cmd[:2] == ["claude", "-p"]
    assert cmd[cmd.index("--output-format") + 1] == "json"
    assert cmd[cmd.index("--max-turns") + 1] == "1"
    assert cmd[cmd.index("--tools") + 1] == ""  # no file / shell / web tools
    assert "--strict-mcp-config" in cmd and "--bare" not in cmd  # --bare would ignore the OAuth login


def test_client_sends_prompt_on_stdin_and_records_tokens():
    runner = FakeRunner(cli_json('{"ok": true}'))
    c = ClaudeCodeClient(model="opus", runner=runner)
    assert c.complete("SYS", "hello") == '{"ok": true}'
    call = runner.calls[0]
    assert call["input"] == "hello" and call["system"] == "SYS"
    assert "ANTHROPIC_API_KEY" not in call["env"] and "CLAUDECODE" not in call["env"]
    assert c.stats.calls == 1 and c.stats.input_tokens == 15 and c.stats.output_tokens == 7
    assert len(c.stats.latency_ms) == 1


def test_is_error_is_a_clear_failure():
    msg = "Failed to authenticate: this login reached its time limit"
    c = ClaudeCodeClient(runner=FakeRunner(cli_json(msg, is_error=True)))
    with pytest.raises(LLMError, match="authenticate"):
        c.complete("s", "u")
    assert c.stats.errors == 1


def test_bad_cli_output_and_missing_binary():
    with pytest.raises(LLMError, match="non-JSON"):
        parse_claude_code_output("not json")
    assert parse_claude_code_output("warning: x\n" + cli_json("hi"))["result"] == "hi"

    def missing(cmd, **kw):
        raise FileNotFoundError(cmd[0])

    with pytest.raises(LLMError, match="not found"):
        ClaudeCodeClient(runner=missing).complete("s", "u")


def test_complete_json_retries_once_with_the_reason():
    replies = ["sure! here you go", '{"sql": "SELECT 1"}']
    llm = FakeLLMClient(lambda s, u: replies.pop(0))
    assert complete_json(llm, "S", "Q", validate_reply) == {"sql": "SELECT 1", "explanation": None}
    assert len(llm.calls) == 2 and "not valid" in llm.calls[1][1]

    llm = FakeLLMClient(lambda s, u: '{"nope": 1}')
    with pytest.raises(ValueError):
        complete_json(llm, "S", "Q", validate_reply)
    assert len(llm.calls) == 2  # exactly one retry, never more


def test_nlsql_llm_failure_is_reported_not_counted_as_a_model_refusal():
    def broken(system, user):
        raise LLMError("claude CLI reported an error: Failed to authenticate")

    res = NLSQLService(FakeLLMClient(broken), Settings(llm_provider="fake")).ask("How many suppliers?")
    assert res.refused and res.refused_by == "llm_error" and "authenticate" in res.refusal_reason
    assert res.executed_sql is None


def test_tiebreak_validates_and_never_merges_on_failure():
    a = Rec(1, "ofac_sdn", "ACME LLC", [], None, "US", None)
    b = Rec(2, "sam_exclusions", "ACME", [], None, "US", None)
    replies = ['{"same": "yes"}', '{"same": true, "reason": "suffix only"}']
    assert llm_same_entity(FakeLLMClient(lambda s, u: replies.pop(0)), a, b) == (True, "suffix only")

    def broken(s, u):
        raise LLMError("timeout")

    same, why = llm_same_entity(FakeLLMClient(broken), a, b)
    assert same is None and "timeout" in why  # undecided -> stays in the review queue


def test_extract_json_takes_the_first_complete_object():
    from opsgraph.llm import extract_json_object

    assert extract_json_object('Here: {"sql": "SELECT 1"} note: {x}') == {"sql": "SELECT 1"}
