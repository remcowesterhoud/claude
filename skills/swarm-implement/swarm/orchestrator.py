"""Swarm arm: N headless workers, a no-LLM gate, and one resumed judge session over three phases."""
from __future__ import annotations

import json
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from pathlib import Path

from . import claude_cli, config, git_ops
from .cards import build_card, parse_worker_report
from .claude_cli import ClaudeResult, extract_json, run_claude
from .gate import GateResult, run_gate

WORKER_ALLOWED_TOOLS = [
    "Read", "Edit", "Write", "Grep", "Glob",
    "Bash(./gradlew *)", "Bash(git status *)", "Bash(git diff *)",
]
WORKER_DISALLOWED_TOOLS = [
    "Agent", "AskUserQuestion",
    "Bash(git commit *)", "Bash(git push *)", "Bash(git reset *)", "Bash(git checkout *)",
]
BUDGET_EXHAUSTED = "budget exhausted"
DEFAULT_PARALLEL = 3


class _Meter:
    """Thread-safe cost and call accounting plus budget-aware claude calls."""

    def __init__(self, budget_usd: float | None):
        self.budget = budget_usd
        self.cost = 0.0
        self.calls = 0
        self.budget_exhausted = False
        self._lock = threading.Lock()

    def remaining(self) -> float | None:
        with self._lock:
            return None if self.budget is None else self.budget - self.cost

    def call(self, prompt: str, **kw) -> ClaudeResult | None:
        """Run one claude call, or return None without calling if the budget is exhausted."""
        remaining = self.remaining()
        if remaining is not None:
            if remaining <= 0:
                self.budget_exhausted = True
                return None
            kw["max_budget_usd"] = round(remaining, 4)
        res = run_claude(prompt, **kw)
        with self._lock:
            self.cost += res.cost_usd
            self.calls += 1
        return res


@contextmanager
def _pool(max_workers: int):
    """ThreadPoolExecutor that, on any exception in its body, drops queued work and kills running calls
    instead of waiting for them (a crashed run must not keep spending)."""
    pool = ThreadPoolExecutor(max_workers=max_workers)
    try:
        yield pool
    except BaseException:
        pool.shutdown(wait=False, cancel_futures=True)
        claude_cli.kill_all_children()
        raise
    finally:
        pool.shutdown(wait=True)


def _gate_dict(gate: GateResult) -> dict:
    return {"passed": gate.passed, "reason": gate.reason}


def _fence(text: str) -> str:
    fence = "````"
    while fence in text:
        fence += "`"
    return f"{fence}diff\n{text.rstrip()}\n{fence}"


def _gate_line(gate: GateResult) -> str:
    line = "Gate: PASS" if gate.passed else "Gate: FAIL"
    return line + (f" ({gate.reason})" if gate.reason else "")


def _worker_kwargs(cwd: Path) -> dict:
    return dict(
        model=config.WORKER_MODEL, cwd=cwd,
        system_prompt_file=config.SKILL_DIR / "prompts" / "worker.md",
        allowed_tools=WORKER_ALLOWED_TOOLS, disallowed_tools=WORKER_DISALLOWED_TOOLS,
        permission_mode="acceptEdits",
    )


def _parse_shortlist(data: dict | None, survivors: list[str], n: int) -> tuple[list[str], str | None]:
    """Valid, unique survivor IDs (at most n), topped up with the lowest unchosen survivors."""
    raw = data.get("finalists") if data else None
    if not isinstance(raw, list):
        return survivors[:n], "shortlist: unparseable judge reply, used first survivors by ID"
    chosen: list[str] = []
    for wid in raw:
        if isinstance(wid, str) and wid in survivors and wid not in chosen:
            chosen.append(wid)
    chosen = chosen[:n]
    adjusted = len(chosen) != len(raw)
    for wid in survivors:
        if len(chosen) >= n:
            break
        if wid not in chosen:
            chosen.append(wid)
            adjusted = True
    note = "shortlist: judge IDs invalid, duplicated or too few; filtered and topped up by ID" if adjusted else None
    return sorted(chosen), note


def run_swarm(
    run_dir: Path,
    workers: int = config.DEFAULT_WORKERS,
    parallel: int | None = None,
    budget_usd: float | None = None,
    gradle: list[str] | None = None,
) -> dict:
    if workers < 1:
        raise ValueError(f"workers must be at least 1, got {workers}")
    run_dir = Path(run_dir)
    meta = json.loads((run_dir / "run.json").read_text())
    issue = (run_dir / "issue.md").read_text()
    qa = (run_dir / "qa.md").read_text()  # FileNotFoundError if clarifications are missing
    repo, base, run_id = Path(meta["repo"]), meta["base_sha"], meta["run_id"]

    meter = _Meter(budget_usd)
    ids = [f"w{i:02d}" for i in range(1, workers + 1)]
    pool_size = parallel or min(workers, DEFAULT_PARALLEL)
    wt_root = run_dir / "worktrees"
    wt = {wid: wt_root / wid for wid in ids}
    records = {
        wid: {
            "id": wid, "branch": f"swarm/{run_id}/{wid}", "session_id": None, "cost_usd": 0.0,
            "error": None, "gate": {"passed": False, "reason": "not run"},
            "finalist": False, "refined": False, "refined_gate": None, "pre_refine_sha": None,
        }
        for wid in ids
    }
    created: set[str] = set()
    reports: dict[str, dict] = {}
    gates: dict[str, GateResult] = {}
    fallbacks: list[str] = []

    def fail(wid: str, error: str) -> None:
        records[wid]["error"] = error
        records[wid]["gate"] = {"passed": False, "reason": error}

    result: dict = {
        "status": "failed", "reason": "no worker passed the gate", "winner": None, "winner_branch": None,
        "winner_rationale": None, "cost_usd": 0.0, "calls": 0, "judge_session_id": None,
        "judge_fallbacks": fallbacks, "budget_exhausted": False, "cleanup_errors": [],
        "workers": list(records.values()),
    }
    winner: str | None = None
    crash: BaseException | None = None
    restore_signals = claude_cli.install_termination_handlers()
    try:
        # 1. Worktrees, sequentially (git worktree add locks shared state).
        for wid in ids:
            try:
                git_ops.create_worktree(repo, wt[wid], records[wid]["branch"], base)
                created.add(wid)
            except (subprocess.CalledProcessError, OSError) as e:
                fail(wid, f"worktree creation failed: {e}")

        # 2. Workers in parallel; commit + gate in this thread as each one finishes.
        prompt = issue + "\n\n## Clarifications\n" + qa
        with _pool(pool_size) as pool:
            futures = {pool.submit(meter.call, prompt, **_worker_kwargs(wt[wid])): wid
                       for wid in ids if wid in created}
            for fut in as_completed(futures):
                wid = futures[fut]
                rec, res = records[wid], fut.result()
                if res is None:
                    fail(wid, BUDGET_EXHAUSTED)
                    continue
                rec["session_id"], rec["cost_usd"] = res.session_id, res.cost_usd
                if res.is_error:
                    fail(wid, res.error or "worker call failed")
                    continue
                sha = git_ops.commit_all(wt[wid], f"swarm {wid}: implement issue")
                if sha is None:
                    # A worker that committed its own work leaves the tree clean but HEAD moved.
                    head = git_ops.head_sha(wt[wid])
                    if head == base:
                        fail(wid, "no changes")
                        continue
                    sha = head
                rec["pre_refine_sha"] = sha
                reports[wid] = parse_worker_report(res.text)
                gate = run_gate(wt[wid], base, gradle)
                git_ops.clean_untracked(wt[wid])  # gate outputs must not be swept into the refinement commit
                gates[wid] = gate
                rec["gate"] = _gate_dict(gate)

        survivors = sorted(wid for wid, g in gates.items() if g.passed)
        if survivors:
            winner = _judge_and_refine(
                run_dir, base, wt, records, reports, gates, survivors, meter, pool_size, gradle,
                fallbacks, result,
            )
            result["status"], result["reason"] = "ok", None
            result["winner"] = winner
            result["winner_branch"] = records[winner]["branch"]
    except BaseException as e:  # noqa: BLE001 - includes SystemExit from the signal handler; re-raised below
        crash = e
        raise
    finally:
        if crash is not None:
            result["status"], result["reason"] = "crashed", f"{type(crash).__name__}: {crash}"
            result["winner"] = result["winner_branch"] = None
        # Drop every worktree. Keep the winner's branch; after a crash keep all branches (the work is
        # all there is left of the spend).
        for wid in sorted(created):
            keep = crash is not None or wid == winner
            try:
                git_ops.remove_worktree(repo, wt[wid], delete_branch=None if keep else records[wid]["branch"])
            except subprocess.CalledProcessError as e:
                detail = (e.stderr or "").strip() or str(e)
                result["cleanup_errors"].append(f"{wid}: {detail}")
            except Exception as e:  # noqa: BLE001 - recorded, never allowed to lose the result file
                result["cleanup_errors"].append(f"{wid}: {type(e).__name__}: {e}")
        result["cost_usd"], result["calls"] = meter.cost, meter.calls
        result["budget_exhausted"] = meter.budget_exhausted
        (run_dir / "swarm_result.json").write_text(json.dumps(result, indent=2))
        restore_signals()
    return result


def _judge_and_refine(run_dir, base, wt, records, reports, gates, survivors, meter, pool_size,
                      gradle, fallbacks, result) -> str:
    """Judge calls 1-3 and the refinement round. Returns the winner's ID."""
    judge_session: str | None = None

    def judge(message: str) -> tuple[dict | None, str | None]:
        """One call in the shared judge session. (parsed JSON or None, failure note or None)."""
        nonlocal judge_session
        res = meter.call(
            message, model=config.JUDGE_MODEL, cwd=run_dir,
            system_prompt_file=config.SKILL_DIR / "prompts" / "judge.md",
            tools=[], resume=judge_session,
        )
        if res is None:
            return None, BUDGET_EXHAUSTED
        judge_session = judge_session or res.session_id
        result["judge_session_id"] = judge_session
        if res.is_error:
            return None, f"judge call failed: {res.error}"
        data = extract_json(res.text)
        return data, None if data is not None else "judge reply was not JSON"

    # Call 1: shortlist from cards.
    n = min(config.FINALISTS, len(survivors))
    cards = [
        build_card(wid, reports[wid], git_ops.diffstat(wt[wid], base, committed_only=True), gates[wid]) for wid in survivors
    ]
    data, problem = judge("PHASE: shortlist\n" f"N={n}\n\n" + "\n\n".join(cards))
    if problem:
        finalists, note = survivors[:n], f"shortlist: {problem}, used first survivors by ID"
    else:
        finalists, note = _parse_shortlist(data, survivors, n)
    if note:
        fallbacks.append(note)
    for wid in finalists:
        records[wid]["finalist"] = True

    # Call 2: feedback from full diffs.
    sections = [f"### {wid}\n{_fence(git_ops.diff(wt[wid], base, committed_only=True))}" for wid in finalists]
    data, problem = judge("PHASE: feedback\n\n" + "\n\n".join(sections))
    raw = data.get("feedback") if data else None
    raw = raw if isinstance(raw, dict) else {}
    if problem or not raw:
        fallbacks.append(f"feedback: {problem or 'no feedback object'}, finalists get empty feedback")
    feedback: dict[str, str] = {}
    for wid in finalists:
        fb = raw.get(wid)
        if isinstance(fb, str):
            feedback[wid] = fb
        else:
            feedback[wid] = ""
            if not problem and raw:
                fallbacks.append(f"feedback: none for {wid}, used empty feedback")

    # Refinement round, in parallel; commit + re-gate in this thread.
    def refine(wid: str) -> ClaudeResult | None:
        sid = records[wid]["session_id"]
        if not sid:
            return None
        text = (
            "## Judge feedback\n" + (feedback[wid] or "(none provided)") + "\n\n"
            "Address this feedback in your worktree, re-run the relevant tests, and finish with the "
            "same JSON report as before."
        )
        return meter.call(text, resume=sid, **_worker_kwargs(wt[wid]))

    with _pool(min(pool_size, len(finalists))) as pool:
        futures = {pool.submit(refine, wid): wid for wid in finalists}
        outcomes = {futures[f]: f.result() for f in as_completed(futures)}

    current_gate: dict[str, GateResult] = {}
    refinement_note: dict[str, str] = {}
    for wid in finalists:
        rec, res = records[wid], outcomes[wid]
        current_gate[wid] = gates[wid]
        refinement_note[wid] = "not run"
        if res is None:
            continue
        rec["cost_usd"] += res.cost_usd
        if res.is_error:
            git_ops.reset_hard(wt[wid], rec["pre_refine_sha"])
            rec["refined_gate"] = {"passed": False, "reason": f"refinement call failed: {res.error}"}
            refinement_note[wid] = "reverted (refinement call failed)"
            continue
        if (git_ops.commit_all(wt[wid], f"swarm {wid}: refine per judge feedback") is None
                and git_ops.head_sha(wt[wid]) == rec["pre_refine_sha"]):
            refinement_note[wid] = "no changes"
            continue
        regate = run_gate(wt[wid], base, gradle)
        rec["refined_gate"] = _gate_dict(regate)
        if regate.passed:
            rec["refined"] = True
            current_gate[wid] = regate
            refinement_note[wid] = "applied"
        else:
            git_ops.reset_hard(wt[wid], rec["pre_refine_sha"])
            refinement_note[wid] = "reverted (re-gate failed)"

    # Call 3: pick from current diffs and gate results.
    sections = [
        f"### {wid}\n{_gate_line(current_gate[wid])}\nRefinement: {refinement_note[wid]}\n"
        f"{_fence(git_ops.diff(wt[wid], base, committed_only=True))}"
        for wid in finalists
    ]
    data, problem = judge("PHASE: pick\n\n" + "\n\n".join(sections))
    pick = data.get("winner") if data else None
    if isinstance(pick, str) and pick in finalists:
        rationale = data.get("rationale")
        result["winner_rationale"] = rationale if isinstance(rationale, str) else None
        return pick
    fallbacks.append(f"pick: {problem or 'winner not a valid finalist'}, used first finalist by ID")
    return finalists[0]
