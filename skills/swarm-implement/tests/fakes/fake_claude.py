#!/usr/bin/env python3
"""Scripted stand-in for the `claude` binary (used via SWARM_CLAUDE_BIN).

Env:
  FAKE_CLAUDE_RULES  JSON list of {"match", "result", "cost", "is_error", "write",
                     "exit", "raw_stdout", "sleep", "answer_label_of"}; first rule whose
                     `match` is a substring of the prompt or the system-prompt file basename wins.
                     `answer_label_of: <marker>` replies {"winner": <label>} for whichever of the
                     prompt's `## Solution A` / `## Solution B` sections contains the marker
                     ("tie" if neither or both).
  FAKE_CLAUDE_LOG    JSON Lines file; one {"argv", "cwd", "prompt", "has_session_env"} per call.
                     The prompt comes from stdin when `-p` is not followed by a value (non-flag).
"""
import json
import os
import sys
import time
import uuid

SINGLE_VALUE = {
    "-p", "--model", "--output-format", "--permission-mode", "--max-budget-usd",
    "--append-system-prompt-file", "--resume", "--session-id",
}
MULTI_VALUE = {"--allowedTools", "--disallowedTools", "--tools"}


def parse(argv):
    out = {"prompt": "", "prompt_file": "", "resume": None, "session_id": None}
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in SINGLE_VALUE:
            has_val = i + 1 < len(argv) and not (a == "-p" and argv[i + 1].startswith("--"))
            val = argv[i + 1] if has_val else ""
            i += 2 if has_val else 1
            if a == "-p":
                out["prompt"] = val
            elif a == "--append-system-prompt-file":
                out["prompt_file"] = val
            elif a == "--resume":
                out["resume"] = val
            elif a == "--session-id":
                out["session_id"] = val
        elif a in MULTI_VALUE:
            i += 1
            while i < len(argv) and not argv[i].startswith("--"):
                i += 1
        else:
            i += 1
    return out


def answer_for_marker(prompt, marker):
    head, _, rest = prompt.partition("## Solution A")
    sec_a, _, sec_b = rest.partition("## Solution B")
    in_a, in_b = marker in sec_a, marker in sec_b
    winner = "A" if in_a and not in_b else "B" if in_b and not in_a else "tie"
    return "```json\n" + json.dumps({"winner": winner}) + "\n```"


def main():
    argv = sys.argv[1:]
    parsed = parse(argv)
    prompt = parsed["prompt"] or sys.stdin.read()
    basename = os.path.basename(parsed["prompt_file"])

    log = os.environ.get("FAKE_CLAUDE_LOG")
    if log:
        with open(log, "a") as f:
            f.write(json.dumps({"argv": argv, "cwd": os.getcwd(), "prompt": prompt,
                                "has_session_env": "CLAUDE_CODE_SESSION_ID" in os.environ}) + "\n")

    rules = []
    rules_path = os.environ.get("FAKE_CLAUDE_RULES")
    if rules_path:
        with open(rules_path) as f:
            rules = json.load(f)
    rule = next((r for r in rules if r.get("match", "") in prompt or r.get("match", "") in basename), {})

    for rel, content in (rule.get("write") or {}).items():
        path = os.path.join(os.getcwd(), rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(content)

    if rule.get("sleep"):
        time.sleep(rule["sleep"])

    if "raw_stdout" in rule:
        sys.stdout.write(rule["raw_stdout"])
    else:
        print(json.dumps({
            "type": "result",
            "result": (answer_for_marker(prompt, rule["answer_label_of"])
                       if "answer_label_of" in rule else rule.get("result", "ok")),
            "session_id": parsed["resume"] or parsed["session_id"] or f"sess-{uuid.uuid4()}",
            "total_cost_usd": rule.get("cost", 0.0),
            "is_error": rule.get("is_error", False),
        }))
    sys.stdout.flush()
    sys.exit(rule.get("exit", 0))


if __name__ == "__main__":
    main()
