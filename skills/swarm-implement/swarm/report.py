"""Run setup, timestamp marks and the cost report for a swarm-implement run."""
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from . import config
from .costs import session_cost

MARK_NAMES = ("swarm_started", "ready")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {res.stderr.strip()}")
    return res.stdout.strip()


def _gh_fetch_issue(repo: Path, issue_ref: str) -> dict:
    res = subprocess.run(
        ["gh", "issue", "view", str(issue_ref), "--json", "number,title,body,url,comments"],
        cwd=str(repo), capture_output=True, text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(f"gh issue view {issue_ref} failed: {res.stderr.strip()}")
    return json.loads(res.stdout)


def _render_issue(issue: dict) -> str:
    parts = [f"# {issue.get('title', '')}", str(issue.get("url") or ""), issue.get("body") or ""]
    comments = issue.get("comments") or []
    if comments:
        parts.append("## Comments")
        for c in comments:
            login = (c.get("author") or {}).get("login") or "unknown"
            parts.append(f"**{login}:** {c.get('body') or ''}")
    return "\n\n".join(parts) + "\n"


def init_run(
    repo: Path,
    issue_ref: str,
    session_id: str,
    runs_root: Path = config.RUNS_ROOT,
    fetch_issue=_gh_fetch_issue,
    now: datetime | None = None,
) -> Path:
    repo = Path(repo)
    now = now or _now()
    base_sha = _git(repo, "rev-parse", "HEAD")
    issue = fetch_issue(repo, issue_ref)
    run_id = f"{now.strftime('%Y%m%d-%H%M%S')}-{issue['number']}"
    run_dir = Path(runs_root) / run_id
    run_dir.mkdir(parents=True)
    (run_dir / "issue.md").write_text(_render_issue(issue))
    meta = {
        "run_id": run_id, "repo": str(repo.resolve()), "base_sha": base_sha,
        "issue_ref": str(issue_ref), "session_id": session_id, "normal_branch": None,
    }
    (run_dir / "run.json").write_text(json.dumps(meta, indent=2))
    (run_dir / "marks.json").write_text(json.dumps({"start": now.isoformat()}, indent=2))
    return run_dir


def mark(run_dir: Path, name: Literal["swarm_started", "ready"], now: datetime | None = None) -> None:
    if name not in MARK_NAMES:
        raise ValueError(f"unknown mark {name!r}; expected one of {', '.join(MARK_NAMES)}")
    marks_file = Path(run_dir) / "marks.json"
    marks = json.loads(marks_file.read_text())
    marks[name] = (now or _now()).isoformat()
    marks_file.write_text(json.dumps(marks, indent=2))


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text()) if path.exists() else {}


def _usd(value) -> float:
    return round(float(value or 0.0), 4)


def _arm_cost(path: Path, result: dict, status) -> tuple[float | None, str | None]:
    """(cost, note). A missing result file is unknown, not $0; a crashed run's cost is only partial."""
    if not path.exists():
        return None, "unknown (no result)"
    return _usd(result.get("cost_usd")), "partial: run crashed" if status == "crashed" else None


def _cost_cell(value: float | None, note: str | None) -> str:
    if value is None:
        return note or "unknown"
    return f"{value:.4f}" + (f" ({note})" if note else "")


def build_report(
    run_dir: Path,
    projects_root: Path = config.PROJECTS_ROOT,
    log_path: Path = config.RUNS_ROOT / "log.jsonl",
) -> dict:
    run_dir = Path(run_dir)
    meta = json.loads((run_dir / "run.json").read_text())
    marks = json.loads((run_dir / "marks.json").read_text())
    missing = [n for n in ("start", *MARK_NAMES) if n not in marks]
    if missing:
        raise ValueError(f"marks missing from marks.json: {', '.join(missing)}; run `swarm_cli.py mark` first")
    start, swarm_started, ready = (datetime.fromisoformat(marks[n]) for n in ("start", *MARK_NAMES))

    log_path = Path(log_path)
    sid = meta["session_id"]
    shared = session_cost(sid, start, swarm_started, projects_root)
    normal = session_cost(sid, swarm_started, ready, projects_root)
    unpriced: dict[str, int] = {}
    for sc in (shared, normal):
        for model, tokens in sc.unpriced_models.items():
            unpriced[model] = unpriced.get(model, 0) + tokens

    swarm = _read_json(run_dir / "swarm_result.json")
    compare = _read_json(run_dir / "compare_result.json")
    swarm_cost, swarm_note = _arm_cost(run_dir / "swarm_result.json", swarm, swarm.get("status"))
    compare_cost, compare_note = _arm_cost(run_dir / "compare_result.json", compare, compare.get("verdict"))
    rep = {
        "run_id": meta["run_id"],
        "issue_ref": meta["issue_ref"],
        "verdict": compare.get("verdict", "not_run"),
        "verdict_reason": compare.get("reason"),
        "normal_gate": compare.get("normal_gate"),
        "swarm_status": swarm.get("status", "not_run"),
        "swarm_reason": swarm.get("reason"),
        "judge_fallbacks": swarm.get("judge_fallbacks") or [],
        "winner_branch": swarm.get("winner_branch"),
        "winner_rationale": swarm.get("winner_rationale"),
        "normal_branch": meta.get("normal_branch"),
        "run_dir": str(run_dir),
        "log_path": str(log_path),
        "comparator_runs": [
            {k: r.get(k) for k in ("labels", "winner_label", "winner_arm", "rationale")}
            for r in compare.get("runs") or []
        ],
        "costs": {
            "shared_understanding": _usd(shared.total_usd),
            "normal_arm": _usd(normal.total_usd),
            "swarm_arm": swarm_cost,
            "swarm_arm_note": swarm_note,
            "comparison": compare_cost,
            "comparison_note": compare_note,
            "unpriced_models": unpriced,
        },
    }
    (run_dir / "report.json").write_text(json.dumps(rep, indent=2))
    log_path = Path(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rep) + "\n")
    return rep


def render_markdown(report: dict) -> str:
    c = report["costs"]
    gate = report.get("normal_gate")
    if gate is None:
        gate_text = "not gated"
    else:
        gate_text = ("passed" if gate.get("passed") else "FAILED") + (
            f" ({gate['reason']})" if gate.get("reason") else "")
    status = report.get("swarm_status")
    if report.get("swarm_reason"):
        status = f"{status} ({report['swarm_reason']})"
    lines = [
        f"# Swarm comparison: {report['run_id']} (issue {report['issue_ref']})",
        "",
        "| Cost | USD |",
        "|---|---|",
        f"| Shared understanding | {c['shared_understanding']:.4f} |",
        f"| Normal arm | {c['normal_arm']:.4f} |",
        f"| Swarm arm | {_cost_cell(c['swarm_arm'], c.get('swarm_arm_note'))} |",
        f"| Comparison | {_cost_cell(c['comparison'], c.get('comparison_note'))} |",
        "",
        "Shared understanding cost is charged to neither arm.",
        "",
        f"- Verdict: **{report['verdict']}**" + (f" ({report['verdict_reason']})" if report.get("verdict_reason") else ""),
        f"- Normal arm gate: {gate_text}",
        f"- Swarm status: {status}",
        f"- Swarm winner branch: {report.get('winner_branch') or 'none'}",
        f"- Normal branch: {report.get('normal_branch') or 'none'}",
    ]
    if report.get("judge_fallbacks"):
        lines.append(f"- Judge fallbacks: {'; '.join(report['judge_fallbacks'])}")
    lines += [f"- Run directory: {report.get('run_dir') or 'unknown'}",
              f"- Aggregate log: {report.get('log_path') or 'unknown'}"]
    if report.get("winner_rationale"):
        lines.append(f"- Judge rationale for the swarm winner: {report['winner_rationale']}")
    for i, run in enumerate(report.get("comparator_runs") or [], 1):
        labels = ", ".join(f"{k}={v}" for k, v in sorted((run.get("labels") or {}).items()))
        lines.append(
            f"- Comparator run {i} ({labels}): winner {run.get('winner_arm') or 'unparseable'}"
            + (f"; {run['rationale']}" if run.get("rationale") else ""))
    if c["unpriced_models"]:
        lines += ["", "Unpriced models (cost NOT included in the totals above):"]
        lines += [f"- {m}: {t} tokens" for m, t in sorted(c["unpriced_models"].items())]
    return "\n".join(lines) + "\n"
