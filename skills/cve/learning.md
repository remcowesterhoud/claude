# CVE Assessment — Learning Protocol

Referenced by `SKILL.md` Step 0 (load), Step 7 (review and correction ledger) and Step 8 (evaluate
and persist). Goal: fewer user corrections over time, and clearer reports. Lessons and examples
inform *where to look* and *how to present*; they never decide a verdict.

## State location

`~/.claude/skills/cve/state/` — git-ignored via `/skills/cve/state/` in `~/.claude/.gitignore`,
because it holds CVE verdicts on unpatched versions and `~/.claude` has a GitHub remote. Consequence:
state is not synced across machines.

- `runs.json` — run history and counters (schema below).
- `examples/YYYY-MM-DD-<CVE>.md` — max 5 example reports (format below).
- `lessons.md` — headings `## Keep doing` and `## Avoid`; at most 25 bullets in total; each bullet
  `- <lesson> (seen N×, last YYYY-MM-DD)`. Allowed topics: search routes that worked or failed, and
  presentation. Forbidden: verdict shortcuts such as "library X is never exploitable".

### runs.json

```json
{
  "totals": {"runs": 0, "corrections": 0, "zero_change_runs": 0},
  "runs": [
    {
      "date": "2026-01-01",
      "cve": "CVE-2026-00000",
      "units": ["camunda@8.8.48", "identity@8.10.5"],
      "verdicts": {"camunda@8.8.48": "no", "identity@8.10.5": "no"},
      "change_count": 1,
      "corrections": [{"kind": "clarity", "note": "user asked whether 'No' means not exploitable"}],
      "clarifications": 0,
      "followups": ["create-fix-prs"],
      "example_action": "added",
      "evaluation": "One clarity correction; structure matches examples."
    }
  ]
}
```

- `runs` is newest last, max 20 entries (ring buffer).
- `units` are `component@version`; `verdicts` maps each unit to `yes` or `no` (exploitable).
- `corrections[].kind` is `verdict|fix-pr|patch-date|clarity|missing|format`.
- `followups` entries are `create-fix-prs`, `post-slack`, `monitor-prs`, or a short free-form slug.
- `example_action` is `"added"`, `"replaced <file>"` or `"none"`.

### examples/YYYY-MM-DD-<CVE>.md

YAML frontmatter plus the body.

```
---
date: 2026-01-01
cve: CVE-2026-00000
change_count: 1         # int
provisional: false      # true if change_count > 2
kind_tags: [library, not-affected]   # library | jdk/os | affected | not-affected
corrections: []         # short summary list, or empty
---
<the final report exactly as the user accepted it (post-correction)>
```

### Bootstrap

If the directory or any file is missing, create it with the empty defaults: `runs.json` as the
sample above with `"runs": []`, `lessons.md` with the two headings and no bullets, and an empty
`examples/` directory.

## Correction ledger (what counts as a change)

During the run keep an in-conversation ledger: `corrections` (list of `{kind, note}`, starts as
`[]`), `clarifications` (int, starts at 0), `followups` (list of strings, starts as `[]`). Append one
`corrections` entry per distinct point the user raises about the report:

- `verdict` — user disputes an exploitable/not-exploitable call.
- `fix-pr` — missed or wrongly counted fix PR.
- `patch-date` — wrong next patch, release date or support status.
- `clarity` — user asks what the report means ("so it's not exploitable, right?", "explain simpler").
- `missing` — user asks for information the report should have contained.
- `format` — layout or length complaints.

`change_count = len(corrections)`. "Looks right" / no changes = 0.

**Not scored (recorded only):** `clarifications` — answers to input-confirmation questions (typo
or bare-version checks in Input); `followups` — requested downstream work (`create-fix-prs`,
`post-slack`, `monitor-prs`, or a short free-form slug). These are inputs, not mistakes.

**Sources:** the Step 7 answer, and any later user message in the same session that corrects or
questions the report. If such a message arrives after Step 8 ran (Step 8 already ran), append the
entry to the last `runs.json` entry (update its `corrections`, `change_count` and `totals`) and
refresh `lessons.md`; do not re-rank examples.

## Example policy

Every run that reached Step 7 is eligible. Max 5 examples. Ranking key, best first: lower
`change_count`, then adds a `kind_tags` value missing from the other examples, then newer date.

- Fewer than 5 examples: add the run.
- 5 examples: replace the worst-ranked one when the run ranks strictly better. Delete the replaced
  file. Record the decision and a one-line reason in `example_action` / `evaluation`.
- **Provisional** examples (`change_count` > 2) are a reference for structure, and their
  `corrections` feed "Avoid" lessons, but they are not a stylistic gold standard. Non-provisional
  examples are the gold standard.
- Examples are format and clarity references only — never verdict precedent. No seed backfill.

## Using the learning state (Step 0 + Step 6)

Step 0 loads lessons and examples silently (do not print them). Before assembling the report in
Step 6, compare the draft with the non-provisional examples (section structure, how the
reasoning and `If affected:` text are worded, how fix-target cells read) and apply the lessons. They
inform presentation and where to search only; every verdict still comes from the code at the ref. If
a lesson conflicts with an explicit rule in `SKILL.md`, `SKILL.md` wins and the conflict is reported
in Step 8.

## End-of-run evaluation (Step 8 procedure)

Keep this cheap: no extra user questions unless a `SKILL.md` edit is proposed.

**8a Build the run entry.** Fill every `runs.json` field from the ledger and the report. If the
user never reached Step 7 (aborted), skip example handling.

**8b Evaluate.** Compare with the examples and lessons.
- Went well: zero/low corrections, structure matches the examples.
- Could be better: each ledger entry, deviations from the examples.
Write a one-sentence `evaluation`.

**8c Examples.** Apply the example policy above.

**8d Lessons and improvements.**
- A one-off issue: add or refresh a line in `lessons.md`. Respect the cap of 25 bullets: merge
  similar lines, otherwise drop the lowest-count, oldest one.
- A correction of the same `kind` + topic, or the same `followups` action, that appears >= 2 times
  across `runs` (including this run): propose a concrete `SKILL.md` edit via `AskUserQuestion` with
  options `Apply edit` / `Skip` / `Not now`. Apply with Edit only on approval. **Never edit
  `SKILL.md` without approval.**

**8e Persist and report.** Rewrite `runs.json` whole (valid JSON, ring buffer of the 20 newest runs,
update `totals`; `zero_change_runs` increments when `change_count == 0`; `corrections` total adds
this run's `change_count`). Write/delete example files and update `lessons.md`. Then print a short
end-of-run summary to the user (max 5 lines): changes requested, example action, lesson added / edit
proposed.
