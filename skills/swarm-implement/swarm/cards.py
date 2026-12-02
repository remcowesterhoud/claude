"""Worker report parsing and compact Markdown cards for the judge."""
from __future__ import annotations

import json

from .claude_cli import extract_json
from .gate import GateResult

REPORT_KEYS = ("approach", "files_changed", "tests_added", "test_result", "known_gaps")
MAX_CARD_CHARS = 2500
_TAIL_CHARS = 1500
_FIELD_CAP = 300
_DIFFSTAT_CAP = 400


def parse_worker_report(text: str) -> dict:
    data = extract_json(text)
    if data is None:
        report = {k: "unknown" for k in REPORT_KEYS}
        report["approach"] = text[-_TAIL_CHARS:]
        report["parsed"] = False
        return report
    report = {k: data.get(k, "unknown") for k in REPORT_KEYS}
    report["parsed"] = True
    return report


def _text(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return ", ".join(value)
    return json.dumps(value)


def _clip(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: max(limit - 3, 0)] + "..."


def build_card(worker_id: str, report: dict, diffstat: str, gate: GateResult) -> str:
    gate_line = "Gate: PASS" if gate.passed else "Gate: FAIL"
    if gate.reason:
        gate_line += f" ({_clip(gate.reason, 200)})"
    parsed_note = "" if report.get("parsed", True) else " (unparsed report; raw tail)"

    def build(approach: str) -> str:
        return "\n".join([
            f"### {worker_id}",
            gate_line,
            f"- Files changed: {_clip(_text(report.get('files_changed', 'unknown')), _FIELD_CAP)}",
            f"- Tests added: {_clip(_text(report.get('tests_added', 'unknown')), _FIELD_CAP)}",
            f"- Worker-reported test result: {_clip(_text(report.get('test_result', 'unknown')), _FIELD_CAP)}",
            f"- Known gaps: {_clip(_text(report.get('known_gaps', 'unknown')), _FIELD_CAP)}",
            f"- Diffstat:\n```\n{_clip(diffstat, _DIFFSTAT_CAP)}\n```",
            f"- Approach{parsed_note}: {approach}",
        ])

    approach = _text(report.get("approach", "unknown")).strip()
    card = build(approach)
    if len(card) > MAX_CARD_CHARS:
        room = max(len(approach) - (len(card) - MAX_CARD_CHARS), 0)
        card = build(_clip(approach, room) if room else "")
    return card[:MAX_CARD_CHARS]
