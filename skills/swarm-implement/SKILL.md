---
name: swarm-implement
description: Experimental. Implement a GitHub issue twice — the normal planner/executor flow and a Haiku 5.5 swarm with one Opus judge — then compare both blind and report cost per arm. Only runs when the user invokes /swarm-implement.
disable-model-invocation: true
---

# swarm-implement

An experiment. Your normal planner/executor flow implements the issue while a background Haiku swarm implements the same issue. Afterwards both results are compared blind and cost is reported per arm. Invoked as `/swarm-implement <issue> [--workers N] [--budget-usd X]`.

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
3. Start `CLI run --run-dir D` with the Bash tool and `run_in_background: true`. Add `--workers N` and/or `--budget-usd X` only if the user passed them in the invocation args. The session is notified when it exits.

## 3. Normal arm

Create a branch for the normal arm from `base_sha`, then continue the user's real flow unchanged: finish `brainstorming`, `writing-plans`, `subagent-driven-development` (the `implementer` agent with per-task reviewers), then the final whole-branch review and its fixes. Plan approval stays with the user. Never auto-approve.

## 4. Ready for PR

When the final review's fixes are in: `CLI mark --run-dir D ready`.

## 5. Compare

Wait for the background swarm run to finish. Then:

1. `CLI compare --run-dir D --normal-branch <normal branch>`
2. `CLI report --run-dir D`. Run `report` exactly once per run, because every call appends a line to `~/.claude/swarm-runs/log.jsonl`.

## 6. Report

Show the user the report Markdown verbatim, plus the two branch names (normal arm, swarm winner). Do not summarise the verdict away. Recommend spot-checking it, as the comparator is itself a model.
