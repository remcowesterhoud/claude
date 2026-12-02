"""Wrapper around `claude -p` (headless) plus JSON extraction from model text."""
import json
import os
import re
import signal
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from . import config, costs


# Process groups of live children (each is started in its own session), so a signal handler can
# kill them. RLock: the handler runs in the main thread and may interrupt a registry update there.
KILL_GRACE_S = 5.0
_lock = threading.RLock()
_children: set[int] = set()
_aborted = threading.Event()


def clear_abort() -> None:
    """Allow new calls again after kill_all_children() (which refuses new ones, so queued work can't relaunch)."""
    _aborted.clear()


def _signal_group(pgid: int, sig: int) -> None:
    try:
        os.killpg(pgid, sig)
    except OSError:
        pass


def kill_all_children() -> None:
    """SIGTERM every live child's process group, then SIGKILL after KILL_GRACE_S. Blocks new calls."""
    _aborted.set()
    with _lock:
        pgids = sorted(_children)
    for pgid in pgids:
        _signal_group(pgid, signal.SIGTERM)
    deadline = time.monotonic() + KILL_GRACE_S
    while time.monotonic() < deadline:
        with _lock:
            if not _children:
                break
        time.sleep(0.05)
    for pgid in pgids:
        _signal_group(pgid, signal.SIGKILL)


def install_termination_handlers():
    """On SIGTERM/SIGHUP: kill children, then SystemExit(143) so `finally` blocks run.

    Only in the main thread (signal.signal raises elsewhere). Returns a callable restoring the old handlers."""
    clear_abort()
    if threading.current_thread() is not threading.main_thread():
        return lambda: None
    fired = False

    def handler(signum, frame):
        nonlocal fired
        if fired:  # a second signal must not interrupt the cleanup the first one triggered
            return
        fired = True
        kill_all_children()
        raise SystemExit(143)

    old = {sig: signal.signal(sig, handler) for sig in (signal.SIGTERM, signal.SIGHUP)}

    def restore():
        for sig, previous in old.items():
            signal.signal(sig, previous)

    return restore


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
    cost_estimated: bool = False


def _error(msg: str, text: str = "", session_id: str | None = None, cost: float = 0.0) -> ClaudeResult:
    return ClaudeResult(text=text, session_id=session_id, cost_usd=cost, is_error=True, error=msg)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _build_argv(model, system_prompt_file, tools, allowed_tools, disallowed_tools,
                permission_mode, resume, session_id, max_budget_usd) -> list[str]:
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
    elif session_id:
        argv += ["--session-id", session_id]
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


def _estimate_error_cost(res: ClaudeResult, session_id: str, windowed_from: datetime | None,
                         projects_root: Path) -> ClaudeResult:
    """A failed call that reported $0 may still have spent money; price it from the transcript."""
    if not (res.is_error and res.cost_usd == 0 and session_id):
        return res
    if windowed_from is None:  # fresh session: everything in it belongs to this call
        start, end = datetime.min.replace(tzinfo=timezone.utc), datetime.max.replace(tzinfo=timezone.utc)
    else:  # resumed session: only this call's window
        start, end = windowed_from, _now()
    try:
        total = costs.session_cost(session_id, start, end, projects_root).total_usd
    except Exception:  # noqa: BLE001 - best effort only
        return res
    if total > 0:
        res.cost_usd, res.cost_estimated = total, True
    return res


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
    projects_root: Path = config.PROJECTS_ROOT,
) -> ClaudeResult:
    """Run `claude -p` once. Never raises on CLI failure; returns is_error=True instead."""
    new_session = None if resume else str(uuid.uuid4())
    known_sid = resume or new_session
    argv = _build_argv(model, system_prompt_file, tools, allowed_tools,
                       disallowed_tools, permission_mode, resume, new_session, max_budget_usd)
    started = _now()
    windowed_from = started if resume else None
    with _lock:  # spawn + register atomically w.r.t. kill_all_children()
        if _aborted.is_set():
            return _error("aborted: shutting down", session_id=known_sid)
        try:
            proc = subprocess.Popen(
                argv, cwd=str(cwd), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, errors="replace", start_new_session=True,
                env=_child_env(),
            )
        except OSError as e:
            return _error(f"failed to start {argv[0]}: {e}", session_id=known_sid)
        _children.add(proc.pid)  # start_new_session: pid == pgid
    try:
        stdout, stderr = proc.communicate(input=prompt, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        proc.communicate()
        return _estimate_error_cost(_error(f"timeout after {timeout_s}s", session_id=known_sid),
                                    known_sid, windowed_from, projects_root)
    finally:
        with _lock:
            _children.discard(proc.pid)

    obj = _result_object(stdout)
    if obj is None:
        detail = (stderr or stdout or "").strip()[-500:]
        return _estimate_error_cost(
            _error(f"exit {proc.returncode}, unparseable output: {detail}", session_id=known_sid),
            known_sid, windowed_from, projects_root)

    text = obj.get("result") or ""
    if not isinstance(text, str):
        text = json.dumps(text)
    is_error = bool(obj.get("is_error", False))
    res = ClaudeResult(
        text=text,
        session_id=obj.get("session_id") or known_sid,
        cost_usd=float(obj.get("total_cost_usd") or 0.0),
        is_error=is_error,
        error=(text[:500] or obj.get("subtype") or f"exit {proc.returncode}") if is_error else None,
    )
    return _estimate_error_cost(res, known_sid, windowed_from, projects_root)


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
