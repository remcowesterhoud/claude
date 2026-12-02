# Swarm Implement Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An opt-in `/swarm-implement <issue>` skill. It runs a Haiku 5.5 worker swarm with a single Opus judge next to the user's normal flow, compares both results blind, and reports exact cost per arm.

**Architecture:** A user-level skill (`SKILL.md`) drives the interactive normal arm. A stdlib-only Python CLI (`swarm_cli.py` + `swarm/` package) does all deterministic work:
- the swarm orchestrator, which runs one headless `claude -p` call per worker or judge turn;
- the Gradle gate;
- the blind comparison;
- cost accounting, which reads `total_cost_usd` for headless calls and prices the session transcript for the interactive arm;
- the report.

**Tech Stack:** Python 3.11+ standard library only, `unittest`, the `claude` CLI 2.1.x, `git`, `gh`, and Gradle (`./gradlew`) in the target repo.

**Spec:** `~/.claude/docs/superpowers/specs/2026-12-02-swarm-implement-design.md`

## Global Constraints

- **Code location:** all code lives in `~/.claude/skills/swarm-implement/`. Commit to the `~/.claude` git repo, staging only files under that directory (it has unrelated uncommitted changes).
- **Python:** standard library only; tests use `unittest`. Run all tests with `cd ~/.claude/skills/swarm-implement && python3 -m unittest discover -s tests -v`.
- **Model IDs:** worker `claude-haiku-5-5`; judge and comparator `claude-opus-5-5`. Never use the `haiku`/`opus` aliases. (In this environment `haiku` resolved to Haiku 4.5.)
- **Defaults:** 10 workers, 3 finalists, one refinement round.
- **No global agent files:** nothing is written to `~/.claude/agents/`. Prompts live in `~/.claude/skills/swarm-implement/prompts/`.
- **Never modify these files:** `implementer.md`, `implementer-mechanical.md`, `planner-executor-workflow`, `user_workflow.md`.
- **Gradle only, never Maven.** The gate runs `./gradlew -q --console=plain -p <module> test --tests <FQN> ...`. It runs targeted test classes only, never full module suites.
- **Run data:** `~/.claude/swarm-runs/<run_id>/`. The aggregate log is `~/.claude/swarm-runs/log.jsonl`, one line per run.
- **Pricing**, USD per MTok, as (input, 5m cache write, 1h cache write, cache read, output):
  - `claude-haiku-5-5`: (0.10, 0.125, 0.20, 0.01, 0.50). Above 100,000 prompt tokens per request: (0.50, 0.625, 1.00, 0.05, 2.50).
  - `claude-sonnet-5-5`: (2.00, 2.50, 4.00, 0.10, 10.00)
  - `claude-opus-5-5`: (4.00, 5.00, 8.00, 0.20, 20.00)
  - `claude-sonnet-5`: (2.00, 2.50, 4.00, 0.20, 10.00)
  - `claude-haiku-4-5` (and any model ID starting `claude-haiku-4-5-`): (1.00, 1.25, 2.00, 0.10, 5.00)
- **Headless worker flags:**
  - `--model claude-haiku-5-5 --output-format json --permission-mode acceptEdits`
  - `--allowedTools Read Edit Write Grep Glob "Bash(./gradlew *)" "Bash(git status *)" "Bash(git diff *)"`
  - `--disallowedTools Agent AskUserQuestion --disable-slash-commands`
  - `--append-system-prompt-file prompts/worker.md`
- **Headless judge and comparator flags:** `--model claude-opus-5-5 --output-format json --disable-slash-commands --append-system-prompt-file <prompt>`.
  - Judge: `--tools ""` (no tools; diffs go inline).
  - Comparator: `--tools Read Grep Glob`, with cwd set to a detached worktree at the base commit.

## Review Focus

1. **A worker call fails** (`is_error`, non-JSON stdout, nonzero exit, no file changes). The worker is marked failed with a reason and the swarm continues with the rest. Owned by Task 5 (`test_failed_worker_does_not_stop_swarm`).
2. **The judge returns invalid JSON or unknown/too many IDs.** A deterministic fallback runs (first survivors by ID; the first passing finalist wins), and `judge_fallbacks` records it. Owned by Task 5 (`test_judge_garbage_uses_fallback`).
3. **A transcript contains models outside the price table** (Explore subagents, advisor iterations, future models). Known ones are priced. Unknown ones land in `unpriced_models` with their token counts and are never silently counted as $0. Owned by Task 1 (`test_unknown_model_reported_not_zero`).
4. **Zero survivors, fewer than 3 survivors, or a refined finalist failing the re-gate.** With zero, the status is `failed`. With fewer than 3, all survivors are finalists. A finalist that fails the re-gate is reset to its pre-refinement commit and stays eligible. Owned by Task 5 (`test_zero_survivors_fails_swarm`, `test_refine_regression_reverts`).
5. **The interactive session's transcript lives under a different project directory than the cwd**, because the normal arm uses worktrees. Transcript lookup globs `~/.claude/projects/*/<session_id>.jsonl` plus `<session_id>/subagents/*.jsonl`. Owned by Task 1 (`test_finds_transcript_in_any_project_dir`).

---

## File Structure

```
~/.claude/skills/swarm-implement/
  SKILL.md                 # interactive flow; disable-model-invocation: true      (Task 8)
  swarm_cli.py             # entry: init | mark | run | compare | report           (Task 7)
  prompts/
    worker.md              # headless worker brief + definition of done            (Task 4)
    judge.md               # judge brief: shortlist / feedback / pick phases       (Task 4)
    comparator.md          # blind comparison brief + rubric                       (Task 4)
  swarm/
    __init__.py
    config.py              # model IDs, defaults, paths                            (Task 1)
    costs.py               # price table, usage pricing, transcript cost slices    (Task 1)
    claude_cli.py          # run_claude() wrapper around `claude -p`, extract_json (Task 2)
    git_ops.py             # worktrees, commits, diffs                             (Task 3)
    gate.py                # touched modules, test classes, Gradle gate            (Task 3)
    cards.py               # worker report parsing, judge cards                    (Task 4)
    orchestrator.py        # swarm arm                                             (Task 5)
    compare.py             # blind comparison                                      (Task 6)
    report.py              # marks, run metadata, report + log                     (Task 7)
  tests/
    fakes/fake_claude.py   # scripted stand-in for the claude binary               (Task 2)
    fakes/fake_gradlew     # logs args, exit code from env                         (Task 3)
    helpers.py             # temp git repo builder                                 (Task 3)
    test_costs.py  test_claude_cli.py  test_gate.py  test_cards.py
    test_orchestrator.py  test_compare.py  test_report.py  test_skill.py
```

**Run directory** (`~/.claude/swarm-runs/<run_id>/`, where `run_id` = `YYYYMMDD-HHMMSS-<issue-number>`):
- `run.json` = `{run_id, repo, base_sha, issue_ref, session_id, normal_branch|null}`
- `marks.json` = `{start, swarm_started, ready}` (ISO-8601 UTC)
- `issue.md`, `qa.md`
- `worktrees/wNN/`, `worktrees/base/`, `worktrees/normal/`
- `swarm_result.json`, `compare_result.json`, `report.json`

---

### Task 1: Config and cost accounting

**Files:**
- Create: `swarm/__init__.py` (empty), `swarm/config.py`, `swarm/costs.py`
- Test: `tests/test_costs.py` (with inline JSONL fixtures written to temp dirs)

**Interfaces:**
- Produces:
  - `config.WORKER_MODEL = "claude-haiku-5-5"`, `config.JUDGE_MODEL = "claude-opus-5-5"`, `config.COMPARATOR_MODEL = "claude-opus-5-5"`
  - `config.DEFAULT_WORKERS = 10`, `config.FINALISTS = 3`
  - `config.RUNS_ROOT = Path.home()/".claude"/"swarm-runs"`, `config.PROJECTS_ROOT = Path.home()/".claude"/"projects"`
  - `config.SKILL_DIR = Path(__file__).resolve().parent.parent`
  - `costs.price_usage(model: str, usage: dict) -> float | None` (returns `None` for an unknown model)
  - `costs.session_cost(session_id: str, start: datetime, end: datetime, projects_root: Path = config.PROJECTS_ROOT) -> SessionCost`
  - `@dataclass SessionCost(total_usd: float, by_model: dict[str, float], unpriced_models: dict[str, int], requests: int)`. `unpriced_models` maps model to total tokens.

- [ ] **Step 1: Write the failing tests**
  - `test_price_usage_opus`: `price_usage("claude-opus-5-5", {"input_tokens": 1_000_000, "output_tokens": 1_000_000})` returns `24.00`.
  - `test_price_usage_cache_split`: Sonnet 5.5 with `cache_creation={"ephemeral_5m_input_tokens": 1_000_000, "ephemeral_1h_input_tokens": 1_000_000}` and `cache_read_input_tokens=1_000_000` returns `2.50 + 4.00 + 0.10`.
  - `test_haiku_long_context_tier`: Haiku 5.5 with `input_tokens=50_000, cache_read_input_tokens=60_000, output_tokens=1_000_000` uses long rates: output costs `2.50`.
  - `test_haiku45_dated_id`: `price_usage("claude-haiku-4-5-20251001", {"output_tokens": 1_000_000})` returns `5.00`.
  - `test_dedupes_by_request_id`: three assistant entries with the same `requestId` and identical usage are counted once.
  - `test_iterations_summed_per_model`: an entry whose `usage.iterations` holds a `message` (no model, so it uses the entry's model) plus an `advisor_message` with `"model": "claude-opus-5-5"` is priced as the sum of both.
  - `test_time_window`: entries before `start` or after `end` are excluded.
  - `test_includes_subagents`: an entry in `<session_id>/subagents/agent-x.jsonl` is included.
  - `test_finds_transcript_in_any_project_dir`: the transcript lives in `projects/-other-dir/<sid>.jsonl` and is still found.
  - `test_unknown_model_reported_not_zero`: model `claude-future-9` puts its token count in `unpriced_models["claude-future-9"]`. Its cost is excluded from `total_usd`.

- [ ] **Step 2: Run the tests and verify they fail.** Run: `python3 -m unittest tests.test_costs -v`. Expected: ImportError.

- [ ] **Step 3: Implement `config.py` and `costs.py`**
  - **Cache writes:** when `cache_creation` has the 5m/1h split, use it. Otherwise treat `cache_creation_input_tokens` as 5m.
  - **Haiku 5.5 long tier:** applies when `input + cache_read + cache_creation > 100_000`.
  - **Transcript entries:** only `type == "assistant"` lines with `message.usage` count.
  - **Dedupe:** by `requestId`.
  - **Iterations:** if `usage.iterations` has more than one element, price each iteration (using `iteration["model"]` or the entry's `message.model`). Otherwise price the top-level usage.
  - **Timestamps** are parsed with `datetime.fromisoformat(ts.replace("Z", "+00:00"))`.

- [ ] **Step 4: Run the tests and verify they pass.** Run: `python3 -m unittest tests.test_costs -v`. Expected: all OK.

- [ ] **Step 5: Commit**
  ```bash
  cd ~/.claude && git add skills/swarm-implement && git commit -m "feat(swarm): cost accounting from transcripts and price table"
  ```

### Task 2: `claude -p` wrapper and fake binary

**Files:**
- Create: `swarm/claude_cli.py`, `tests/fakes/fake_claude.py` (executable, `#!/usr/bin/env python3`)
- Test: `tests/test_claude_cli.py`

**Interfaces:**
- Consumes: none.
- Produces:
  - `@dataclass ClaudeResult(text: str, session_id: str | None, cost_usd: float, is_error: bool, error: str | None)`
  - `claude_cli.run_claude(prompt: str, *, model: str, cwd: Path, system_prompt_file: Path, tools: list[str] | None = None, allowed_tools: list[str] | None = None, disallowed_tools: list[str] | None = None, permission_mode: str | None = None, resume: str | None = None, max_budget_usd: float | None = None, timeout_s: int = 3600) -> ClaudeResult`
    - `tools=[]` emits `--tools ""`.
    - The binary is `os.environ.get("SWARM_CLAUDE_BIN", "claude")`.
    - Always passes `-p <prompt> --model <model> --output-format json --disable-slash-commands --append-system-prompt-file <file>`.
    - Never raises on CLI failure. It returns `is_error=True` with `error` set (timeout, nonzero exit with unparseable stdout, or the JSON's `is_error`).
    - stdout may be a JSON object or a JSON list of events; take the last element with `type == "result"`.
  - `claude_cli.extract_json(text: str) -> dict | None`: the last fenced ```` ```json ```` block, or else the last balanced `{...}` that parses; `None` otherwise.
  - **The fake binary's contract**, also used by Tasks 5 and 6:
    - Rules come from the file at `$FAKE_CLAUDE_RULES`: a JSON list of `{"match": str, "result": str, "cost": float, "is_error": bool, "write": {relpath: content}, "exit": int}`.
    - The first rule whose `match` is a substring of the prompt or of the system-prompt file's basename wins.
    - `write` creates files relative to the cwd.
    - Each call appends `{"argv": [...], "cwd": str, "prompt": str}` to `$FAKE_CLAUDE_LOG`.
    - It prints `{"type": "result", "result", "session_id", "total_cost_usd", "is_error"}`. `session_id` is the `--resume` value if given, else `"sess-<uuid4>"`.

- [ ] **Step 1: Write the failing tests**
  - `test_parses_result_object`: returns text, session ID and cost from the fake.
  - `test_parses_event_list`: the fake rule emits a list of events (support `"raw_stdout"` in a rule), and the wrapper picks the `type == "result"` element.
  - `test_flags_passed`: the logged argv contains `--model claude-haiku-5-5`, `--disable-slash-commands`, `--append-system-prompt-file`, and, for `tools=[]`, `--tools` followed by `""`.
  - `test_resume_keeps_session`: `resume="sess-1"` adds `--resume sess-1` to argv and the result has `session_id == "sess-1"`.
  - `test_cli_error_not_raised`: a rule with `exit: 2` and non-JSON stdout gives `is_error=True`.
  - `test_extract_json_fenced_and_bare`: covers a fenced block, a bare trailing object, and garbage returning `None`.

- [ ] **Step 2: Run the tests and verify they fail.** Run: `python3 -m unittest tests.test_claude_cli -v`. Expected: ImportError.

- [ ] **Step 3: Implement `run_claude`, `extract_json` and `fake_claude.py`** per the interfaces above.

- [ ] **Step 4: Run the tests and verify they pass.** Expected: all OK.

- [ ] **Step 5: Commit.** Message: `feat(swarm): claude -p wrapper with fake binary for tests`.

### Task 3: Git operations and the Gradle gate

**Files:**
- Create: `swarm/git_ops.py`, `swarm/gate.py`, `tests/helpers.py`, `tests/fakes/fake_gradlew` (executable sh)
- Test: `tests/test_gate.py`

**Interfaces:**
- Produces:
  - `git_ops.create_worktree(repo: Path, path: Path, branch: str | None, base: str) -> None`. With `branch`, it creates a new branch at `base`; with `None`, it creates a detached worktree.
  - `git_ops.commit_all(worktree: Path, message: str) -> str | None`. Returns the new SHA, or `None` if nothing changed.
  - `git_ops.reset_hard(worktree: Path, sha: str) -> None`
  - `git_ops.diff(worktree: Path, base: str) -> str`, `git_ops.diffstat(worktree: Path, base: str) -> str`, `git_ops.changed_files(worktree: Path, base: str) -> list[str]`
  - `git_ops.remove_worktree(repo: Path, path: Path, delete_branch: str | None = None) -> None`
  - `gate.touched_modules(worktree: Path, files: list[str]) -> list[str]`: for each changed `.java` file, the nearest ancestor directory (relative to the worktree, `"."` for the root) containing `build.gradle` or `build.gradle.kts`. Sorted and unique.
  - `gate.test_classes(files: list[str]) -> dict[str, list[str]]`: maps module to the FQNs of changed files under `src/test/java/` whose name ends in `Test.java`, `Tests.java` or `IT.java`.
  - `@dataclass GateResult(passed: bool, reason: str | None, commands: list[list[str]], log_tail: str)`
  - `gate.run_gate(worktree: Path, base: str, gradle: list[str] | None = None, timeout_s: int = 1800) -> GateResult`
    - `gradle` defaults to `["./gradlew", "-q", "--console=plain"]`.
    - For each touched module, it runs `gradle + ["-p", module, "test", "--tests", fqn, ...]` if the module has test classes, else `gradle + ["-p", module, "compileTestJava"]`.
    - Commands run sequentially.
    - It fails with the reason `"no tests added"` when there are no test classes at all, `"no java changes"` when nothing was touched, or `"command failed: <cmd>"` on a nonzero exit or a timeout.
    - `log_tail` holds the last 50 lines of combined output.
  - `tests/helpers.make_repo(tmp: Path) -> Path`: an initialised git repo with one commit, `build.gradle` at the root and in `mod-a/`, and `fake_gradlew` copied in as `./gradlew`. The fake appends its args to `$FAKE_GRADLE_LOG` and exits with `${FAKE_GRADLE_EXIT:-0}`.

- [ ] **Step 1: Write the failing tests**
  - `test_touched_modules_nearest_build_file`: `mod-a/src/main/java/x/A.java` maps to `["mod-a"]` and `src/main/java/R.java` maps to `["."]`. `README.md` is ignored.
  - `test_test_classes_fqn`: `mod-a/src/test/java/io/x/FooTest.java` maps to `{"mod-a": ["io.x.FooTest"]}`, and `FooHelper.java` is excluded.
  - `test_gate_passes_runs_targeted_tests`: a change in main and test code in `mod-a` makes the gate pass, with exactly one command whose args contain `-p mod-a test --tests io.x.FooTest`.
  - `test_gate_fails_without_tests`: a main-code change only gives `passed=False, reason="no tests added"`.
  - `test_gate_fails_on_gradle_error`: with `FAKE_GRADLE_EXIT=1`, the reason starts with `"command failed"`.
  - `test_worktree_commit_reset_roundtrip`: `create_worktree`, write a file, `commit_all` returns a SHA, a second `commit_all` returns `None`, and `reset_hard` back to `base` makes `changed_files` empty.

- [ ] **Step 2: Run the tests and verify they fail.** Run: `python3 -m unittest tests.test_gate -v`.

- [ ] **Step 3: Implement** `git_ops.py` (`subprocess.run(["git", "-C", ...], check=True)`), `gate.py`, `helpers.py` and `fake_gradlew`. Base the diff on `git diff --name-only <base>`, which includes uncommitted changes in the worktree.

- [ ] **Step 4: Run the tests and verify they pass.**

- [ ] **Step 5: Commit.** Message: `feat(swarm): worktree helpers and targeted Gradle gate`.

### Task 4: Prompts and judge cards

**Files:**
- Create: `prompts/worker.md`, `prompts/judge.md`, `prompts/comparator.md`, `swarm/cards.py`
- Test: `tests/test_cards.py`

**Interfaces:**
- Produces:
  - `cards.parse_worker_report(text: str) -> dict` returns the keys `approach, files_changed, tests_added, test_result, known_gaps`. It uses `claude_cli.extract_json`. If parsing fails, it returns `{"approach": <last 1500 chars of text>, ...others "unknown"}` with `"parsed": False`.
  - `cards.build_card(worker_id: str, report: dict, diffstat: str, gate: GateResult) -> str`: a compact Markdown block headed `### <worker_id>`, at most 2,500 characters (truncate the approach first).
  - **Judge response contracts** (the JSON the judge must return in each phase, quoted in `judge.md`):
    - shortlist: `{"finalists": ["wNN", ...]}`
    - feedback: `{"feedback": {"wNN": "text", ...}}`
    - pick: `{"winner": "wNN", "rationale": "text"}`
  - **Comparator contract** (`comparator.md`): `{"winner": "A"|"B"|"tie", "scores": {"A": {"correctness": 1-5, "backwards_compatibility": 1-5, "test_quality": 1-5, "conventions": 1-5}, "B": {...}}, "rationale": "text"}`

**What each prompt must contain.** The implementer writes the text; keep it domain-neutral, with no algorithm or domain hints.
- **`worker.md`:**
  - You are running headless. Nobody will answer questions, so do not ask any.
  - Do not delegate or spawn agents, and do not use skills.
  - Implement the issue in the current directory; the user's clarifications follow it.
  - Definition of done:
    - the touched modules compile;
    - you add tests that cover the issue;
    - you run them with `./gradlew -p <module> test --tests <FQN>` (never full suites, never Maven);
    - you do not commit.
  - End with exactly one fenced `json` block containing the five report keys.
  - On a refinement turn, apply the judge's feedback, re-run your tests, and end with the same block.
- **`judge.md`:**
  - You are the single judge of a swarm. Reply with exactly one fenced `json` block per message, matching the phase named in the message.
  - Shortlist from the cards, picking at most N, where N is given in the message.
  - The feedback phase receives full diffs. Give each finalist actionable gaps, including test quality (passing tests written by the worker prove little), and ideas to borrow from the other finalists.
  - The pick phase receives the refined diffs and gate results.
- **`comparator.md`:**
  - You compare two anonymous solutions, A and B, to the same issue, against the rubric (correctness, backwards compatibility, test quality, fit with codebase conventions).
  - You may read the base codebase with Read/Grep/Glob.
  - Judge only the diffs given. Ignore length and order.
  - End with one fenced `json` block per the contract.

- [ ] **Step 1: Write the failing tests**
  - `test_parse_report_ok`: text plus a fenced JSON block gives the five keys and `parsed` is True.
  - `test_parse_report_garbage`: `parsed` is False and the approach holds the text tail.
  - `test_card_truncated`: a 10,000-character approach gives a card of at most 2,500 characters that still contains `### w03` and the gate's pass/fail line.
  - `test_prompts_exist_and_mention_contract`: every prompt file exists. `worker.md` contains `--tests` and `json`; `judge.md` contains `finalists`, `feedback` and `winner`; `comparator.md` contains `backwards_compatibility`.

- [ ] **Step 2: Run the tests and verify they fail.**

- [ ] **Step 3: Implement** `cards.py` and write the three prompts.

- [ ] **Step 4: Run the tests and verify they pass.**

- [ ] **Step 5: Commit.** Message: `feat(swarm): worker/judge/comparator prompts and judge cards`.

### Task 5: Swarm orchestrator

**Files:**
- Create: `swarm/orchestrator.py`
- Test: `tests/test_orchestrator.py`

**Interfaces:**
- Consumes: `run_claude`, `extract_json` (Task 2); `git_ops.*`, `run_gate`, `GateResult` (Task 3); `parse_worker_report`, `build_card` (Task 4); `config.*` (Task 1).
- Produces: `orchestrator.run_swarm(run_dir: Path, workers: int = config.DEFAULT_WORKERS, parallel: int | None = None, budget_usd: float | None = None, gradle: list[str] | None = None) -> dict`. It writes the same dict to `run_dir/"swarm_result.json"`:
  ```
  {"status": "ok"|"failed", "reason": str|null, "winner": "wNN"|null, "winner_branch": str|null,
   "cost_usd": float, "calls": int, "judge_session_id": str|null, "judge_fallbacks": [str],
   "workers": [{"id", "branch", "session_id", "cost_usd", "error", "gate": {"passed", "reason"},
                "finalist": bool, "refined": bool, "refined_gate": {...}|null, "pre_refine_sha": str|null}]}
  ```

**Flow:**
1. Read `run.json` (`repo`, `base_sha`, `run_id`), `issue.md` and `qa.md`. If `qa.md` is missing, raise `FileNotFoundError`.
2. Worker IDs are `w01..wNN`. Each worker gets the branch `swarm/<run_id>/wNN` and the worktree `run_dir/worktrees/wNN`.
3. **Worker calls:** run in a `ThreadPoolExecutor(parallel or workers)`, using the worker flags from Global Constraints. The prompt is `issue.md + "\n\n## Clarifications\n" + qa.md`.
4. **Budget:** track the cumulative cost. Pass `max_budget_usd = remaining` when a budget is set, and once it's exhausted, start no new calls.
5. **After each worker:** `commit_all` (record the SHA as `pre_refine_sha`), then gate it sequentially with `run_gate`.
6. **Zero survivors:** status `failed` with the reason `"no worker passed the gate"`. Skip the judge.
7. **Judge call 1 (shortlist):** the cards of all survivors, plus `N = min(3, survivors)`.
   - Validation: the IDs must be a subset of the survivors, unique, and at most N. Fewer than N valid IDs are topped up with the lowest unchosen survivor IDs.
   - Fallback: the first N survivors by ID, with a note appended to `judge_fallbacks`.
8. **Judge call 2:** `resume` = the judge session, with the finalists' full diffs. Missing feedback for a finalist means it gets an empty string and a fallback note.
9. **Refine:** resume each finalist's worker session (cwd = its worktree) with its feedback, in parallel. Then `commit_all` and gate again.
   - If the re-gate fails, `reset_hard(pre_refine_sha)` and keep the finalist, eligible with its original gate result.
   - A failed refinement call counts the same as a failed re-gate.
10. **Judge call 3 (pick):** resume with each finalist's current diff and gate result. If the winner isn't a valid finalist, fall back to the first finalist by ID.
11. **Cleanup:** remove every worktree. Delete the branches of non-winners; keep the winner's branch.

- [ ] **Step 1: Write the failing tests.** Use `make_repo` plus `fake_claude`. The fake's `write` rules create `mod-a/src/main/java/x/A.java` and `mod-a/src/test/java/io/x/ATest.java`.
  - `test_happy_path_ten_workers`: produces 10 worker calls, 3 judge calls in a single session (log: calls 2 and 3 carry `--resume <judge session>`), 3 refinement calls with `--resume <worker session>`, `status == "ok"`, a winner among the finalists, and `cost_usd` equal to the sum of the fake costs. The winner branch exists and the loser branches do not.
  - `test_worker_flags`: every worker argv contains `claude-haiku-5-5`, `--disallowedTools`, `Agent` and `--permission-mode acceptEdits`. Judge argv contains `claude-opus-5-5` and `--tools`.
  - `test_failed_worker_does_not_stop_swarm`: 2 of 4 workers have `is_error` rules, so 2 workers are recorded with `error` set and the run is still `ok`.
  - `test_zero_survivors_fails_swarm`: with `FAKE_GRADLE_EXIT=1`, the status is `failed`, the reason is `"no worker passed the gate"`, and no judge calls are made.
  - `test_judge_garbage_uses_fallback`: the judge returns non-JSON, so `judge_fallbacks` is non-empty and the run still picks a winner.
  - `test_refine_regression_reverts`: the refinement rule writes a file that makes the fake Gradle fail (fake_gradlew exits 1 if `BROKEN` exists in the cwd), so the finalist's HEAD equals its `pre_refine_sha` and it stays eligible.
  - `test_fewer_than_three_survivors`: 2 workers, so the shortlist message says `N=2` and both are finalists.
  - `test_missing_qa_raises`

- [ ] **Step 2: Run the tests and verify they fail.**

- [ ] **Step 3: Implement `run_swarm`** per the flow.

- [ ] **Step 4: Run the tests and verify they pass.** Also run the full suite: `python3 -m unittest discover -s tests -v`.

- [ ] **Step 5: Commit.** Message: `feat(swarm): orchestrator with single resumed judge session and refinement round`.

### Task 6: Blind comparison

**Files:**
- Create: `swarm/compare.py`
- Test: `tests/test_compare.py`

**Interfaces:**
- Consumes: `run_claude`, `extract_json`, `git_ops.*`, `run_gate`, `config.COMPARATOR_MODEL`.
- Produces: `compare.run_compare(run_dir: Path, normal_branch: str, rng: random.Random | None = None, gradle: list[str] | None = None) -> dict`. It writes the same dict to `run_dir/"compare_result.json"`:
  ```
  {"verdict": "swarm"|"normal"|"tie"|"no_contest", "normal_gate": {"passed", "reason"},
   "runs": [{"labels": {"A": "swarm"|"normal", "B": ...}, "winner_label": "A"|"B"|"tie"|null,
             "winner_arm": "swarm"|"normal"|"tie"|null, "scores": {...}|null}],
   "cost_usd": float}
  ```

**Flow:**
1. Write `normal_branch` into `run.json`.
2. **No swarm winner:** if `swarm_result.json` has `status != "ok"`, the verdict is `no_contest` and no comparator calls are made.
3. **Gate the normal arm:** gate `normal_branch` in a detached worktree at `run_dir/worktrees/normal`, and record the result.
4. **Comparator workspace:** create a detached worktree at `base_sha` in `run_dir/worktrees/base`. This is the comparator's cwd, with `--tools Read Grep Glob`.
5. **Two runs:** the first labelling comes from `rng.random() < 0.5`; the second swaps it. The prompt contains `issue.md`, `qa.md`, `## Solution A` with its diff, and `## Solution B` with its diff. Branch names never appear in the prompt.
6. **Verdict:**
   - both runs name the same arm: that arm;
   - otherwise: `tie`;
   - a run with unparseable JSON has `winner_arm = null` and the verdict is `tie`.
7. **Cleanup:** remove both worktrees.

- [ ] **Step 1: Write the failing tests**
  - `test_labels_swapped_and_blind`: there are two comparator calls whose label mappings are opposite. Neither prompt contains `swarm/` or the normal branch name.
  - `test_consistent_winner`: the fake answers in terms of content (rules match on a marker string that only the swarm diff contains, and reply with whichever label holds it), so the verdict is `swarm`.
  - `test_disagreement_is_tie`: both runs answer `"A"`, so the verdict is `tie`.
  - `test_no_contest_when_swarm_failed`: no comparator calls are made.
  - `test_normal_branch_gated`: `normal_gate` is present, and the fake Gradle log shows a gate run in `worktrees/normal`.

- [ ] **Step 2: Run the tests and verify they fail.**

- [ ] **Step 3: Implement `run_compare`.**

- [ ] **Step 4: Run the tests and verify they pass.**

- [ ] **Step 5: Commit.** Message: `feat(swarm): blind swapped-order comparison`.

### Task 7: CLI, marks and the report

**Files:**
- Create: `swarm/report.py`, `swarm_cli.py`
- Test: `tests/test_report.py`

**Interfaces:**
- Consumes: `session_cost` (Task 1), `run_swarm` (Task 5), `run_compare` (Task 6).
- Produces:
  - `report.init_run(repo: Path, issue_ref: str, session_id: str, runs_root: Path = config.RUNS_ROOT, fetch_issue=<default gh fetch>) -> Path`
    - Creates the run directory.
    - Writes `issue.md` from `gh issue view <ref> --json number,title,body,url,comments` (run in `repo`): title, URL, body, and comments in order.
    - Writes `run.json` with `base_sha` = `git rev-parse HEAD` and `marks.json` with `start`.
    - Returns the run directory.
    - `fetch_issue` is injectable for tests.
  - `report.mark(run_dir: Path, name: Literal["swarm_started", "ready"], now: datetime | None = None) -> None`
  - `report.build_report(run_dir: Path, projects_root: Path = config.PROJECTS_ROOT, log_path: Path = config.RUNS_ROOT/"log.jsonl") -> dict`
    - Writes `report.json` and appends one line to `log_path`.
    - The dict holds: `run_id`, `issue_ref`, `verdict`, `normal_gate`, `swarm_status`, `winner_branch`, `normal_branch`, and `costs = {"shared_understanding", "normal_arm", "swarm_arm", "comparison", "unpriced_models"}`.
    - Normal arm: `session_cost(session_id, swarm_started, ready)`. Shared: `session_cost(session_id, start, swarm_started)`. Swarm arm: `swarm_result.cost_usd`. Comparison: `compare_result.cost_usd`.
    - It raises if `ready` or `swarm_started` is missing.
  - `report.render_markdown(report: dict) -> str`: a table of the four cost lines, then the verdict, both branches, and any unpriced models. It always includes one line noting that the shared understanding cost is charged to neither arm.
  - **`swarm_cli.py` subcommands.** It inserts its own directory into `sys.path`. Each subcommand prints a single result line or Markdown:
    - `init --issue REF [--repo .]`, which reads the session from `$CLAUDE_CODE_SESSION_ID` (error if unset) and prints the run directory;
    - `mark --run-dir D NAME`;
    - `run --run-dir D [--workers N] [--parallel N] [--budget-usd X]`, which prints a one-line summary;
    - `compare --run-dir D --normal-branch B`;
    - `report --run-dir D`, which prints the Markdown.

- [ ] **Step 1: Write the failing tests**
  - `test_init_creates_run_dir`: uses a fake `fetch_issue` and a temp repo. Checks that `run.json` has `base_sha` equal to the repo's HEAD, and that `issue.md` contains the title and a comment.
  - `test_mark_and_cost_slices`: a transcript fixture with requests at t0 + 1 minute (before `swarm_started`) and t0 + 10 minutes (after). The first is priced into `shared_understanding`, the second into `normal_arm`.
  - `test_report_appends_log_line`: two `build_report` calls add two lines to `log_path`.
  - `test_report_requires_ready_mark`: raises `ValueError`.
  - `test_markdown_mentions_shared_not_charged`: the Markdown contains "charged to neither arm".
  - `test_cli_init_requires_session_env`: running the CLI with `CLAUDE_CODE_SESSION_ID` unset exits nonzero.

- [ ] **Step 2: Run the tests and verify they fail.**

- [ ] **Step 3: Implement `report.py` and `swarm_cli.py`.**

- [ ] **Step 4: Run the tests and verify they pass.** Run the full suite.

- [ ] **Step 5: Commit.** Message: `feat(swarm): CLI, timestamps and cost report`.

### Task 8: The skill (`SKILL.md`)

**Files:**
- Create: `SKILL.md`
- Test: `tests/test_skill.py`

**Interfaces:**
- Consumes: the `swarm_cli.py` subcommands (Task 7).

**Frontmatter:**
```yaml
---
name: swarm-implement
description: Experimental. Implement a GitHub issue twice — the normal planner/executor flow and a Haiku 5.5 swarm with one Opus judge — then compare both blind and report cost per arm. Only runs when the user invokes /swarm-implement.
disable-model-invocation: true
---
```

**The body instructs the interactive session, in order:**
1. **Set up the run.** `python3 ~/.claude/skills/swarm-implement/swarm_cli.py init --issue <arg>` from the target repo root. Keep the printed run directory. Confirm the base commit with the user, because both arms branch from it.
2. **Clarify (shared phase).** Run superpowers `brainstorming` on the issue as normal. Once the user's clarifying questions about *what* is wanted are answered, and **before** laying out approaches:
   - write `qa.md` in the run directory with each question and the user's answer verbatim;
   - run `mark --run-dir D swarm_started`;
   - start `run --run-dir D` with Bash `run_in_background: true`.
3. **Normal arm.** Continue the user's real flow unchanged on its own branch from the base commit: brainstorming, writing-plans, subagent-driven-development (`implementer`, per-task reviewers), the final review and its fixes. The swarm must not influence it: don't read the swarm's worktrees or results until step 5.
4. **Ready for PR.** When the final review's fixes are in, run `mark --run-dir D ready`.
5. **Compare.** Wait for the background swarm to finish (it notifies the session). Then run `compare --run-dir D --normal-branch <branch>` and `report --run-dir D`.
6. **Report.** Show the user the report Markdown verbatim and the two branch names. Don't summarise the verdict away, and recommend spot-checking it.

**Guardrails stated in the body:**
- This skill doesn't change the user's normal workflow outside this invocation.
- Don't touch `~/.claude/agents`.
- If `init` fails because `CLAUDE_CODE_SESSION_ID` is unset, stop and tell the user. Don't guess the session.

- [ ] **Step 1: Write the failing test.** `test_skill_frontmatter`: parse the frontmatter between the `---` lines. Assert `name == "swarm-implement"` and `disable-model-invocation: true`, that the body mentions `swarm_started`, `run_in_background` and `ready` in that order, and that no file exists at `~/.claude/agents/swarm*`.

- [ ] **Step 2: Run the test and verify it fails.**

- [ ] **Step 3: Write `SKILL.md`** per the above.

- [ ] **Step 4: Run the full suite and verify it passes.** Run: `cd ~/.claude/skills/swarm-implement && python3 -m unittest discover -s tests -v`. Expected: all OK.

- [ ] **Step 5: Commit.** Message: `feat(swarm): /swarm-implement skill`.

---

## After implementation (with the user, not part of execution)

The first real run is user-gated, because it spends money and needs a real issue. Run it with `--workers 2` and confirm three things:
1. In camunda/camunda, does `./gradlew -p <module> test --tests X` work? If it doesn't, report it as a **Gradle finding**; don't switch to Maven.
2. Do headless workers stay non-interactive under the user-level CLAUDE.md, without trying to delegate or brainstorm?
3. Does the transcript-priced normal-arm cost look plausible next to the status line's session cost?
