import contextlib
import io
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import swarm_cli


class GradleOverrideTest(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.addCleanup(stack.close)

    def test_run_passes_split_gradle_override(self):
        with mock.patch("swarm.orchestrator.run_swarm", return_value={"status": "ok"}) as run:
            code = swarm_cli.main(["run", "--run-dir", "/x", "--gradle", "./gradlew -q --offline"])
        self.assertEqual(code, 0)
        self.assertEqual(run.call_args.kwargs["gradle"], ["./gradlew", "-q", "--offline"])

    def test_run_default_gradle_is_none(self):
        with mock.patch("swarm.orchestrator.run_swarm", return_value={"status": "ok"}) as run:
            swarm_cli.main(["run", "--run-dir", "/x"])
        self.assertIsNone(run.call_args.kwargs["gradle"])

    def test_compare_passes_split_gradle_override(self):
        with mock.patch("swarm.compare.run_compare", return_value={"verdict": "tie", "cost_usd": 0.0}) as cmp:
            code = swarm_cli.main(["compare", "--run-dir", "/x", "--normal-branch", "b",
                                   "--gradle", "./gradlew --foo"])
        self.assertEqual(code, 0)
        self.assertEqual(cmp.call_args.kwargs["gradle"], ["./gradlew", "--foo"])


class DetachTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.run_dir = Path(self._tmp.name)

    def _main(self, argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = swarm_cli.main(argv)
        return code, out.getvalue()

    def test_run_detach_relaunches_without_detach(self):
        proc = mock.Mock(pid=4242)
        with mock.patch("swarm_cli.subprocess.Popen", return_value=proc) as popen, \
                mock.patch("swarm.orchestrator.run_swarm") as run:
            code, out = self._main(["run", "--run-dir", str(self.run_dir), "--workers", "3", "--detach"])
        self.assertEqual(code, 0)
        run.assert_not_called()  # the parent returns immediately
        argv = popen.call_args.args[0]
        self.assertEqual(argv[0], sys.executable)
        self.assertTrue(argv[1].endswith("swarm_cli.py"))
        self.assertEqual(argv[2:], ["run", "--run-dir", str(self.run_dir), "--workers", "3"])
        self.assertNotIn("--detach", argv)
        kw = popen.call_args.kwargs
        self.assertIs(kw["start_new_session"], True)
        self.assertEqual(kw["stdin"], subprocess.DEVNULL)
        self.assertEqual(kw["stderr"], subprocess.STDOUT)
        self.assertEqual((self.run_dir / "run.pid").read_text().strip(), "4242")
        self.assertEqual(out.strip(), f"started pid=4242 log={self.run_dir / 'run.log'}")

    def test_compare_detach_uses_compare_files(self):
        proc = mock.Mock(pid=77)
        with mock.patch("swarm_cli.subprocess.Popen", return_value=proc) as popen:
            code, out = self._main(["compare", "--run-dir", str(self.run_dir), "--normal-branch", "b", "--detach"])
        self.assertEqual(code, 0)
        self.assertNotIn("--detach", popen.call_args.args[0])
        self.assertEqual((self.run_dir / "compare.pid").read_text().strip(), "77")
        self.assertEqual(out.strip(), f"started pid=77 log={self.run_dir / 'compare.log'}")

    def test_detach_really_returns_at_once_and_child_logs(self):
        # No run.json, so the relaunched child fails fast; proves it runs, without --detach, in the background.
        res = subprocess.run([sys.executable, str(Path(swarm_cli.__file__)), "run", "--run-dir", str(self.run_dir),
                              "--detach"], capture_output=True, text=True, timeout=30)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertRegex(res.stdout, r"^started pid=\d+ log=.*run\.log\n$")
        pid = int((self.run_dir / "run.pid").read_text())
        log = self.run_dir / "run.log"
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and "swarm_cli.py run:" not in (log.read_text() if log.exists() else ""):
            time.sleep(0.1)
        self.assertIn("swarm_cli.py run:", log.read_text())
        self.assertTrue(pid > 0)


if __name__ == "__main__":
    unittest.main()
