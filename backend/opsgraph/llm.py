"""One tiny LLM interface, three implementations.

Everything that talks to a model (NL-to-SQL, the ER tie-breaker) depends on the
`LLMClient` protocol, never on a vendor SDK directly.

  claude_code  the locally installed Claude Code CLI, run headless (`claude -p`). It uses
               the user's own Claude Code login (their subscription), so local runs need
               no API key. Default for local runs when the `claude` binary is on PATH.
  anthropic    the Anthropic API with ANTHROPIC_API_KEY (for servers and CI).
  fake         a deterministic handler. Tests and the offline evals use it, so `pytest`
               needs no network, no login and no key.

Pick one with LLM_PROVIDER=claude_code|anthropic|fake|auto (LLM_MODE is the old name and
still works). `auto`: claude_code if the CLI is installed, else anthropic if a key is set,
else fake.

Structured replies go through `complete_json`: ask for JSON, validate it, and retry once
with the validation error if the reply is not valid.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from .config import Settings


class LLMError(RuntimeError):
    """The model call itself failed (auth, network, CLI error). Not a refusal."""


class LLMClient(Protocol):
    model: str
    provider: str
    stats: CallStats

    def complete(self, system: str, user: str, max_tokens: int = 1024) -> str: ...


@dataclass
class CallStats:
    """Per-client counters. Tokens, not dollars: subscription calls have no per-call price."""

    calls: int = 0
    errors: int = 0
    latency_ms: list[int] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0

    def as_dict(self) -> dict:
        lat = sorted(self.latency_ms)
        return {
            "calls": self.calls,
            "errors": self.errors,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "median_latency_ms": lat[len(lat) // 2] if lat else None,
        }


# --------------------------------------------------------------------------- Anthropic API


@dataclass
class AnthropicClient:
    api_key: str
    model: str = "claude-sonnet-5-6"
    timeout_s: float = 60.0  # the SDK default is 10 minutes; one question must not hold a worker that long
    provider: str = "anthropic"
    stats: CallStats = field(default_factory=CallStats)

    def __post_init__(self) -> None:
        import anthropic  # imported lazily so the other paths never need the SDK configured

        self._client = anthropic.Anthropic(api_key=self.api_key, max_retries=2, timeout=self.timeout_s)

    def complete(self, system: str, user: str, max_tokens: int = 1024) -> str:
        t0 = time.time()
        self.stats.calls += 1
        try:
            msg = self._client.messages.create(
                model=self.model,
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": user}],
            )
        except Exception as e:
            self.stats.errors += 1
            raise LLMError(f"Anthropic API call failed: {e}") from e
        finally:
            self.stats.latency_ms.append(int((time.time() - t0) * 1000))
        self.stats.input_tokens += getattr(msg.usage, "input_tokens", 0) or 0
        self.stats.output_tokens += getattr(msg.usage, "output_tokens", 0) or 0
        return "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")


# --------------------------------------------------------------------------- Claude Code CLI

# Only what the CLI needs to start, find its login and reach the network. Everything else (DATABASE_URL
# with owner credentials, SAM/OpenCorporates tokens, ...) stays out of the child process.
_CHILD_ENV_NAMES = frozenset(
    {
        "PATH",
        "PATHEXT",
        "SYSTEMROOT",
        "SYSTEMDRIVE",
        "WINDIR",
        "COMSPEC",
        "TEMP",
        "TMP",
        "TMPDIR",
        "HOME",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
        "APPDATA",
        "LOCALAPPDATA",
        "PROGRAMDATA",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
        "LANG",
        "LC_ALL",
        "TERM",
        "USER",
        "USERNAME",
        "LOGNAME",
        "SHELL",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "NO_PROXY",
        "ALL_PROXY",
        "NODE_EXTRA_CA_CERTS",
        "SSL_CERT_FILE",
    }
)


def claude_code_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """Environment for the child CLI: an allowlist, not a copy of ours.

    - CLAUDE_* settings pass through (incl. CLAUDE_CODE_OAUTH_TOKEN from `claude setup-token`),
      except CLAUDECODE, the nested-launch guard set inside a Claude Code session.
    - ANTHROPIC_* (API key, auth token) never pass: the call must use the subscription login.
    """
    src = os.environ if base is None else base
    return {
        k: v
        for k, v in src.items()
        if k.upper() in _CHILD_ENV_NAMES or (k.upper().startswith("CLAUDE_") and k.upper() != "CLAUDECODE")
    }


def claude_code_command(binary: str, model: str, system_prompt_file: str) -> list[str]:
    return [
        binary,
        "-p",
        "--output-format",
        "json",
        "--model",
        model,
        "--max-turns",
        "1",
        "--tools",
        "",  # no built-in tools: no file, shell or web access
        "--strict-mcp-config",  # and no MCP servers
        "--setting-sources",
        "",  # ignore user/project settings, hooks and CLAUDE.md
        "--no-session-persistence",
        "--system-prompt-file",
        system_prompt_file,
    ]


def parse_claude_code_output(stdout: str) -> dict:
    """Parse `claude -p --output-format json`. Raise LLMError on any failure."""
    text = (stdout or "").strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        # some versions print a warning line first; take the last JSON object line
        for line in reversed(text.splitlines()):
            try:
                data = json.loads(line)
                break
            except json.JSONDecodeError:
                continue
        else:
            raise LLMError(f"claude CLI returned non-JSON output: {text[:200]!r}") from None
    if not isinstance(data, dict):
        raise LLMError("claude CLI returned an unexpected JSON shape")
    if data.get("is_error"):
        raise LLMError(f"claude CLI reported an error: {str(data.get('result') or data.get('subtype'))[:300]}")
    if not isinstance(data.get("result"), str):
        raise LLMError("claude CLI reply has no text result")
    return data


@dataclass
class ClaudeCodeClient:
    """Runs `claude -p` once per call. Prompt goes in on stdin, system prompt via a temp file."""

    model: str = "opus"
    binary: str = "claude"
    timeout_s: float = 180.0
    provider: str = "claude_code"
    stats: CallStats = field(default_factory=CallStats)
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run  # injectable for tests

    def complete(self, system: str, user: str, max_tokens: int = 1024) -> str:
        # max_tokens is not exposed by the CLI; prompts ask for short JSON replies instead.
        t0 = time.time()
        self.stats.calls += 1
        workdir = tempfile.mkdtemp(prefix="opsgraph-cc-")  # empty cwd: no project files in context
        sys_file = os.path.join(workdir, "system.txt")
        try:
            with open(sys_file, "w", encoding="utf-8") as f:
                f.write(system)
            try:
                proc = self.runner(
                    claude_code_command(self.binary, self.model, sys_file),
                    input=user,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=self.timeout_s,
                    cwd=workdir,
                    env=claude_code_env(),
                )
            except FileNotFoundError as e:
                raise LLMError(
                    f"claude CLI not found ({self.binary}); install Claude Code or set LLM_PROVIDER=anthropic|fake"
                ) from e
            except subprocess.TimeoutExpired as e:
                raise LLMError(f"claude CLI timed out after {self.timeout_s:.0f}s") from e
            if not (proc.stdout or "").strip():
                raise LLMError(f"claude CLI exited {proc.returncode} with no output: {(proc.stderr or '')[:300]}")
            data = parse_claude_code_output(proc.stdout)
        except LLMError:
            self.stats.errors += 1
            raise
        finally:
            self.stats.latency_ms.append(int((time.time() - t0) * 1000))
            shutil.rmtree(workdir, ignore_errors=True)
        usage = data.get("usage") or {}
        self.stats.input_tokens += (
            int(usage.get("input_tokens") or 0)
            + int(usage.get("cache_read_input_tokens") or 0)
            + int(usage.get("cache_creation_input_tokens") or 0)
        )
        self.stats.output_tokens += int(usage.get("output_tokens") or 0)
        return data["result"]


# --------------------------------------------------------------------------- fake


@dataclass
class FakeLLMClient:
    """Deterministic stand-in. `handler(system, user) -> str` decides the reply.

    Records every call so tests can assert on the prompt that was sent.
    """

    handler: Callable[[str, str], str]
    model: str = "fake"
    provider: str = "fake"
    calls: list[tuple[str, str]] = field(default_factory=list)
    stats: CallStats = field(default_factory=CallStats)

    def complete(self, system: str, user: str, max_tokens: int = 1024) -> str:
        self.calls.append((system, user))
        self.stats.calls += 1
        return self.handler(system, user)


# --------------------------------------------------------------------------- structured output


def extract_json_object(text: str) -> dict:
    """Models sometimes wrap JSON in prose or ```json fences; decode the first complete object."""
    text = text or ""
    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON object in reply")
    data, _ = json.JSONDecoder().raw_decode(text[start:])  # JSONDecodeError is a ValueError
    if not isinstance(data, dict):
        raise ValueError("reply JSON is not an object")
    return data


def complete_json(
    llm: LLMClient, system: str, user: str, validate: Callable[[dict], Any], max_tokens: int = 1024
) -> Any:
    """Ask for JSON; validate; on an invalid reply retry ONCE, telling the model what was wrong.

    `validate(dict)` returns the parsed value or raises ValueError. Raises ValueError if the
    second reply is also invalid; LLMError from the client passes through.
    """
    reply = llm.complete(system, user, max_tokens)
    try:
        return validate(extract_json_object(reply))
    except ValueError as e:
        retry_user = (
            f"{user}\n\nYour previous reply was not valid ({e}). "
            "Reply again with ONLY the JSON object described in the instructions."
        )
        return validate(extract_json_object(llm.complete(system, retry_user, max_tokens)))


# --------------------------------------------------------------------------- selection


def resolve_provider(settings: Settings, which: Callable[[str], str | None] = shutil.which) -> str:
    p = (settings.llm_provider or "auto").strip().lower()
    if p == "auto":
        if which(settings.claude_code_bin):
            return "claude_code"
        return "anthropic" if settings.anthropic_api_key else "fake"
    if p not in {"claude_code", "anthropic", "fake"}:
        raise RuntimeError(f"unknown LLM_PROVIDER {p!r}; use claude_code, anthropic, fake or auto")
    return p


def get_llm(
    settings: Settings, fake_handler: Callable[[str, str], str] | None = None, purpose: str = "main"
) -> LLMClient:
    """purpose='bulk' picks the cheaper model for many small calls (the ER tie-breaker)."""
    provider = resolve_provider(settings)
    if provider == "claude_code":
        model = settings.claude_code_bulk_model if purpose == "bulk" else settings.claude_code_model
        binary = shutil.which(settings.claude_code_bin) or settings.claude_code_bin
        return ClaudeCodeClient(model=model, binary=binary, timeout_s=settings.claude_code_timeout_s)
    if provider == "anthropic":
        if not settings.anthropic_api_key:
            raise RuntimeError("LLM_PROVIDER=anthropic but ANTHROPIC_API_KEY is not set")
        return AnthropicClient(
            settings.anthropic_api_key, settings.anthropic_model, timeout_s=settings.anthropic_timeout_s
        )
    if fake_handler is None:
        raise RuntimeError("LLM_PROVIDER=fake but no fake handler was supplied")
    return FakeLLMClient(fake_handler)
