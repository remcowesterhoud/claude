"""Blind comparison: a fresh Opus run picks between the swarm and normal solutions, twice, labels swapped."""
from __future__ import annotations

import json
import random
import subprocess
from pathlib import Path

from . import config, git_ops
from . import claude_cli
from .claude_cli import extract_json, run_claude
from .gate import run_gate

COMPARATOR_TOOLS = ["Read", "Grep", "Glob"]
ARMS = ("swarm", "normal")
# Planning artifacts would reveal which arm used the superpowers flow; keep them out of the diffs.
DIFF_EXCLUDE = ["docs/superpowers", ".superpowers"]


def _fence(text: str) -> str:
    fence = "````"
    while fence in text:
        fence += "`"
    return f"{fence}diff\n{text.rstrip()}\n{fence}"


def _build_prompt(issue: str, qa: str, diff_a: str, diff_b: str) -> str:
    return (
        f"## Issue\n\n{issue.rstrip()}\n\n"
        f"## Clarifications\n\n{qa.rstrip()}\n\n"
        f"## Solution A\n\n{_fence(diff_a)}\n\n"
        f"## Solution B\n\n{_fence(diff_b)}\n"
    )


def _gate_dict(gate) -> dict:
    return {"passed": gate.passed, "reason": gate.reason}


def _remove(repo: Path, path: Path) -> None:
    try:
        git_ops.remove_worktree(repo, path)
    except subprocess.CalledProcessError:
        pass


def _fresh_worktree(repo: Path, path: Path, ref: str) -> None:
    """Detached worktree at `ref`, replacing any leftover from an earlier run."""
    if path.exists():
        _remove(repo, path)
    path.parent.mkdir(parents=True, exist_ok=True)
    git_ops.create_worktree(repo, path, None, ref)


def _one_run(prompt: str, labels: dict[str, str], cwd: Path) -> tuple[dict, float]:
    res = run_claude(
        prompt, model=config.COMPARATOR_MODEL, cwd=cwd,
        system_prompt_file=config.SKILL_DIR / "prompts" / "comparator.md",
        tools=COMPARATOR_TOOLS,
    )
    parsed = None if res.is_error else extract_json(res.text)
    label = parsed.get("winner") if parsed else None
    if label not in ("A", "B", "tie"):
        label = None
    arm = None if label is None else "tie" if label == "tie" else labels[label]
    scores = parsed.get("scores") if parsed else None
    rationale = parsed.get("rationale") if parsed else None
    run = {
        "labels": labels, "winner_label": label, "winner_arm": arm,
        "scores": scores if isinstance(scores, dict) else None,
        "rationale": rationale if isinstance(rationale, str) else None,
        "session_id": res.session_id,
    }
    return run, res.cost_usd


def run_compare(run_dir: Path, normal_branch: str, rng: random.Random | None = None,
                gradle: list[str] | None = None) -> dict:
    run_dir = Path(run_dir)
    rng = rng or random.Random()
    run_json = json.loads((run_dir / "run.json").read_text())
    run_json["normal_branch"] = normal_branch
    (run_dir / "run.json").write_text(json.dumps(run_json, indent=2))
    repo, base = Path(run_json["repo"]), run_json["base_sha"]

    swarm_file = run_dir / "swarm_result.json"
    swarm = json.loads(swarm_file.read_text()) if swarm_file.exists() else {}
    if swarm.get("status") != "ok" or not swarm.get("winner_branch"):
        result = {"verdict": "no_contest", "normal_gate": None, "runs": [], "cost_usd": 0.0}
        (run_dir / "compare_result.json").write_text(json.dumps(result, indent=2))
        return result

    wt_root = run_dir / "worktrees"
    wt = {name: wt_root / name for name in ("normal", "swarm", "base")}
    created: list[Path] = []
    gate = None
    runs: list[dict] = []
    cost = 0.0
    crash: BaseException | None = None
    restore_signals = claude_cli.install_termination_handlers()
    try:
        _fresh_worktree(repo, wt["normal"], normal_branch)
        created.append(wt["normal"])
        gate = run_gate(wt["normal"], base, gradle)
        normal_diff = git_ops.diff(wt["normal"], base, exclude=DIFF_EXCLUDE, committed_only=True)

        _fresh_worktree(repo, wt["swarm"], swarm["winner_branch"])
        created.append(wt["swarm"])
        swarm_diff = git_ops.diff(wt["swarm"], base, exclude=DIFF_EXCLUDE, committed_only=True)

        _fresh_worktree(repo, wt["base"], base)
        created.append(wt["base"])

        issue = (run_dir / "issue.md").read_text()
        qa = (run_dir / "qa.md").read_text()
        diffs = {"swarm": swarm_diff, "normal": normal_diff}

        swarm_first = rng.random() < 0.5
        for flip in (False, True):
            a_is_swarm = swarm_first != flip
            labels = {"A": "swarm", "B": "normal"} if a_is_swarm else {"A": "normal", "B": "swarm"}
            prompt = _build_prompt(issue, qa, diffs[labels["A"]], diffs[labels["B"]])
            run, run_cost = _one_run(prompt, labels, wt["base"])
            runs.append(run)
            cost += run_cost

        arms = [r["winner_arm"] for r in runs]
        if arms[0] is None and arms[1] is None:
            verdict = "inconclusive"  # nothing usable from either comparator run
        else:
            verdict = arms[0] if arms[0] == arms[1] and arms[0] in ARMS else "tie"
        result = {
            "verdict": verdict,
            "normal_gate": _gate_dict(gate),
            "runs": runs,
            "cost_usd": cost,
        }
        (run_dir / "compare_result.json").write_text(json.dumps(result, indent=2))
        return result
    except BaseException as e:  # noqa: BLE001 - includes SystemExit from the signal handler; re-raised
        crash = e
        raise
    finally:
        for path in created:
            _remove(repo, path)
        if crash is not None:
            result = {
                "verdict": "crashed", "reason": f"{type(crash).__name__}: {crash}",
                "normal_gate": _gate_dict(gate) if gate else None, "runs": runs, "cost_usd": cost,
            }
            (run_dir / "compare_result.json").write_text(json.dumps(result, indent=2))
        restore_signals()
