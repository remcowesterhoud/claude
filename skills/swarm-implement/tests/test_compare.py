import json
import os
import signal
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from swarm import claude_cli, compare, git_ops
from swarm.claude_cli import ClaudeResult
from tests.helpers import git, head_sha, make_repo

FAKE = Path(__file__).parent / "fakes" / "fake_claude.py"

SWARM_BRANCH = "swarm/20261202-101010-42-w02"
NORMAL_BRANCH = "feature/normal-impl"
SWARM_MARKER = "SWARM_ONLY_MARKER"
NORMAL_MARKER = "NORMAL_ONLY_MARKER"
NORMAL_TEST_FQN = "io.x.NormalTest"


def fenced(obj) -> str:
    return "```json\n" + json.dumps(obj) + "\n```"


class FixedRng:
    """Stand-in for random.Random whose random() returns a fixed value."""

    def __init__(self, value: float):
        self.value = value

    def random(self) -> float:
        return self.value


class CompareCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.repo = make_repo(self.tmp)
        self.base = head_sha(self.repo)
        self.run_dir = self.tmp / "run"
        self.run_dir.mkdir()
        (self.run_dir / "run.json").write_text(json.dumps({
            "run_id": "20261202-101010-42", "repo": str(self.repo), "base_sha": self.base,
            "issue_ref": "#42", "session_id": "s", "normal_branch": None,
        }))
        (self.run_dir / "issue.md").write_text("# Issue 42\nDo the thing.\n")
        (self.run_dir / "qa.md").write_text("Q: how?\nA: like so.\n")
        self.make_branch(SWARM_BRANCH, {
            "mod-a/src/main/java/x/A.java": f"package x;\nclass A {{ /* {SWARM_MARKER} */ }}\n",
            "mod-a/src/test/java/io/x/ATest.java": "package io.x;\nclass ATest {}\n",
        })
        self.make_branch(NORMAL_BRANCH, {
            "mod-a/src/main/java/x/N.java": f"package x;\nclass N {{ /* {NORMAL_MARKER} */ }}\n",
            "mod-a/src/test/java/io/x/NormalTest.java": "package io.x;\nclass NormalTest {}\n",
        })
        self.set_swarm_result({"status": "ok", "winner": "w02", "winner_branch": SWARM_BRANCH})

        self.log = self.tmp / "claude.jsonl"
        self.rules_path = self.tmp / "rules.json"
        self.gradle_log = self.tmp / "gradle.log"
        env = {
            "SWARM_CLAUDE_BIN": str(FAKE),
            "FAKE_CLAUDE_RULES": str(self.rules_path),
            "FAKE_CLAUDE_LOG": str(self.log),
            "FAKE_GRADLE_LOG": str(self.gradle_log),
        }
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("FAKE_GRADLE_EXIT", None)

    def make_branch(self, branch, files):
        wt = self.tmp / ("mk-" + branch.replace("/", "_"))
        git_ops.create_worktree(self.repo, wt, branch, self.base)
        for rel, content in files.items():
            path = wt / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        git_ops.commit_all(wt, f"work on {branch}")
        git_ops.remove_worktree(self.repo, wt)

    def set_swarm_result(self, obj):
        (self.run_dir / "swarm_result.json").write_text(json.dumps(obj))

    def set_rules(self, rules):
        self.rules_path.write_text(json.dumps(rules))

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def compare(self, rng=None, **kw):
        return compare.run_compare(self.run_dir, NORMAL_BRANCH, rng=rng or FixedRng(0.1), **kw)

    @staticmethod
    def section(prompt, label):
        head, _, rest = prompt.partition("## Solution A")
        sec_a, _, sec_b = rest.partition("## Solution B")
        return sec_a if label == "A" else sec_b


class TestCompare(CompareCase):
    def test_planning_artifacts_and_gate_outputs_hidden_from_comparator(self):
        self.make_branch("feature/with-docs", {
            "mod-a/src/main/java/x/N.java": f"package x;\nclass N {{ /* {NORMAL_MARKER} */ }}\n",
            "mod-a/src/test/java/io/x/NormalTest.java": "package io.x;\nclass NormalTest {}\n",
            "docs/superpowers/plans/x.md": "SECRET_PLAN_TEXT\n",
            ".superpowers/sdd/notes.md": "SECRET_SDD_TEXT\n",
        })
        self.set_rules([{"match": "comparator.md", "result": fenced({"winner": "A"})}])
        compare.run_compare(self.run_dir, "feature/with-docs", rng=FixedRng(0.1))
        for call in self.calls():
            prompt = call["prompt"]
            self.assertIn(NORMAL_MARKER, prompt)
            self.assertNotIn("superpowers", prompt)
            self.assertNotIn("SECRET_", prompt)

    def test_gate_outputs_never_enter_comparator_diff(self):
        self.set_rules([{"match": "comparator.md", "result": fenced({"winner": "A"})}])
        wrapper = self.tmp / "littering_gradle.sh"  # fake gate that litters an untracked file
        wrapper.write_text("#!/bin/sh\necho GATE_OUTPUT > gate-output.txt\nexit 0\n")
        wrapper.chmod(0o755)
        self.compare(gradle=[str(wrapper)])
        for call in self.calls():
            self.assertNotIn("gate-output", call["prompt"])

    def test_labels_swapped_and_blind(self):
        self.set_rules([{"match": "comparator.md", "result": fenced({"winner": "A"}), "cost": 1.0}])
        result = self.compare()
        calls = self.calls()
        self.assertEqual(len(calls), 2)
        runs = result["runs"]
        self.assertEqual(len(runs), 2)
        self.assertEqual(runs[0]["labels"], {"A": "swarm", "B": "normal"})
        self.assertEqual(runs[1]["labels"], {"A": "normal", "B": "swarm"})
        for call, run in zip(calls, runs):
            prompt = call["prompt"]
            self.assertNotIn("swarm/", prompt)
            self.assertNotIn(SWARM_BRANCH, prompt)
            self.assertNotIn(NORMAL_BRANCH, prompt)
            self.assertIn("Do the thing.", prompt)
            self.assertIn("A: like so.", prompt)
            # the label mapping recorded for the run matches what the prompt really shows
            for label, arm in run["labels"].items():
                marker = SWARM_MARKER if arm == "swarm" else NORMAL_MARKER
                self.assertIn(marker, self.section(prompt, label))
            self.assertEqual(os.path.realpath(call["cwd"]),
                             os.path.realpath(self.run_dir / "worktrees" / "base"))
            argv = call["argv"]
            self.assertEqual(argv[argv.index("--tools") + 1:argv.index("--tools") + 4], ["Read", "Grep", "Glob"])
            self.assertIn("claude-opus-5-5", argv)
            self.assertNotIn("--resume", argv)
        self.assertEqual(result["cost_usd"], 2.0)

    def test_second_run_swaps_when_first_labels_normal_as_a(self):
        self.set_rules([{"match": "comparator.md", "result": fenced({"winner": "A"})}])
        result = self.compare(rng=FixedRng(0.9))
        self.assertEqual(result["runs"][0]["labels"], {"A": "normal", "B": "swarm"})
        self.assertEqual(result["runs"][1]["labels"], {"A": "swarm", "B": "normal"})

    def test_consistent_winner(self):
        self.set_rules([{"match": "comparator.md", "answer_label_of": SWARM_MARKER}])
        for value in (0.1, 0.9):
            self.log.unlink(missing_ok=True)
            result = self.compare(rng=FixedRng(value))
            self.assertEqual(result["verdict"], "swarm")
            self.assertEqual([r["winner_arm"] for r in result["runs"]], ["swarm", "swarm"])
            self.assertEqual({r["winner_label"] for r in result["runs"]}, {"A", "B"})

    def test_consistent_normal_winner(self):
        self.set_rules([{"match": "comparator.md", "answer_label_of": NORMAL_MARKER}])
        self.assertEqual(self.compare()["verdict"], "normal")

    def test_disagreement_is_tie(self):
        self.set_rules([{"match": "comparator.md", "result": fenced({"winner": "A"})}])
        result = self.compare()
        self.assertEqual(result["verdict"], "tie")
        self.assertEqual([r["winner_arm"] for r in result["runs"]], ["swarm", "normal"])

    def test_unparseable_runs_are_inconclusive(self):
        self.set_rules([{"match": "comparator.md", "result": "I refuse to answer in JSON"}])
        result = self.compare()
        self.assertEqual(result["verdict"], "inconclusive")
        for run in result["runs"]:
            self.assertIsNone(run["winner_label"])
            self.assertIsNone(run["winner_arm"])
            self.assertIsNone(run["scores"])

    def test_one_parseable_one_unparseable_run_is_tie(self):
        good = ClaudeResult(text=fenced({"winner": "A"}), session_id="s1", cost_usd=0.1, is_error=False, error=None)
        bad = ClaudeResult(text="boom", session_id="s2", cost_usd=0.1, is_error=True, error="boom")
        with mock.patch("swarm.compare.run_claude", side_effect=[good, bad]):
            result = self.compare()
        self.assertEqual(result["verdict"], "tie")
        self.assertEqual([r["winner_arm"] for r in result["runs"]], ["swarm", None])

    def test_runs_record_rationale_and_session_id(self):
        self.set_rules([{"match": "comparator.md",
                         "result": fenced({"winner": "A", "rationale": "A handles the edge case"})}])
        result = self.compare()
        for run in result["runs"]:
            self.assertEqual(run["rationale"], "A handles the edge case")
            self.assertTrue(run["session_id"])
        self.set_rules([{"match": "comparator.md", "result": "no json", "is_error": False}])
        for run in self.compare()["runs"]:
            self.assertIsNone(run["rationale"])
            self.assertTrue(run["session_id"])  # kept even when unparseable

    def test_tie_answers_are_tie(self):
        scores = {"A": {"correctness": 4}, "B": {"correctness": 4}}
        self.set_rules([{"match": "comparator.md", "result": fenced({"winner": "tie", "scores": scores})}])
        result = self.compare()
        self.assertEqual(result["verdict"], "tie")
        self.assertEqual([r["winner_arm"] for r in result["runs"]], ["tie", "tie"])
        self.assertEqual(result["runs"][0]["scores"], scores)

    def test_comparator_errors_are_inconclusive(self):
        self.set_rules([{"match": "comparator.md", "result": "boom", "is_error": True}])
        result = self.compare()
        self.assertEqual(result["verdict"], "inconclusive")
        self.assertIsNone(result["runs"][0]["winner_arm"])

    def test_exception_writes_crashed_result_and_cleans_up(self):
        self.set_rules([{"match": "comparator.md", "result": fenced({"winner": "A"}), "cost": 1.0}])
        real_run = compare.run_claude
        calls = []

        def run_then_crash(*a, **kw):
            calls.append(1)
            if len(calls) == 2:
                raise RuntimeError("second run blew up")
            return real_run(*a, **kw)

        with mock.patch("swarm.compare.run_claude", side_effect=run_then_crash):
            with self.assertRaises(RuntimeError):
                self.compare()
        res = json.loads((self.run_dir / "compare_result.json").read_text())
        self.assertEqual(res["verdict"], "crashed")
        self.assertEqual(res["reason"], "RuntimeError: second run blew up")
        self.assertEqual(len(res["runs"]), 1)  # the finished run is kept
        self.assertEqual(res["cost_usd"], 1.0)
        self.assertEqual(res["normal_gate"], {"passed": True, "reason": None})
        self.assertEqual(list((self.run_dir / "worktrees").glob("*")), [])

    def test_signal_handler_path_writes_crashed_result(self):
        before = (signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGHUP))

        def get_sigtermed(*a, **kw):
            signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)

        with mock.patch("swarm.compare.run_claude", side_effect=get_sigtermed):
            with self.assertRaises(SystemExit):
                self.compare()
        self.addCleanup(claude_cli.clear_abort)
        res = json.loads((self.run_dir / "compare_result.json").read_text())
        self.assertEqual((res["verdict"], res["reason"]), ("crashed", "SystemExit: 143"))
        self.assertEqual((signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGHUP)), before)

    def test_no_contest_when_swarm_failed(self):
        self.set_swarm_result({"status": "failed", "winner": None, "winner_branch": None})
        self.set_rules([{"match": "comparator.md", "result": fenced({"winner": "A"})}])
        result = self.compare()
        self.assertEqual(result["verdict"], "no_contest")
        self.assertEqual(result["runs"], [])
        self.assertEqual(self.calls(), [])
        self.assertEqual(result["cost_usd"], 0.0)
        self.assertEqual(json.loads((self.run_dir / "run.json").read_text())["normal_branch"], NORMAL_BRANCH)

    def test_normal_branch_gated(self):
        self.set_rules([{"match": "comparator.md", "result": fenced({"winner": "A"})}])
        result = self.compare()
        self.assertEqual(result["normal_gate"], {"passed": True, "reason": None})
        log = self.gradle_log.read_text()
        self.assertIn(f"-p mod-a test --tests {NORMAL_TEST_FQN}", log)
        self.assertNotIn("io.x.ATest", log)  # only the normal arm is gated here

    def test_normal_gate_runs_in_normal_worktree(self):
        # A BROKEN marker file in the normal branch only fails the gate if it runs in that checkout.
        self.make_branch("feature/broken", {
            "BROKEN": "",
            "mod-a/src/test/java/io/x/NormalTest.java": "package io.x;\nclass NormalTest {}\n",
        })
        self.set_rules([{"match": "comparator.md", "result": fenced({"winner": "A"})}])
        result = compare.run_compare(self.run_dir, "feature/broken", rng=FixedRng(0.1))
        self.assertFalse(result["normal_gate"]["passed"])

    def test_writes_result_and_normal_branch(self):
        self.set_rules([{"match": "comparator.md", "result": fenced({"winner": "B"})}])
        result = self.compare()
        self.assertEqual(json.loads((self.run_dir / "compare_result.json").read_text()), result)
        self.assertEqual(json.loads((self.run_dir / "run.json").read_text())["normal_branch"], NORMAL_BRANCH)

    def test_custom_gradle_forwarded(self):
        self.set_rules([{"match": "comparator.md", "result": fenced({"winner": "A"})}])
        self.compare(gradle=["./gradlew", "--offline"])
        self.assertIn("--offline", self.gradle_log.read_text())

    def test_worktrees_cleaned_up(self):
        self.set_rules([{"match": "comparator.md", "result": fenced({"winner": "A"})}])
        self.compare()
        wt_root = self.run_dir / "worktrees"
        self.assertEqual(list(wt_root.iterdir()) if wt_root.exists() else [], [])
        listing = git(self.repo, "worktree", "list", "--porcelain")
        self.assertEqual(listing.count("worktree "), 1)

    def test_worktrees_cleaned_up_when_comparator_raises(self):
        self.set_rules([])
        with mock.patch.object(compare, "run_claude", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                self.compare()
        listing = git(self.repo, "worktree", "list", "--porcelain")
        self.assertEqual(listing.count("worktree "), 1)


if __name__ == "__main__":
    unittest.main()
