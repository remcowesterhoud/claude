---
name: swarm-implement
description: Experimental. Implement a GitHub issue twice — the normal planner/executor flow and a Haiku 5.5 swarm with one Opus judge — then compare both blind and report cost per arm. Only runs when the user invokes /swarm-implement.
disable-model-invocation: true
---

# swarm-implement

An experiment. Your normal planner/executor flow implements the issue while a background Haiku swarm implements the same issue. Afterwards both results are compared blind and cost is reported per arm. Invoked as `/swarm-implement <issue> [--workers N] [--budget-usd X] [--parallel N]`.

`CLI` below means `python3 ~/.claude/skills/swarm-implement/swarm_cli.py`. `D` is the run directory printed by `init`.

## Guardrails

- This changes nothing about the user's normal workflow outside this invocation.
- Do not create or touch anything in `~/.claude/agents`.
- Do not restate, shorten or alter the procedures of the superpowers skills below. Only sequence them.
- The swarm must not influence the normal arm. Do not read `D/worktrees/`, `swarm_result.json` or any swarm output until step 5.

## 1. Set up the run

From the target repo root: `CLI init --issue <issue>`. Keep the printed run directory `D`.

- If `init` fails because `CLAUDE_CODE_SESSION_ID` is unset, stop and tell the user. Do not guess the session.
- Read `base_sha` from `D/run.json` and confirm that commit with the user. Both arms branch from it.

## 2. Clarify (shared phase)

Run superpowers `brainstorming` on the issue (`D/issue.md` has the fetched text) as normal. The shared phase ends once the user's clarifying questions about *what* is wanted are answered, and **before** you lay out approaches. At that point:

1. Write `D/qa.md`: each clarifying question you asked and the user's answer, verbatim.
2. `CLI mark --run-dir D swarm_started`
3. Start the swarm detached, with a normal foreground Bash call: `CLI run --run-dir D --detach`. It returns at once with `started pid=<pid> log=D/run.log` while the swarm keeps running in its own session. Add `--workers N`, `--budget-usd X` and/or `--parallel N` only if the user passed them in the invocation args. Do not use `run_in_background`.
4. Tell the user, one line each:
   - Don't `/clear` or switch sessions mid-run: the normal-arm cost slice is tied to this session ID.
   - `--budget-usd` is a soft cap: each parallel call may use the full remaining budget.
   - `--parallel` limits concurrent workers (default: the lower of `--workers` and 3).

## 3. Normal arm

Create a branch for the normal arm from `base_sha`, then continue the user's real flow unchanged: finish `brainstorming`, `writing-plans`, `subagent-driven-development` (the `implementer` agent with per-task reviewers), then the final whole-branch review and its fixes. Plan approval stays with the user. Never auto-approve.

## 4. Ready for PR

When the final review's fixes are in: `CLI mark --run-dir D ready`.

## 5. Compare

First wait for the swarm to finish: use the Monitor tool with an until-loop that waits until `test -f D/swarm_result.json` (also stop waiting if the process in `D/run.pid` has died without writing it, e.g. `kill -0 $(cat D/run.pid)` fails; the report then shows the swarm cost as unknown). The file is written whatever the outcome short of a hard kill: `status` is `ok`, `failed` or `crashed`. Whatever the status, continue with compare and report.

1. `CLI compare --run-dir D --normal-branch <normal branch> --detach` as a normal foreground Bash call, then wait with Monitor until `test -f D/compare_result.json` (same pid fallback with `D/compare.pid`).
2. `CLI report --run-dir D`. Run `report` exactly once per run, because every call appends a line to `~/.claude/swarm-runs/log.jsonl`.

## 6. Report

Show the user the report Markdown verbatim, plus the two branch names (normal arm, swarm winner). The swarm winner branch is in `D/swarm_result.json` (`winner_branch`); there is none unless `status` is `ok`. Do not summarise the verdict away. Recommend spot-checking it, as the comparator is itself a model.
