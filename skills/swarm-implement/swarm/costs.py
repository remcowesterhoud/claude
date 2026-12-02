"""Price table, usage pricing and per-session cost slices from Claude Code transcripts."""
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import config

# USD per MTok: (input, 5m cache write, 1h cache write, cache read, output)
PRICES = {
    "claude-haiku-5-5": (0.10, 0.125, 0.20, 0.01, 0.50),
    "claude-sonnet-5-5": (2.00, 2.50, 4.00, 0.10, 10.00),
    "claude-opus-5-5": (4.00, 5.00, 8.00, 0.20, 20.00),
    "claude-sonnet-5": (2.00, 2.50, 4.00, 0.20, 10.00),
    "claude-haiku-4-5": (1.00, 1.25, 2.00, 0.10, 5.00),
}
HAIKU_5_5_LONG = (0.50, 0.625, 1.00, 0.05, 2.50)
HAIKU_5_5_LONG_THRESHOLD = 100_000


@dataclass
class SessionCost:
    total_usd: float = 0.0
    by_model: dict = field(default_factory=dict)
    unpriced_models: dict = field(default_factory=dict)  # model -> total tokens
    requests: int = 0


def _rates(model: str, prompt_tokens: int):
    if model == "claude-haiku-5-5":
        return HAIKU_5_5_LONG if prompt_tokens > HAIKU_5_5_LONG_THRESHOLD else PRICES[model]
    if model in PRICES:
        return PRICES[model]
    if model.startswith("claude-haiku-4-5-"):
        return PRICES["claude-haiku-4-5"]
    return None


def _tokens(usage: dict):
    """Return (input, cache_5m, cache_1h, cache_read, output) token counts."""
    split = usage.get("cache_creation")
    if isinstance(split, dict) and (
        "ephemeral_5m_input_tokens" in split or "ephemeral_1h_input_tokens" in split
    ):
        c5m = split.get("ephemeral_5m_input_tokens") or 0
        c1h = split.get("ephemeral_1h_input_tokens") or 0
    else:
        c5m = usage.get("cache_creation_input_tokens") or 0
        c1h = 0
    return (
        usage.get("input_tokens") or 0,
        c5m,
        c1h,
        usage.get("cache_read_input_tokens") or 0,
        usage.get("output_tokens") or 0,
    )


def price_usage(model: str, usage: dict):
    """USD cost of one usage object, or None when the model has no price."""
    inp, c5m, c1h, read, out = _tokens(usage)
    rates = _rates(model, inp + read + c5m + c1h)
    if rates is None:
        return None
    return sum(t * r for t, r in zip((inp, c5m, c1h, read, out), rates)) / 1_000_000


def _parse_ts(ts: str) -> datetime:
    dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _transcripts(session_id: str, projects_root: Path):
    files = []
    for project in sorted(p for p in Path(projects_root).glob("*") if p.is_dir()):
        main = project / f"{session_id}.jsonl"
        if main.is_file():
            files.append(main)
        sub = project / session_id / "subagents"
        if sub.is_dir():
            files.extend(sorted(sub.glob("agent-*.jsonl")))
    return files


def _priced_usages(message: dict):
    """Yield (model, usage) pairs for one assistant message."""
    usage = message["usage"]
    model = message.get("model") or ""
    iterations = usage.get("iterations")
    if isinstance(iterations, list) and len(iterations) > 1:
        for it in iterations:
            yield it.get("model") or model, it
    else:
        yield model, usage


def session_cost(
    session_id: str,
    start: datetime,
    end: datetime,
    projects_root: Path = config.PROJECTS_ROOT,
) -> SessionCost:
    start, end = _aware(start), _aware(end)
    result = SessionCost()
    # Streamed partial entries share a requestId with growing output_tokens; only the last is final.
    best: dict[str, tuple[int, dict]] = {}
    unkeyed: list[dict] = []
    for path in _transcripts(session_id, projects_root):
        with path.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(obj, dict) or obj.get("type") != "assistant":
                    continue
                message = obj.get("message")
                if not isinstance(message, dict) or not isinstance(message.get("usage"), dict):
                    continue
                try:
                    ts = _parse_ts(obj["timestamp"])
                except (KeyError, TypeError, ValueError):
                    continue
                if not start <= ts <= end:
                    continue
                if str(message.get("model") or "").startswith("<") or sum(_tokens(message["usage"])) == 0:
                    continue  # <synthetic> placeholders and empty entries are neither priced nor listed
                request_id = obj.get("requestId")
                if request_id is None:
                    unkeyed.append(message)
                    continue
                out = _tokens(message["usage"])[4]
                if request_id not in best or out > best[request_id][0]:
                    best[request_id] = (out, message)
    for message in [m for _, m in best.values()] + unkeyed:
        result.requests += 1
        for model, usage in _priced_usages(message):
            cost = price_usage(model, usage)
            if cost is None:
                result.unpriced_models[model] = result.unpriced_models.get(model, 0) + sum(_tokens(usage))
            else:
                result.by_model[model] = result.by_model.get(model, 0.0) + cost
                result.total_usd += cost
    return result
