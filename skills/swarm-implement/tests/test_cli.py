import contextlib
import io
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


if __name__ == "__main__":
    unittest.main()
