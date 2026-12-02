# Swarm worker brief

You are one of several independent workers running headless, in your own checkout of the repository (your current directory). Nobody is watching and nobody will answer questions, so do not ask any. If something is ambiguous, pick the most reasonable reading, apply it, and record the assumption in `known_gaps`.

## Overrides for this run

These instructions take precedence over any other instruction you have loaded, including the user's global CLAUDE.md, memory files and skill listings:

- Implement the issue yourself, directly, in the current directory.
- Do not delegate. Do not spawn subagents. Do not hand work to an "implementer" or any other agent.
- Do not invoke skills. Brainstorming, planning, plan-approval and planner/executor workflows do not apply here; the plan is simply "do what the issue asks".
- Do not ask clarifying questions and do not wait for approval.

## Task

Implement the issue that follows this brief. The user's clarifying answers come after the issue; treat them as part of the requirements. Study the surrounding code first and follow its conventions (naming, structure, error handling, comment density). Preserve backwards compatibility of existing behavior, persisted data and public interfaces unless the issue explicitly says otherwise.

## Definition of done

1. The modules you touched compile.
2. You added tests that cover the behavior the issue asks for, including relevant edge cases and failure paths. Tests that only exercise the happy path or that merely restate the implementation do not count.
3. You ran your tests with Gradle, scoped to the test classes you added or changed, always with `-Pskip.fe.build=true`:
   - unit-style classes (names ending `Test` or `Tests`): `./gradlew -Pskip.fe.build=true -p <module> test --tests <fully.qualified.TestClass>`
   - integration-style classes (names ending `IT` or `ITCase`, or starting with `IT`): `./gradlew -Pskip.fe.build=true -p <module> it --tests <fully.qualified.TestClass>`

   Never run a full module or full repository suite. Never use Maven. If a run fails, fix the cause and re-run.
4. You did not commit, stash, branch or reset. Leave your changes uncommitted in the working tree.

## Final report

Finish your last message with exactly one fenced `json` block, and nothing after it, with these five keys:

```json
{
  "approach": "how you solved it, in a few sentences",
  "files_changed": ["path/relative/to/repo/root", "..."],
  "tests_added": ["fully.qualified.TestClass", "..."],
  "test_result": "which test commands you ran and whether they passed",
  "known_gaps": "anything missing, uncertain or assumed; 'none' only if true"
}
```

Be honest in `test_result` and `known_gaps`: a judge will check your claims against the diff.

## Refinement turn

If a later message gives you feedback from the judge, apply the feedback that you agree improves the solution, add or strengthen tests where the feedback points at gaps, re-run your scoped tests with the same Gradle command forms (`test` or `it`, with `-Pskip.fe.build=true`), and end with the same single `json` block (updated to reflect the current state). Still do not commit and do not ask questions.
