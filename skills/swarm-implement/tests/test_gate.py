import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from swarm import config, gate, git_ops
from tests.helpers import head_sha, make_repo


def _write(root: Path, rel: str, content: str = "class X {}\n") -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content)


class GateTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.repo = make_repo(self.tmp)
        self.base = head_sha(self.repo)
        self.wt = self.tmp / "wt"
        git_ops.create_worktree(self.repo, self.wt, None, self.base)
        self.log = self.tmp / "gradle.log"
        env = mock.patch.dict(os.environ, {"FAKE_GRADLE_LOG": str(self.log)})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("FAKE_GRADLE_EXIT", None)

    def test_touched_modules_nearest_build_file(self):
        files = ["mod-a/src/main/java/x/A.java", "src/main/java/R.java", "README.md"]
        self.assertEqual(gate.touched_modules(self.wt, files), [".", "mod-a"])
        self.assertEqual(gate.touched_modules(self.wt, ["mod-a/src/main/java/x/A.java"]), ["mod-a"])
        self.assertEqual(gate.touched_modules(self.wt, ["src/main/java/R.java"]), ["."])
        self.assertEqual(gate.touched_modules(self.wt, ["README.md"]), [])

    def test_test_classes_fqn(self):
        files = [
            "mod-a/src/test/java/io/x/FooTest.java",
            "mod-a/src/test/java/io/x/FooHelper.java",
            "mod-a/src/main/java/io/x/Foo.java",
            "mod-a/src/test/java/io/x/BarIT.java",
            "src/test/java/RootTests.java",
        ]
        self.assertEqual(
            gate.test_classes(files),
            {"mod-a": ["io.x.BarIT", "io.x.FooTest"], ".": ["RootTests"]},
        )
        self.assertEqual(
            gate.test_classes(["mod-a/src/test/java/io/x/FooTest.java", "mod-a/src/test/java/io/x/FooHelper.java"]),
            {"mod-a": ["io.x.FooTest"]},
        )

    def test_gate_passes_runs_targeted_tests(self):
        _write(self.wt, "mod-a/src/main/java/io/x/Foo.java")
        _write(self.wt, "mod-a/src/test/java/io/x/FooTest.java")
        result = gate.run_gate(self.wt, self.base)
        self.assertTrue(result.passed, result)
        self.assertIsNone(result.reason)
        self.assertEqual(len(result.commands), 1)
        joined = " ".join(result.commands[0])
        self.assertIn("-p mod-a test --tests io.x.FooTest", joined)
        self.assertEqual(result.commands[0][:3], ["./gradlew", "-q", "--console=plain"])
        self.assertIn("-p mod-a test --tests io.x.FooTest", self.log.read_text())

    def test_default_gradle_skips_frontend_build(self):
        self.assertEqual(
            gate.DEFAULT_GRADLE, ["./gradlew", "-q", "--console=plain", "-Pskip.fe.build=true"]
        )
        self.assertEqual((config.UNIT_TASK, config.IT_TASK), ("test", "it"))

    def test_it_class_routes_to_it_task(self):
        _write(self.wt, "mod-a/src/test/java/io/x/FooIT.java")
        result = gate.run_gate(self.wt, self.base)
        self.assertTrue(result.passed, result)
        self.assertEqual(len(result.commands), 1)
        self.assertIn("-p mod-a it --tests io.x.FooIT", " ".join(result.commands[0]))
        self.assertNotIn(" test --tests", " ".join(result.commands[0]))

    def test_module_with_unit_and_it_gets_two_commands(self):
        _write(self.wt, "mod-a/src/test/java/io/x/FooTest.java")
        _write(self.wt, "mod-a/src/test/java/io/x/BarIT.java")
        result = gate.run_gate(self.wt, self.base)
        self.assertTrue(result.passed, result)
        joined = [" ".join(c) for c in result.commands]
        self.assertEqual(len(joined), 2)
        self.assertTrue(any("-p mod-a test --tests io.x.FooTest" in j and "BarIT" not in j for j in joined))
        self.assertTrue(any("-p mod-a it --tests io.x.BarIT" in j and "FooTest" not in j for j in joined))

    def test_it_name_patterns_recognised(self):
        files = [
            "mod-a/src/test/java/io/x/ITFoo.java",
            "mod-a/src/test/java/io/x/FooITCase.java",
            "mod-a/src/test/java/io/x/FooTests.java",
            "mod-a/src/test/java/io/x/Item.java",
        ]
        self.assertEqual(
            gate.test_classes(files),
            {"mod-a": ["io.x.FooITCase", "io.x.FooTests", "io.x.ITFoo"]},
        )
        self.assertTrue(gate.is_it_class("io.x.ITFoo"))
        self.assertTrue(gate.is_it_class("io.x.FooITCase"))
        self.assertTrue(gate.is_it_class("io.x.FooIT"))
        self.assertFalse(gate.is_it_class("io.x.FooTest"))

    def test_gate_appends_daemon_idle_timeout_to_gradle_opts(self):
        _write(self.wt, "mod-a/src/test/java/io/x/FooTest.java")
        opts_log = self.tmp / "opts.log"
        with mock.patch.dict(os.environ, {"FAKE_GRADLE_OPTS_LOG": str(opts_log), "GRADLE_OPTS": "-Xmx1g"}):
            result = gate.run_gate(self.wt, self.base)
        self.assertTrue(result.passed, result)
        self.assertEqual(opts_log.read_text().strip(), "-Xmx1g -Dorg.gradle.daemon.idletimeout=600000")

    def test_gate_fails_without_tests(self):
        _write(self.wt, "mod-a/src/main/java/io/x/Foo.java")
        result = gate.run_gate(self.wt, self.base)
        self.assertFalse(result.passed)
        self.assertEqual(result.reason, "no tests added")
        self.assertEqual(result.commands, [])

    def test_gate_fails_with_no_java_changes(self):
        _write(self.wt, "README.md", "hi\n")
        result = gate.run_gate(self.wt, self.base)
        self.assertFalse(result.passed)
        self.assertEqual(result.reason, "no java changes")

    def test_gate_fails_on_gradle_error(self):
        _write(self.wt, "mod-a/src/test/java/io/x/FooTest.java")
        with mock.patch.dict(os.environ, {"FAKE_GRADLE_EXIT": "1"}):
            result = gate.run_gate(self.wt, self.base)
        self.assertFalse(result.passed)
        self.assertTrue(result.reason.startswith("command failed"), result.reason)

    def test_gate_fails_when_broken_marker_present(self):
        _write(self.wt, "mod-a/src/test/java/io/x/FooTest.java")
        _write(self.wt, "BROKEN", "")
        result = gate.run_gate(self.wt, self.base)
        self.assertFalse(result.passed)
        self.assertTrue(result.reason.startswith("command failed"))
        self.assertIn("BROKEN", result.log_tail)

    def test_gate_compiles_modules_without_tests(self):
        _write(self.wt, "mod-a/src/test/java/io/x/FooTest.java")
        _write(self.wt, "src/main/java/R.java")
        result = gate.run_gate(self.wt, self.base)
        self.assertTrue(result.passed, result)
        joined = [" ".join(c) for c in result.commands]
        self.assertEqual(len(joined), 2)
        self.assertTrue(any("-p . compileTestJava" in j for j in joined))
        self.assertTrue(any("-p mod-a test --tests io.x.FooTest" in j for j in joined))

    def test_gate_output_with_invalid_utf8_does_not_raise(self):
        _write(self.wt, "mod-a/src/test/java/io/x/FooTest.java")
        noisy = self.tmp / "noisy.sh"
        noisy.write_text("#!/bin/sh\nprintf 'bad \\377 byte\\n'\nexit 1\n")
        noisy.chmod(0o755)
        result = gate.run_gate(self.wt, self.base, gradle=[str(noisy)])
        self.assertFalse(result.passed)
        self.assertIn("bad \ufffd byte", result.log_tail)

    def test_gate_timeout_is_a_failure(self):
        _write(self.wt, "mod-a/src/test/java/io/x/FooTest.java")
        slow = self.tmp / "slow.sh"
        slow.write_text("#!/bin/sh\nsleep 5\n")
        slow.chmod(0o755)
        result = gate.run_gate(self.wt, self.base, gradle=[str(slow)], timeout_s=1)
        self.assertFalse(result.passed)
        self.assertTrue(result.reason.startswith("command failed"))


class WorktreeTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.repo = make_repo(self.tmp)
        self.base = head_sha(self.repo)

    def test_worktree_commit_reset_roundtrip(self):
        wt = self.tmp / "wt"
        git_ops.create_worktree(self.repo, wt, None, self.base)
        self.assertEqual(git_ops.changed_files(wt, self.base), [])
        (wt / "New.java").write_text("class New {}\n")
        self.assertEqual(git_ops.changed_files(wt, self.base), ["New.java"])  # untracked included
        self.assertIn("+class New {}", git_ops.diff(wt, self.base))
        self.assertIn("New.java", git_ops.diffstat(wt, self.base))
        sha = git_ops.commit_all(wt, "add new")
        self.assertRegex(sha, r"^[0-9a-f]{40}$")
        self.assertIsNone(git_ops.commit_all(wt, "nothing"))
        self.assertEqual(git_ops.changed_files(wt, self.base), ["New.java"])  # committed still diffs vs base
        (wt / "Later.java").write_text("class Later {}\n")  # uncommitted on top
        self.assertEqual(git_ops.changed_files(wt, self.base), ["Later.java", "New.java"])
        git_ops.reset_hard(wt, self.base)
        self.assertEqual(git_ops.changed_files(wt, self.base), [])
        self.assertFalse((wt / "New.java").exists())

    def test_diff_exclude_pathspecs(self):
        wt = self.tmp / "wt-x"
        git_ops.create_worktree(self.repo, wt, None, self.base)
        _write(wt, "mod-a/src/main/java/x/A.java")
        _write(wt, "docs/superpowers/plans/x.md", "plan\n")
        _write(wt, ".superpowers/sdd/notes.md", "notes\n")
        exclude = ["docs/superpowers", ".superpowers"]
        for text in (git_ops.diff(wt, self.base), git_ops.diffstat(wt, self.base)):
            self.assertIn("docs/superpowers/plans/x.md", text)
        for text in (git_ops.diff(wt, self.base, exclude=exclude),
                     git_ops.diffstat(wt, self.base, exclude=exclude)):
            self.assertIn("A.java", text)
            self.assertNotIn("superpowers", text)

    def test_committed_only_ignores_uncommitted_and_untracked(self):
        wt = self.tmp / "wt-c"
        git_ops.create_worktree(self.repo, wt, None, self.base)
        _write(wt, "Committed.java", "class Committed {}\n")
        git_ops.commit_all(wt, "commit")
        _write(wt, "Untracked.java", "class Untracked {}\n")
        (wt / "build.gradle").write_text("// edited, uncommitted\n")
        text = git_ops.diff(wt, self.base, committed_only=True)
        self.assertIn("Committed.java", text)
        self.assertNotIn("Untracked.java", text)
        self.assertNotIn("edited, uncommitted", text)
        stat = git_ops.diffstat(wt, self.base, committed_only=True)
        self.assertIn("Committed.java", stat)
        self.assertNotIn("Untracked.java", stat)
        status = subprocess_out(wt, "status", "--porcelain")
        self.assertIn("?? Untracked.java", status)  # not intent-to-added

    def test_branch_worktree_and_removal(self):
        wt = self.tmp / "wt-b"
        git_ops.create_worktree(self.repo, wt, "swarm/test", self.base)
        branches = subprocess_out(self.repo, "branch", "--list", "swarm/test")
        self.assertIn("swarm/test", branches)
        git_ops.remove_worktree(self.repo, wt, delete_branch="swarm/test")
        self.assertFalse(wt.exists())
        self.assertEqual(subprocess_out(self.repo, "branch", "--list", "swarm/test").strip(), "")

    def test_remove_detached_worktree(self):
        wt = self.tmp / "wt-d"
        git_ops.create_worktree(self.repo, wt, None, self.base)
        (wt / "Dirty.java").write_text("x\n")
        git_ops.remove_worktree(self.repo, wt)
        self.assertFalse(wt.exists())


def subprocess_out(repo, *args):
    from tests.helpers import git
    return git(repo, *args)


if __name__ == "__main__":
    unittest.main()
