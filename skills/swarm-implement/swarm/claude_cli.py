"""Wrapper around `claude -p` (headless) plus JSON extraction from model text."""
import json
import os
import re
import signal
import subprocess
from dataclasses import dataclass
from pathlib import Path


# Variables that tie a child to the parent Claude Code session; children must not inherit them.
_PARENT_SESSION_ENV = (
    "CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CODE_SESSION_ATTENDED",
    "CLAUDE_PID", "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN", "CLAUDE_CODE_ENTRYPOINT",
)


def _child_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k not in _PARENT_SESSION_ENV}


@dataclass
class ClaudeResult:
    text: str
    session_id: str | None
    cost_usd: float
    is_error: bool
    error: str | None


def _error(msg: str, text: str = "", session_id: str | None = None, cost: float = 0.0) -> ClaudeResult:
    return ClaudeResult(text=text, session_id=session_id, cost_usd=cost, is_error=True, error=msg)


def _build_argv(model, system_prompt_file, tools, allowed_tools, disallowed_tools,
                permission_mode, resume, max_budget_usd) -> list[str]:
    # The prompt goes on stdin (bare `-p`), not argv, so large diffs can't hit E2BIG.
    argv = [
        os.environ.get("SWARM_CLAUDE_BIN", "claude"),
        "-p",
        "--model", model,
        "--output-format", "json",
        "--disable-slash-commands",
        # Isolate from the user's global config: no hooks, user permissions, plugins or MCP servers.
        "--setting-sources", "",
        "--strict-mcp-config",
        "--append-system-prompt-file", str(system_prompt_file),
    ]
    if tools is not None:
        argv += ["--tools", *(tools or [""])]
    if allowed_tools:
        argv += ["--allowedTools", *allowed_tools]
    if disallowed_tools:
        argv += ["--disallowedTools", *disallowed_tools]
    if permission_mode:
        argv += ["--permission-mode", permission_mode]
    if resume:
        argv += ["--resume", resume]
    if max_budget_usd is not None:
        argv += ["--max-budget-usd", str(max_budget_usd)]
    return argv


def _result_object(stdout: str) -> dict | None:
    try:
        data = json.loads(stdout)
    except ValueError:
        return None
    if isinstance(data, list):
        results = [e for e in data if isinstance(e, dict) and e.get("type") == "result"]
        return results[-1] if results else None
    return data if isinstance(data, dict) else None


def run_claude(
    prompt: str,
    *,
    model: str,
    cwd: Path,
    system_prompt_file: Path,
    tools: list[str] | None = None,
    allowed_tools: list[str] | None = None,
    disallowed_tools: list[str] | None = None,
    permission_mode: str | None = None,
    resume: str | None = None,
    max_budget_usd: float | None = None,
    timeout_s: int = 3600,
) -> ClaudeResult:
    """Run `claude -p` once. Never raises on CLI failure; returns is_error=True instead."""
    argv = _build_argv(model, system_prompt_file, tools, allowed_tools,
                       disallowed_tools, permission_mode, resume, max_budget_usd)
    try:
        proc = subprocess.Popen(
            argv, cwd=str(cwd), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, start_new_session=True, env=_child_env(),
        )
    except OSError as e:
        return _error(f"failed to start {argv[0]}: {e}")
    try:
        stdout, stderr = proc.communicate(input=prompt, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        proc.communicate()
        return _error(f"timeout after {timeout_s}s")

    obj = _result_object(stdout)
    if obj is None:
        detail = (stderr or stdout or "").strip()[-500:]
        return _error(f"exit {proc.returncode}, unparseable output: {detail}")

    text = obj.get("result") or ""
    if not isinstance(text, str):
        text = json.dumps(text)
    is_error = bool(obj.get("is_error", False))
    return ClaudeResult(
        text=text,
        session_id=obj.get("session_id"),
        cost_usd=float(obj.get("total_cost_usd") or 0.0),
        is_error=is_error,
        error=(text[:500] or obj.get("subtype") or f"exit {proc.returncode}") if is_error else None,
    )


_FENCE = re.compile(r"```json\s*\n(.*?)```", re.DOTALL)


def extract_json(text: str) -> dict | None:
    """Last fenced ```json block that parses to an object, else last balanced {...} that parses."""
    for block in reversed(_FENCE.findall(text)):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    decoder = json.JSONDecoder()
    found = None
    i = text.find("{")
    while i != -1:
        try:
            data, end = decoder.raw_decode(text, i)
        except ValueError:
            i = text.find("{", i + 1)
            continue
        if isinstance(data, dict):
            found = data
        i = text.find("{", end)
    return found
