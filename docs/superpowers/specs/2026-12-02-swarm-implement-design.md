# Swarm Implement: Design

**Date:** 2026-12-02
**Status:** Draft, awaiting approval

## Intent

Find out whether a swarm of cheap Haiku 5.5 workers with one Opus judge can implement GitHub issues at **lower cost without losing quality**, compared to the current flow (Opus plans → user approves → `implementer` on Sonnet executes).

It's an experiment. Every swarm run is therefore also a measurement: it runs the current flow on the same issue, compares both results blind, and reports exact cost per arm.

## Goals

- A single explicit command, `/swarm-implement <issue>`, runs the whole experiment end-to-end. The only human steps are the ones the normal arm's real flow already has: clarifying questions and plan approval.
- Exact USD cost per arm (swarm vs normal), not estimates.
- An independent, blind quality verdict on the two results.

## Non-goals

- Replacing the current planner/executor workflow. It stays the default and is unchanged.
- Productionising the swarm (PR creation, merging, CI integration). The output is two branches and a report.
- Tuning prompts per domain. Workers get the issue and a generic definition of done.

## Anti-goals (failure even if it "works")

- **The swarm triggers without being explicitly invoked.** This includes Claude choosing the swarm agents on its own during normal work.
- **The normal arm deviates from the real flow** (e.g. plan auto-approved), which would make the comparison meaningless.
- **Self-reported worker results are trusted** without re-verification.
- **Cost numbers mix the arms.**

## Constraints

- **Target repo:** camunda/camunda, a large monorepo. **Builds use Gradle** (`./gradlew`), never Maven, per `user_build_tool.md`. Ten worktrees and parallel builds are heavy on the local machine.
- **Pricing (checked 2026-12-02, USD per MTok):** Haiku 5.5 $0.10 in / $0.50 out ($0.50/$2.50 when a request's prompt is over 100k tokens). Sonnet 5.5 $2/$10. Opus 5.5 $4/$20.
- **Model ID:** workers must pin `claude-haiku-5-5`, not the `haiku` alias, which might resolve to Haiku 4.5 at only 2× cheaper.
- **Global config:** everything lives in user-level `~/.claude` so it works in any repo.

## Approaches considered

1. **Where the swarm starts.**
   - *From the approved plan* (replace only the implementer step): like-for-like, small worker contexts, but low variety between workers.
   - *From the raw issue* (replace planning and implementing): more variety, no Opus planning cost, but workers explore the monorepo themselves and likely exceed 100k tokens (≈4× saving, not 20×).
   - **Chosen: from the raw issue.** User: a 4× saving is already significant.
2. **How finalists are chosen.**
   - *Workers vote on each other:* about 90 diff reads, self-preference bias, weakest judge.
   - *Mechanical ranking on diff size and similar:* cheap but says little about quality.
   - **Chosen: a mechanical gate, then the Opus judge shortlists from compact cards.**
3. **How the arms run and are costed.**
   - *Everything in one interactive session:* costs mix (Opus appears in both arms), so only estimates are possible.
   - **Chosen: the swarm arm and the comparison run as headless `claude -p` runs.** Each reports its own exact cost; the interactive session holds only the normal arm. User accepted not being able to step into the swarm mid-run.

## The design (decided)

### Opt-in mechanism
- New user-level skill `~/.claude/skills/swarm-implement/` with `disable-model-invocation: true`, so it runs only when the user types `/swarm-implement`.
- **No global agent definitions** *(Claude's call, replacing the earlier idea of `swarm-worker`/`swarm-judge` files in `~/.claude/agents/`)*. Worker, judge and comparator prompts live inside the skill directory and are passed only to the headless runs. Interactive sessions never see them, so they can't be picked for normal work.
- `implementer`, `implementer-mechanical`, `planner-executor-workflow` and `user_workflow.md` are **not modified**.

### Flow of `/swarm-implement <issue>`
The normal arm is the user's **real flow**, unchanged:
- superpowers `brainstorming` (including clarifying questions to the user);
- `writing-plans`, then the user approves the plan;
- implementation via `subagent-driven-development` with `implementer` (Sonnet) and per-task spec and quality reviewers (Sonnet);
- the final whole-branch review (`requesting-code-review`) and its fixes.

Steps:
1. **Clarify.** The normal arm's brainstorming runs in the interactive session until the user's clarifying questions are answered.
2. **Start the swarm arm** as a background run of the orchestrator script. Workers get the raw issue plus the user's clarifying answers as a Q&A list, **not** the plan. Both arms then work from the same information.
3. **Continue the normal arm** in the interactive session, at the same time: plan, approval, implementation, final review and fixes, on its own branch.
4. **Both arms stop at "ready for PR":**
   - normal arm: after the final review's fixes have landed;
   - swarm arm: when the final judge pass has picked the winner.
5. When both arms are done, **start the comparison** as a headless `claude -p` run.
6. **Report** to the user: the verdict, the cost of each arm, both branch names, and where the logs are.

### Swarm arm orchestration *(Claude's call)*
- **Orchestrator:** a deterministic script (Python, standard library), not an LLM session, so orchestration itself costs nothing.
- **Workers:** each worker is its own headless `claude -p --model claude-haiku-5-5` run in its own worktree.
- **Judge passes:** each is a headless `claude -p --model claude-opus-5-5` run.
- **Gate:** plain shell (git + Gradle).
- **Refinement:** finalists are resumed with `--resume <session_id>`.
- **Cost:** every `claude -p` call reports its own `total_cost_usd`, so the swarm arm's cost is the exact sum, with no question of whether subagent costs are included.

### Swarm arm steps
1. **Implement.** N workers (default **10**, configurable) each implement the raw issue independently in their own git worktree.
2. **Worker definition of done**, stated explicitly in the worker brief:
   - the touched modules compile;
   - tests that cover the issue are added;
   - the new and directly affected test classes are run with Gradle (`--tests` on each touched module's test task), not full module suites *(Claude's call: full suites for modules like `zeebe/engine` across 13+ gate runs aren't feasible locally; full-suite confidence comes from the comparison and from CI later)*;
   - a multi-module change does the above per touched module;
   - the worker ends with a fixed report: approach, files changed, tests added, test result, known gaps.
3. **Gate (no LLM).** The orchestrator re-runs build and tests in each worktree independently and drops failures. Self-reports are not trusted.
4. **Shortlist.** The Opus judge gets one compact card per survivor (approach summary, diff stats, gate result) and picks the **top 3**. If fewer than 3 survive, it takes all survivors.
5. **Feedback.** The judge reads the 3 finalist diffs in full. For each finalist it gives feedback on gaps, test quality (worker-written tests passing proves little), and ideas to borrow from the other finalists.
6. **Refine.** The 3 finalists' own workers are resumed with their feedback and refine their work. **One round** by default.
7. **Pick.** The re-gated, refined versions go to a final, short judge pass, which picks the winner. That winner's branch is the swarm arm's result.

**There is one judge: a single Opus session called twice.** Steps 4–5 are its first turn. Step 7 resumes the same session with `--resume`, so it remembers its own feedback. It is not a panel of judges.

### Comparison (headless)
- An independent agent, **not the judge**, gets the issue and both branches labelled A/B in random order.
- **Model: Opus 5.5, as a fresh headless run** *(Claude's call)*. It's the strongest reviewer available, and both arms include Opus judgment (planning in one, judging in the other), so any self-preference bias is roughly symmetric.
- **Before comparing, the normal arm's branch goes through the same gate** as the swarm finalists, so both are measured the same way.
- It **runs twice with the order swapped**. If the two runs disagree, the result is a tie.
- **Rubric:** correctness, backwards compatibility, test quality, fit with codebase conventions.
- Its cost is reported separately as the cost of the experiment, not added to either arm.
- The user is advised to spot-check verdicts.

### Cost accounting
- **Swarm arm:** the sum of `total_cost_usd` over all its `claude -p` calls (workers, refinements, judge passes).
- **Normal arm:** the interactive session's cost from **the moment the swarm starts** (right after the clarifying answers) up to "ready for PR".
- **Shared: understanding the issue.** The interactive session's cost from the start of `/swarm-implement` until the swarm starts. It's reported on its own line and charged to **neither** arm, because both arms use its output (the clarifying answers).
- **Comparison:** the total cost reported by its own headless run.
- **Snapshot mechanism (verify first when building):** the skill records the interactive session's cumulative cost when the swarm starts, and again at "ready for PR".
  - Whether Claude Code exposes the running session cost in a form the skill can read automatically is **unconfirmed**. Verify this before building anything else.
  - If it can't be read, the fallback is that the skill asks the user to note the session cost (for example from the status line) at those two moments.

## Left to the builder

- **Headless permissions:** `--permission-mode` / `--allowedTools` for the swarm run, scoped to its worktrees and to git/Gradle commands. Mark this as the builder's call and keep it minimal.
- **Worktree and branch naming, and cleanup:** keep the two arm branches, remove the losers.
- **Edge cases:** zero gate survivors, or a refined finalist failing the re-gate. Fall back to the best unrefined survivor, or report that the swarm failed.
- **Throttling:** limits on how many Gradle runs execute at once if the machine can't handle N in parallel.
- **Log format:** where the per-run log lives, for example one JSONL line per run with issue, costs per arm, verdict and branch names, so results can be aggregated over several issues.
- **A spend cap** on the swarm run (`--max-budget-usd`), sized from the first run's measurements.
