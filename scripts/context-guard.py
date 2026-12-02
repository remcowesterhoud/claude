#!/usr/bin/env python3
"""Claude Code UserPromptSubmit hook: context guard.

(a) Blocks a prompt once when resuming a large session after the prompt cache expired.
(b) Warns (non-blocking) when context grows past size thresholds.
    Usage before a compact_boundary is ignored (quiet until the first post-compact
    reply); the warning step resets once context drops below the threshold.
(c) Replays a blocked prompt: after /clear or /compact the user types `go` and the
    prompt saved at block time is injected as additionalContext. The saved prompt is
    keyed by cwd (not session_id, which changes on /clear) and expires after
    CTX_GUARD_PENDING_TTL_MIN minutes. `--session-start` runs a SessionStart hook that
    reminds the user a prompt is pending.

Fails open: any error results in exit 0 with no output.
"""
import json
import math
import os
import hashlib
import re
import sys
import time
from datetime import datetime, timezone

TAIL_BYTES = 4 * 1024 * 1024


def _env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


IDLE_MIN = _env_int("CTX_GUARD_IDLE_MIN", 60)
IDLE_CTX = _env_int("CTX_GUARD_IDLE_CTX", 150000)
WARN_START = _env_int("CTX_GUARD_WARN_START", 300000)
WARN_STEP = _env_int("CTX_GUARD_WARN_STEP", 100000)
PENDING_TTL_MIN = _env_int("CTX_GUARD_PENDING_TTL_MIN", 30)

POST_COMPACT_CTX = 75000

# (substring, input $/MTok, cache-read $/MTok); first match wins.
PRICES = [
    ("opus-5-5", 4.0, 0.2),
    ("sonnet-5-5", 2.0, 0.2),
    ("haiku", 1.0, 0.1),
    ("fable", 10.0, 0.25),
]
DEFAULT_PRICE = (4.0, 0.2)


def state_dir():
    d = os.environ.get("CTX_GUARD_STATE_DIR") or os.path.expanduser("~/.claude/state/context-guard")
    os.makedirs(d, exist_ok=True)
    return d


def parse_ts(ts):
    ts = ts.strip()
    if ts.endswith("Z"):
        ts = ts[:-1] + "+00:00"
    # Normalise fractional seconds to 6 digits so older fromisoformat accepts them.
    ts = re.sub(r"\.(\d+)", lambda m: "." + (m.group(1) + "000000")[:6], ts, count=1)
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def last_assistant(path):
    """Return (timestamp_str, model, ctx) of the last qualifying assistant record, or None."""
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        start = max(0, size - TAIL_BYTES)
        f.seek(start)
        data = f.read()
    lines = data.split(b"\n")
    if start > 0:
        lines = lines[1:]  # first line is likely partial
    for raw in reversed(lines):
        if b'"compact_boundary"' in raw:
            try:
                rec = json.loads(raw)
            except ValueError:
                rec = None
            if isinstance(rec, dict) and rec.get("subtype") == "compact_boundary":
                return None  # usage before the boundary describes the pre-compact context
        if b'"usage"' not in raw or b'"assistant"' not in raw:
            continue
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(rec, dict) or rec.get("type") != "assistant":
            continue
        msg = rec.get("message")
        if not isinstance(msg, dict):
            continue
        model = msg.get("model") or ""
        usage = msg.get("usage")
        ts = rec.get("timestamp")
        if model == "<synthetic>" or not isinstance(usage, dict) or not ts:
            continue
        ctx = (
            int(usage.get("input_tokens") or 0)
            + int(usage.get("cache_read_input_tokens") or 0)
            + int(usage.get("cache_creation_input_tokens") or 0)
        )
        return ts, model, ctx
    return None


def prices(model):
    for key, inp, read in PRICES:
        if key in model:
            return inp, read
    return DEFAULT_PRICE


def fmt_idle(delta_seconds):
    minutes = int(delta_seconds // 60)
    if minutes >= 24 * 60:
        days, rem = divmod(minutes, 24 * 60)
        return "%dd %dh" % (days, rem // 60)
    return "%dh%dm" % (minutes // 60, minutes % 60)


def load_state(path):
    try:
        with open(path) as f:
            st = json.load(f)
        if isinstance(st, dict):
            return st
    except Exception:
        pass
    return {}


def save_state(path, st):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f)
    os.replace(tmp, path)


def pending_path(cwd):
    d = os.path.join(state_dir(), "pending")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, hashlib.sha1(cwd.encode("utf-8")).hexdigest() + ".json")


def load_pending(cwd):
    """Return the saved prompt for cwd if present and fresh; delete stale/invalid files."""
    path = pending_path(cwd)
    try:
        with open(path) as f:
            data = json.load(f)
        prompt = data["prompt"]
        ts = float(data["ts"])
        if isinstance(prompt, str) and time.time() - ts < PENDING_TTL_MIN * 60:
            return prompt
    except FileNotFoundError:
        return None
    except Exception:
        pass
    try:
        os.remove(path)
    except OSError:
        pass
    return None


def session_start():
    payload = json.loads(sys.stdin.read())
    if payload.get("source") not in ("clear", "compact"):
        return
    cwd = payload.get("cwd") or os.getcwd()
    saved = load_pending(cwd)
    if not saved:
        return
    preview = " ".join(saved.split())
    if len(preview) > 80:
        preview = preview[:80] + "…"
    print(json.dumps({"systemMessage": "⏸ Pending prompt saved — type `go` to run it: " + preview}))


def main():
    payload = json.loads(sys.stdin.read())
    prompt = payload.get("prompt") or ""
    cwd = payload.get("cwd") or os.getcwd()
    if prompt.strip().lower() == "go":
        saved = load_pending(cwd)
        if saved:
            os.remove(pending_path(cwd))
            print(json.dumps({"hookSpecificOutput": {
                "hookEventName": "UserPromptSubmit",
                "additionalContext": (
                    "The user typed `go` to run the prompt that the context guard blocked "
                    "before they cleared or compacted the session. Treat the following as "
                    "the user's actual request, verbatim:\n\n" + saved
                ),
            }}))
            return
    if prompt.strip().startswith("/"):
        return
    transcript = payload.get("transcript_path")
    session_id = re.sub(r"[^A-Za-z0-9._-]", "_", str(payload.get("session_id") or ""))
    if not transcript or not session_id:
        return

    found = last_assistant(transcript)
    if not found:
        return
    ts, model, ctx = found
    idle = (datetime.now(timezone.utc) - parse_ts(ts)).total_seconds()

    inp_price, read_price = prices(model)
    per_turn = ctx * read_price / 1e6

    sdir = state_dir()
    state_path = os.path.join(sdir, session_id + ".json")
    state = load_state(state_path)

    if idle > IDLE_MIN * 60 and ctx > IDLE_CTX:
        if state.get("gated_ts") == ts:
            return  # already gated for this idle period; allow silently
        state["gated_ts"] = ts
        save_state(state_path, state)
        pending = pending_path(cwd)
        tmp = pending + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"prompt": prompt, "ts": time.time(), "cwd": cwd}, f)
        os.replace(tmp, pending)
        rebuild = ctx * 2 * inp_price / 1e6
        compact_low = ctx * inp_price / 1e6
        post_compact = POST_COMPACT_CTX * read_price / 1e6
        reason = (
            "⏸ Idle %s, context %dk — prompt cache expired.\n"
            "  • /clear — free (if state is on disk: plan file, session-state)\n"
            "  • /compact — ~$%.2f–%.2f once (full re-read), then ~$%.3f/turn\n"
            "  • resubmit — rebuild ~$%.2f, then ~$%.3f/turn\n"
            "Prompt saved — after /clear or /compact, type `go` to run it."
        ) % (
            fmt_idle(idle),
            round(ctx / 1000),
            compact_low,
            rebuild,
            post_compact,
            rebuild,
            per_turn,
        )
        print(json.dumps({"decision": "block", "reason": reason}))
        return

    if ctx >= WARN_START and WARN_STEP > 0:
        step = WARN_START + math.floor((ctx - WARN_START) / WARN_STEP) * WARN_STEP
        if step > int(state.get("warned_step") or 0):
            state["warned_step"] = step
            save_state(state_path, state)
            msg = (
                "Context %dk — each turn re-reads it (~$%.2f). "
                "Consider saving state (session-state skill) and starting fresh."
            ) % (round(ctx / 1000), per_turn)
            print(json.dumps({"systemMessage": msg}))
    elif ctx < WARN_START and state.get("warned_step"):
        del state["warned_step"]
        save_state(state_path, state)


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["--session-start"]:
            session_start()
        else:
            main()
    except BaseException:
        pass
    sys.exit(0)
