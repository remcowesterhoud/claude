import json
import os
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from swarm import claude_cli, orchestrator
from tests.helpers import git, head_sha, make_repo

FAKE = Path(__file__).parent / "fakes" / "fake_claude.py"

SRC = "mod-a/src/main/java/x/A.java"
TST = "mod-a/src/test/java/io/x/ATest.java"
WORKER_WRITES = {SRC: "package x;\nclass A {}\n", TST: "package io.x;\nclass ATest {}\n"}

REPORT = {
    "approach": "did it", "files_changed": [SRC], "tests_added": [TST],
    "test_result": "passed", "known_gaps": "none",
}


def fenced(obj) -> str:
    return "```json\n" + json.dumps(obj) + "\n```"


def judge_rules(finalists=("w01", "w02", "w03"), winner="w02"):
    return [
        {"match": "PHASE: shortlist", "result": fenced({"finalists": list(finalists)}), "cost": 0.5},
        {"match": "PHASE: feedback",
         "result": fenced({"feedback": {w: f"fix {w}" for w in finalists}}), "cost": 0.3},
        {"match": "PHASE: pick", "result": fenced({"winner": winner, "rationale": "best"}), "cost": 0.2},
    ]


def refine_rule(write=None):
    return {"match": "## Judge feedback", "result": fenced(REPORT), "cost": 0.05,
            "write": write if write is not None else {"mod-a/src/main/java/x/B.java": "package x;\nclass B {}\n"}}


WORKER_RULE = {"match": "worker.md", "result": fenced(REPORT), "cost": 0.1, "write": WORKER_WRITES}


class OrchestratorCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.repo = make_repo(self.tmp)
        self.base = head_sha(self.repo)
        self.run_dir = self.tmp / "run"
        self.run_dir.mkdir()
        self.run_id = "20261202-101010-42"
        (self.run_dir / "run.json").write_text(json.dumps({
            "run_id": self.run_id, "repo": str(self.repo), "base_sha": self.base,
            "issue_ref": "#42", "session_id": "s", "normal_branch": None,
        }))
        (self.run_dir / "issue.md").write_text("# Issue 42\nDo the thing.\n")
        (self.run_dir / "qa.md").write_text("Q: how?\nA: like so.\n")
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

    def set_rules(self, rules):
        self.rules_path.write_text(json.dumps(rules))

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def classify(self):
        workers, refines, judges = [], [], []
        for c in self.calls():
            argv = c["argv"]
            if "claude-opus-5-5" in argv:
                judges.append(c)
            elif "--resume" in argv:
                refines.append(c)
            else:
                workers.append(c)
        return workers, refines, judges

    @staticmethod
    def resume_of(call):
        argv = call["argv"]
        return argv[argv.index("--resume") + 1]

    def branch_exists(self, branch):
        return bool(git(self.repo, "branch", "--list", branch).strip())

    def result_file(self):
        return json.loads((self.run_dir / "swarm_result.json").read_text())

    def swarm(self, **kw):
        return orchestrator.run_swarm(self.run_dir, **kw)


class TestRunSwarm(OrchestratorCase):
    def test_happy_path_ten_workers(self):
        self.set_rules(judge_rules() + [refine_rule(), WORKER_RULE])
        res = self.swarm(workers=10)
        self.assertEqual(res["status"], "ok")
        self.assertIsNone(res["reason"])
        workers, refines, judges = self.classify()
        self.assertEqual(len(workers), 10)
        self.assertEqual(len(judges), 3)
        self.assertEqual(len(refines), 3)

        js = res["judge_session_id"]
        self.assertTrue(js)
        self.assertNotIn("--resume", judges[0]["argv"])
        self.assertEqual(self.resume_of(judges[1]), js)
        self.assertEqual(self.resume_of(judges[2]), js)
        self.assertIn("PHASE: shortlist", judges[0]["prompt"])
        self.assertIn("N=3", judges[0]["prompt"])
        self.assertIn("PHASE: feedback", judges[1]["prompt"])
        self.assertIn("PHASE: pick", judges[2]["prompt"])
        self.assertTrue(judges[0]["prompt"].startswith("PHASE: shortlist"))
        self.assertEqual(judges[0]["cwd"], str(self.run_dir.resolve()))

        by_id = {w["id"]: w for w in res["workers"]}
        self.assertEqual(sorted(by_id), [f"w{i:02d}" for i in range(1, 11)])
        finalists = sorted(w["id"] for w in res["workers"] if w["finalist"])
        self.assertEqual(finalists, ["w01", "w02", "w03"])
        refine_sessions = sorted(self.resume_of(c) for c in refines)
        self.assertEqual(refine_sessions, sorted(by_id[f]["session_id"] for f in finalists))
        for c in refines:
            self.assertIn("## Judge feedback", c["prompt"])
            self.assertIn("fix w0", c["prompt"])
        for f in finalists:
            self.assertTrue(by_id[f]["refined"])
            self.assertTrue(by_id[f]["refined_gate"]["passed"])
            self.assertTrue(by_id[f]["pre_refine_sha"])

        self.assertEqual(res["winner"], "w02")
        self.assertEqual(res["winner_rationale"], "best")
        self.assertEqual(res["winner_branch"], f"swarm/{self.run_id}/w02")
        self.assertTrue(self.branch_exists(res["winner_branch"]))
        for wid in by_id:
            if wid != "w02":
                self.assertFalse(self.branch_exists(f"swarm/{self.run_id}/{wid}"), wid)
        self.assertEqual(res["calls"], 16)
        self.assertAlmostEqual(res["cost_usd"], 10 * 0.1 + 3 * 0.05 + 0.5 + 0.3 + 0.2)
        self.assertEqual(res["judge_fallbacks"], [])
        self.assertEqual(res["cleanup_errors"], [])
        self.assertIs(res["budget_exhausted"], False)
        self.assertEqual(self.result_file(), res)
        self.assertFalse(any((self.run_dir / "worktrees").glob("w*")))

    def test_worker_flags(self):
        self.set_rules(judge_rules(("w01", "w02"), "w01") + [refine_rule(), WORKER_RULE])
        self.swarm(workers=2)
        workers, _, judges = self.classify()
        self.assertTrue(workers)
        for c in workers:
            argv = c["argv"]
            self.assertIn("claude-haiku-5-5", argv)
            self.assertIn("--disallowedTools", argv)
            i = argv.index("--disallowedTools")
            denied = argv[i + 1:i + 7]
            self.assertEqual(denied[:2], ["Agent", "AskUserQuestion"])
            self.assertEqual(
                denied[2:],
                ["Bash(git commit *)", "Bash(git push *)", "Bash(git reset *)", "Bash(git checkout *)"],
            )
            i = argv.index("--permission-mode")
            self.assertEqual(argv[i + 1], "acceptEdits")
            self.assertIn("Bash(./gradlew *)", argv)
            self.assertIn("# Issue 42", c["prompt"])
            self.assertIn("## Clarifications\nQ: how?", c["prompt"])
            self.assertIn("worker.md", argv[argv.index("--append-system-prompt-file") + 1])
            self.assertIn("/worktrees/w0", c["cwd"])
        for c in judges:
            self.assertIn("claude-opus-5-5", c["argv"])
            self.assertIn("--tools", c["argv"])
            self.assertIn("judge.md", c["argv"][c["argv"].index("--append-system-prompt-file") + 1])
        for c in self.classify()[1]:
            self.assertIn("claude-haiku-5-5", c["argv"])
            self.assertIn("acceptEdits", c["argv"])

    def test_failed_worker_does_not_stop_swarm(self):
        wrapper = self.tmp / "claude_wrapper.sh"
        wrapper.write_text(
            "#!/bin/sh\n"
            'case "$PWD" in\n'
            '  *worktrees/w01|*worktrees/w02)\n'
            '    echo \'{"type":"result","result":"boom","session_id":"s-x","total_cost_usd":0.1,"is_error":true}\'\n'
            "    exit 0;;\n"
            "esac\n"
            f'exec "{FAKE}" "$@"\n'
        )
        wrapper.chmod(0o755)
        self.set_rules(judge_rules(("w03", "w04"), "w03") + [refine_rule(), WORKER_RULE])
        with mock.patch.dict(os.environ, {"SWARM_CLAUDE_BIN": str(wrapper)}):
            res = self.swarm(workers=4)
        self.assertEqual(res["status"], "ok")
        by_id = {w["id"]: w for w in res["workers"]}
        self.assertTrue(by_id["w01"]["error"])
        self.assertTrue(by_id["w02"]["error"])
        self.assertIsNone(by_id["w03"]["error"])
        self.assertFalse(by_id["w01"]["gate"]["passed"])
        self.assertEqual(res["winner"], "w03")
        self.assertFalse(by_id["w01"]["finalist"])

    def test_worker_that_commits_its_own_change_is_still_gated(self):
        wrapper = self.tmp / "committing_claude.sh"
        wrapper.write_text(
            "#!/bin/sh\n"
            f'"{FAKE}" "$@"\n'
            "rc=$?\n"
            'case "$PWD" in\n'
            "  *worktrees/w0*) git add -A && git commit -q --no-verify -m 'worker commit';;\n"
            "esac\n"
            "exit $rc\n"
        )
        wrapper.chmod(0o755)
        self.set_rules(judge_rules(("w01", "w02"), "w01") + [refine_rule(), WORKER_RULE])
        with mock.patch.dict(os.environ, {"SWARM_CLAUDE_BIN": str(wrapper)}):
            res = self.swarm(workers=2)
        self.assertEqual(res["status"], "ok", res)
        for w in res["workers"]:
            self.assertIsNone(w["error"])
            self.assertTrue(w["gate"]["passed"])
            self.assertTrue(w["finalist"])
            self.assertTrue(w["pre_refine_sha"])
            # the refinement commit made by the worker itself is picked up and re-gated
            self.assertTrue(w["refined"], w)
            self.assertTrue(w["refined_gate"]["passed"])
        self.assertEqual(res["winner"], "w01")
        tree = git(self.repo, "ls-tree", "-r", "--name-only", res["winner_branch"]).splitlines()
        self.assertIn(TST, tree)
        self.assertIn("mod-a/src/main/java/x/B.java", tree)

    def test_worker_without_changes_is_failed(self):
        self.set_rules([{"match": "worker.md", "result": "nothing to do"}])
        res = self.swarm(workers=2)
        self.assertEqual(res["status"], "failed")
        for w in res["workers"]:
            self.assertEqual(w["error"], "no changes")

    def test_zero_survivors_fails_swarm(self):
        self.set_rules(judge_rules() + [refine_rule(), WORKER_RULE])
        with mock.patch.dict(os.environ, {"FAKE_GRADLE_EXIT": "1"}):
            res = self.swarm(workers=3)
        self.assertEqual(res["status"], "failed")
        self.assertEqual(res["reason"], "no worker passed the gate")
        self.assertIsNone(res["winner"])
        self.assertIsNone(res["winner_branch"])
        self.assertIsNone(res["judge_session_id"])
        self.assertEqual(self.classify()[2], [])
        self.assertEqual(len(self.classify()[0]), 3)
        self.assertEqual(self.result_file()["status"], "failed")
        for w in res["workers"]:
            self.assertFalse(w["gate"]["passed"])
            self.assertFalse(self.branch_exists(w["branch"]))

    def test_judge_garbage_uses_fallback(self):
        self.set_rules([
            {"match": "judge.md", "result": "I refuse to produce JSON", "cost": 0.1},
            refine_rule(), WORKER_RULE,
        ])
        res = self.swarm(workers=5)
        self.assertEqual(res["status"], "ok")
        self.assertTrue(res["judge_fallbacks"])
        finalists = sorted(w["id"] for w in res["workers"] if w["finalist"])
        self.assertEqual(finalists, ["w01", "w02", "w03"])
        self.assertEqual(res["winner"], "w01")
        self.assertIsNone(res["winner_rationale"])
        self.assertTrue(self.branch_exists(res["winner_branch"]))

    def test_shortlist_validation_tops_up(self):
        rules = judge_rules(("w01", "w02", "w03"), "w01")
        rules[0] = {"match": "PHASE: shortlist",
                    "result": fenced({"finalists": ["w02", "w02", "w99"]}), "cost": 0.1}
        self.set_rules(rules + [refine_rule(), WORKER_RULE])
        res = self.swarm(workers=5)
        finalists = sorted(w["id"] for w in res["workers"] if w["finalist"])
        self.assertEqual(finalists, ["w01", "w02", "w03"])
        self.assertTrue(res["judge_fallbacks"])

    def test_invalid_winner_falls_back_to_first_finalist(self):
        self.set_rules(judge_rules(("w01", "w02", "w03"), "w09") + [refine_rule(), WORKER_RULE])
        res = self.swarm(workers=4)
        self.assertEqual(res["winner"], "w01")
        self.assertTrue(res["judge_fallbacks"])

    def test_refine_regression_reverts(self):
        self.set_rules(judge_rules() + [refine_rule({"BROKEN": "x"}), WORKER_RULE])
        res = self.swarm(workers=4)
        self.assertEqual(res["status"], "ok")
        finalists = [w for w in res["workers"] if w["finalist"]]
        self.assertEqual(len(finalists), 3)
        for w in finalists:
            self.assertFalse(w["refined"])
            self.assertFalse(w["refined_gate"]["passed"])
            self.assertTrue(w["gate"]["passed"])
        winner = next(w for w in finalists if w["id"] == res["winner"])
        self.assertEqual(head_sha_of(self.repo, res["winner_branch"]), winner["pre_refine_sha"])
        tree = git(self.repo, "ls-tree", "-r", "--name-only", res["winner_branch"])
        self.assertNotIn("BROKEN", tree.splitlines())

    def test_fewer_than_three_survivors(self):
        self.set_rules(judge_rules(("w01", "w02"), "w02") + [refine_rule(), WORKER_RULE])
        res = self.swarm(workers=2)
        self.assertEqual(res["status"], "ok")
        _, refines, judges = self.classify()
        self.assertIn("N=2", judges[0]["prompt"])
        self.assertEqual(len(refines), 2)
        self.assertTrue(all(w["finalist"] for w in res["workers"]))

    def test_budget_stops_new_calls(self):
        self.set_rules(judge_rules() + [refine_rule(), WORKER_RULE])
        res = self.swarm(workers=4, parallel=1, budget_usd=0.15)
        workers, _, _ = self.classify()
        self.assertEqual(len(workers), 2)
        self.assertIn("--max-budget-usd", workers[0]["argv"])
        by_id = {w["id"]: w for w in res["workers"]}
        self.assertIn("budget", by_id["w03"]["error"])
        self.assertIn("budget", by_id["w04"]["error"])
        self.assertEqual(res["calls"], 2)
        self.assertIs(res["budget_exhausted"], True)

    def test_zero_workers_raises_before_any_spend(self):
        self.set_rules([WORKER_RULE])
        for n in (0, -1):
            with self.assertRaises(ValueError):
                self.swarm(workers=n)
        self.assertEqual(self.calls(), [])
        self.assertFalse((self.run_dir / "swarm_result.json").exists())

    def test_parallel_defaults_to_three(self):
        self.set_rules(judge_rules() + [refine_rule(), WORKER_RULE])
        with mock.patch("swarm.orchestrator.ThreadPoolExecutor", wraps=orchestrator.ThreadPoolExecutor) as pool:
            self.swarm(workers=10)
        self.assertEqual(pool.call_args_list[0].kwargs["max_workers"], 3)
        with mock.patch("swarm.orchestrator.ThreadPoolExecutor", wraps=orchestrator.ThreadPoolExecutor) as pool:
            self.set_rules(judge_rules(("w01", "w02"), "w01") + [refine_rule(), WORKER_RULE])
            self.swarm(workers=2)
        self.assertEqual(pool.call_args_list[0].kwargs["max_workers"], 2)

    def test_gate_outputs_stay_out_of_judge_diffs_and_commits(self):
        littering = self.tmp / "littering_gradle.sh"  # fake gate that leaves an untracked file behind
        littering.write_text("#!/bin/sh\necho GATE_OUTPUT > gate-output.txt\nexit 0\n")
        littering.chmod(0o755)
        self.set_rules(judge_rules() + [refine_rule(), WORKER_RULE])
        res = self.swarm(workers=4, gradle=[str(littering)])
        self.assertEqual(res["status"], "ok", res)
        _, _, judges = self.classify()
        for c in judges:
            self.assertNotIn("gate-output", c["prompt"])
        for w in res["workers"]:
            if w["finalist"]:
                self.assertTrue(w["refined"], w)
        tree = git(self.repo, "ls-tree", "-r", "--name-only", res["winner_branch"]).splitlines()
        self.assertNotIn("gate-output.txt", tree)

    def test_missing_qa_raises(self):
        (self.run_dir / "qa.md").unlink()
        self.set_rules([WORKER_RULE])
        with self.assertRaises(FileNotFoundError):
            self.swarm(workers=2)
        self.assertEqual(self.calls(), [])


class TestCrashSafety(OrchestratorCase):
    def worktree_dirs(self):
        return list((self.run_dir / "worktrees").glob("w*"))

    def test_exception_midrun_still_writes_crashed_result_and_cleans_up(self):
        self.set_rules([WORKER_RULE])
        with mock.patch("swarm.orchestrator.git_ops.commit_all", side_effect=RuntimeError("disk on fire")):
            with self.assertRaises(RuntimeError):
                self.swarm(workers=3)
        res = self.result_file()
        self.assertEqual(res["status"], "crashed")
        self.assertEqual(res["reason"], "RuntimeError: disk on fire")
        self.assertGreaterEqual(res["calls"], 1)
        self.assertGreater(res["cost_usd"], 0.0)
        self.assertEqual(len(res["workers"]), 3)
        self.assertGreater(sum(w["cost_usd"] for w in res["workers"]), 0.0)
        self.assertEqual(res["cleanup_errors"], [])
        self.assertEqual(self.worktree_dirs(), [])
        self.assertEqual(git(self.repo, "worktree", "list", "--porcelain").count("worktree "), 1)

    def test_cleanup_failures_are_recorded_not_swallowed(self):
        self.set_rules(judge_rules(("w01", "w02"), "w01") + [refine_rule(), WORKER_RULE])
        err = subprocess.CalledProcessError(1, "git", stderr="worktree is locked")
        with mock.patch("swarm.orchestrator.git_ops.remove_worktree", side_effect=err):
            res = self.swarm(workers=2)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(len(res["cleanup_errors"]), 2)
        self.assertTrue(all("worktree is locked" in e for e in res["cleanup_errors"]))
        self.assertEqual(self.result_file()["cleanup_errors"], res["cleanup_errors"])

    def test_signal_handler_kills_children_and_writes_crashed_result(self):
        wrapper = self.tmp / "slow_claude.sh"  # w01 answers at once; w02 and w03 hang
        wrapper.write_text(
            "#!/bin/sh\n"
            'case "$PWD" in\n'
            "  *worktrees/w02|*worktrees/w03) cat >/dev/null; sleep 60;;\n"
            f'  *) exec "{FAKE}" "$@";;\n'
            "esac\n"
        )
        wrapper.chmod(0o755)
        self.set_rules([WORKER_RULE])
        seen = {}

        def commit_then_get_sigtermed(*a, **kw):
            sig = signal.getsignal(signal.SIGTERM)
            seen["handler"] = sig
            sig(signal.SIGTERM, None)  # what the OS would do; the test runner is not signalled

        self.addCleanup(claude_cli.clear_abort)
        before = (signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGHUP))
        started = time.monotonic()
        with mock.patch.dict(os.environ, {"SWARM_CLAUDE_BIN": str(wrapper)}), \
                mock.patch("swarm.orchestrator.git_ops.commit_all", side_effect=commit_then_get_sigtermed):
            with self.assertRaises(SystemExit) as cm:
                self.swarm(workers=3, parallel=3)
        self.assertEqual(cm.exception.code, 143)
        self.assertLess(time.monotonic() - started, 30)  # hung children were killed, not waited for
        self.assertTrue(callable(seen["handler"]))
        self.assertEqual((signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGHUP)), before)
        self.assertEqual(claude_cli._children, set())
        res = self.result_file()
        self.assertEqual(res["status"], "crashed")
        self.assertEqual(res["reason"], "SystemExit: 143")
        self.assertEqual(self.worktree_dirs(), [])


def head_sha_of(repo: Path, ref: str) -> str:
    return git(repo, "rev-parse", ref).strip()


if __name__ == "__main__":
    unittest.main()
