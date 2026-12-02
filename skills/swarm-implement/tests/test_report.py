import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from swarm import report

from tests.helpers import head_sha, make_repo
from tests.test_costs import entry, write_jsonl

SKILL_DIR = Path(__file__).resolve().parent.parent
SID = "sess-7"
T0 = datetime(2026, 12, 2, 9, 0, 0, tzinfo=timezone.utc)


def iso(dt):
    return dt.isoformat()


def fake_fetch(repo, ref):
    return {
        "number": 42,
        "title": "Fix the widget",
        "body": "The widget is broken.",
        "url": "https://github.com/o/r/issues/42",
        "comments": [
            {"author": {"login": "alice"}, "body": "Seen it too."},
            {"author": {"login": "bob"}, "body": "Same here."},
        ],
    }


def make_run(tmp, swarm_result=None, compare_result=None, marks=None, extra_run=None):
    run_dir = Path(tmp) / "run"
    run_dir.mkdir()
    meta = {"run_id": "20261202-090000-42", "repo": "/r", "base_sha": "abc", "issue_ref": "42",
            "session_id": SID, "normal_branch": "normal-b"}
    meta.update(extra_run or {})
    (run_dir / "run.json").write_text(json.dumps(meta))
    marks = marks if marks is not None else {
        "start": iso(T0),
        "swarm_started": iso(T0 + timedelta(minutes=5)),
        "ready": iso(T0 + timedelta(minutes=20)),
    }
    (run_dir / "marks.json").write_text(json.dumps(marks))
    (run_dir / "swarm_result.json").write_text(json.dumps(swarm_result or {
        "status": "ok", "reason": None, "winner": "w03", "winner_branch": "swarm/x/w03",
        "cost_usd": 0.123456, "calls": 12, "judge_fallbacks": [], "workers": [],
    }))
    (run_dir / "compare_result.json").write_text(json.dumps(compare_result or {
        "verdict": "swarm", "normal_gate": {"passed": True, "reason": ""}, "runs": [], "cost_usd": 0.5,
    }))
    return run_dir


def make_projects(tmp):
    root = Path(tmp) / "projects"
    write_jsonl(root / "proj" / f"{SID}.jsonl", [
        entry("r1", "claude-opus-5-5", {"input_tokens": 1_000_000},
              ts=iso(T0 + timedelta(minutes=1))),
        entry("r2", "claude-sonnet-5-5", {"output_tokens": 1_000_000},
              ts=iso(T0 + timedelta(minutes=10))),
    ])
    return root


class InitRunTest(unittest.TestCase):
    def test_init_creates_run_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp)
            runs_root = Path(tmp) / "runs"
            run_dir = report.init_run(repo, "42", SID, runs_root=runs_root, fetch_issue=fake_fetch)
            self.assertEqual(run_dir.parent, runs_root)
            self.assertRegex(run_dir.name, r"^\d{8}-\d{6}-42$")
            meta = json.loads((run_dir / "run.json").read_text())
            self.assertEqual(meta["base_sha"], head_sha(repo))
            self.assertEqual(meta["run_id"], run_dir.name)
            self.assertEqual(meta["issue_ref"], "42")
            self.assertEqual(meta["session_id"], SID)
            self.assertIsNone(meta["normal_branch"])
            issue = (run_dir / "issue.md").read_text()
            self.assertIn("Fix the widget", issue)
            self.assertIn("https://github.com/o/r/issues/42", issue)
            self.assertIn("The widget is broken.", issue)
            self.assertIn("**alice:** Seen it too.", issue)
            self.assertLess(issue.index("alice"), issue.index("bob"))
            marks = json.loads((run_dir / "marks.json").read_text())
            self.assertEqual(set(marks), {"start"})
            datetime.fromisoformat(marks["start"])


class MarkTest(unittest.TestCase):
    def test_mark_writes_timestamp_and_keeps_others(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = make_run(tmp, marks={"start": iso(T0)})
            report.mark(run_dir, "swarm_started", now=T0 + timedelta(minutes=5))
            report.mark(run_dir, "ready")
            marks = json.loads((run_dir / "marks.json").read_text())
            self.assertEqual(marks["start"], iso(T0))
            self.assertEqual(datetime.fromisoformat(marks["swarm_started"]), T0 + timedelta(minutes=5))
            self.assertIn("ready", marks)

    def test_mark_rejects_unknown_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = make_run(tmp)
            with self.assertRaises(ValueError):
                report.mark(run_dir, "start")


class BuildReportTest(unittest.TestCase):
    def test_mark_and_cost_slices(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = make_run(tmp)
            root = make_projects(tmp)
            rep = report.build_report(run_dir, projects_root=root, log_path=Path(tmp) / "log.jsonl")
            self.assertEqual(rep["costs"]["shared_understanding"], 4.0)
            self.assertEqual(rep["costs"]["normal_arm"], 10.0)
            self.assertEqual(rep["costs"]["swarm_arm"], 0.1235)
            self.assertEqual(rep["costs"]["comparison"], 0.5)
            self.assertEqual(rep["verdict"], "swarm")
            self.assertEqual(rep["swarm_status"], "ok")
            self.assertEqual(rep["winner_branch"], "swarm/x/w03")
            self.assertEqual(rep["normal_branch"], "normal-b")
            self.assertEqual(rep["run_id"], "20261202-090000-42")
            self.assertEqual(rep["issue_ref"], "42")
            self.assertEqual(json.loads((run_dir / "report.json").read_text()), rep)

    def test_unpriced_models_merged(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = make_run(tmp)
            root = Path(tmp) / "projects"
            write_jsonl(root / "p" / f"{SID}.jsonl", [
                entry("a", "claude-mystery-9", {"input_tokens": 100, "output_tokens": 50},
                      ts=iso(T0 + timedelta(minutes=1))),
                entry("b", "claude-mystery-9", {"input_tokens": 10},
                      ts=iso(T0 + timedelta(minutes=10))),
            ])
            rep = report.build_report(run_dir, projects_root=root, log_path=Path(tmp) / "log.jsonl")
            self.assertEqual(rep["costs"]["unpriced_models"], {"claude-mystery-9": 160})
            md = report.render_markdown(rep)
            self.assertIn("claude-mystery-9", md)
            self.assertIn("NOT included", md)

    def test_report_appends_log_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = make_run(tmp)
            root = make_projects(tmp)
            log = Path(tmp) / "nested" / "log.jsonl"
            report.build_report(run_dir, projects_root=root, log_path=log)
            report.build_report(run_dir, projects_root=root, log_path=log)
            lines = log.read_text().splitlines()
            self.assertEqual(len(lines), 2)
            self.assertEqual(json.loads(lines[0])["run_id"], "20261202-090000-42")

    def test_report_requires_ready_mark(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = make_run(tmp, marks={"start": iso(T0), "swarm_started": iso(T0)})
            with self.assertRaises(ValueError):
                report.build_report(run_dir, projects_root=make_projects(tmp),
                                    log_path=Path(tmp) / "log.jsonl")

    def test_report_requires_swarm_started_mark(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = make_run(tmp, marks={"start": iso(T0), "ready": iso(T0)})
            with self.assertRaises(ValueError):
                report.build_report(run_dir, projects_root=make_projects(tmp),
                                    log_path=Path(tmp) / "log.jsonl")


class MarkdownTest(unittest.TestCase):
    def _report(self, tmp, **kw):
        run_dir = make_run(tmp, **kw)
        return report.build_report(run_dir, projects_root=make_projects(tmp),
                                   log_path=Path(tmp) / "log.jsonl")

    def test_markdown_mentions_shared_not_charged(self):
        with tempfile.TemporaryDirectory() as tmp:
            md = report.render_markdown(self._report(tmp))
            self.assertIn("charged to neither arm", md)
            self.assertIn("swarm/x/w03", md)
            self.assertIn("normal-b", md)
            self.assertIn("swarm", md)
            self.assertIn("0.1235", md)

    def test_markdown_includes_locations_and_rationales(self):
        runs = [
            {"labels": {"A": "swarm", "B": "normal"}, "winner_label": "A", "winner_arm": "swarm",
             "rationale": "RATIONALE_ONE", "session_id": "c1", "scores": None},
            {"labels": {"A": "normal", "B": "swarm"}, "winner_label": "B", "winner_arm": "swarm",
             "rationale": "RATIONALE_TWO", "session_id": "c2", "scores": None},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            rep = self._report(
                tmp, swarm_result={
                    "status": "ok", "reason": None, "winner": "w03", "winner_branch": "swarm/x/w03",
                    "winner_rationale": "JUDGE_RATIONALE", "cost_usd": 0.1, "calls": 3,
                    "judge_fallbacks": [], "workers": []},
                compare_result={"verdict": "swarm", "normal_gate": None, "runs": runs, "cost_usd": 0.5})
            md = report.render_markdown(rep)
            self.assertIn(str(Path(tmp) / "run"), md)
            self.assertIn(str(Path(tmp) / "log.jsonl"), md)
            for text in ("RATIONALE_ONE", "RATIONALE_TWO", "JUDGE_RATIONALE"):
                self.assertIn(text, md)
            self.assertEqual(rep["winner_rationale"], "JUDGE_RATIONALE")

    def test_markdown_tolerates_missing_rationales(self):
        with tempfile.TemporaryDirectory() as tmp:
            md = report.render_markdown(self._report(tmp))
            self.assertNotIn("None", md.replace("none", ""))

    def test_missing_swarm_result_is_unknown_not_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = make_run(tmp)
            (run_dir / "swarm_result.json").unlink()
            rep = report.build_report(run_dir, projects_root=make_projects(tmp),
                                      log_path=Path(tmp) / "log.jsonl")
            self.assertIsNone(rep["costs"]["swarm_arm"])
            self.assertEqual(rep["costs"]["swarm_arm_note"], "unknown (no result)")
            md = report.render_markdown(rep)
            self.assertIn("| Swarm arm | unknown (no result) |", md)
            self.assertNotIn("| Swarm arm | 0.0000", md)

    def test_crashed_swarm_shows_partial_cost(self):
        with tempfile.TemporaryDirectory() as tmp:
            rep = self._report(tmp, swarm_result={
                "status": "crashed", "reason": "SystemExit: 143", "winner": None, "winner_branch": None,
                "cost_usd": 0.25, "calls": 4, "judge_fallbacks": [], "workers": []})
            self.assertEqual(rep["costs"]["swarm_arm"], 0.25)
            md = report.render_markdown(rep)
            self.assertIn("| Swarm arm | 0.2500 (partial: run crashed) |", md)
            self.assertIn("SystemExit: 143", md)

    def test_missing_and_crashed_comparison(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = make_run(tmp)
            (run_dir / "compare_result.json").unlink()
            rep = report.build_report(run_dir, projects_root=make_projects(tmp),
                                      log_path=Path(tmp) / "log.jsonl")
            self.assertIsNone(rep["costs"]["comparison"])
            self.assertIn("| Comparison | unknown (no result) |", report.render_markdown(rep))
        with tempfile.TemporaryDirectory() as tmp:
            rep = self._report(tmp, compare_result={
                "verdict": "crashed", "reason": "RuntimeError: x", "normal_gate": None,
                "runs": [], "cost_usd": 0.75})
            self.assertEqual(rep["costs"]["comparison"], 0.75)
            md = report.render_markdown(rep)
            self.assertIn("| Comparison | 0.7500 (partial: run crashed) |", md)
            self.assertIn("**crashed** (RuntimeError: x)", md)

    def test_markdown_no_contest_not_gated(self):
        with tempfile.TemporaryDirectory() as tmp:
            rep = self._report(tmp, swarm_result={
                "status": "failed", "reason": "no worker passed the gate", "winner": None,
                "winner_branch": None, "cost_usd": 0.0, "calls": 3, "judge_fallbacks": [],
                "workers": []},
                compare_result={"verdict": "no_contest", "normal_gate": None, "runs": [], "cost_usd": 0.0})
            self.assertIsNone(rep["normal_gate"])
            md = report.render_markdown(rep)
            self.assertIn("not gated", md)
            self.assertIn("no_contest", md)
            self.assertIn("no worker passed the gate", md)

    def test_markdown_surfaces_judge_fallbacks(self):
        with tempfile.TemporaryDirectory() as tmp:
            rep = self._report(tmp, swarm_result={
                "status": "ok", "reason": None, "winner": "w01", "winner_branch": "b",
                "cost_usd": 0.0, "calls": 3, "judge_fallbacks": ["shortlist: bad JSON"], "workers": []})
            md = report.render_markdown(rep)
            self.assertIn("shortlist: bad JSON", md)


class CliTest(unittest.TestCase):
    def _run(self, *args, env=None, cwd=None):
        return subprocess.run([sys.executable, str(SKILL_DIR / "swarm_cli.py"), *args],
                              capture_output=True, text=True, env=env, cwd=cwd)

    def test_cli_init_requires_session_env(self):
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CODE_SESSION_ID"}
        with tempfile.TemporaryDirectory() as tmp:
            res = self._run("init", "--issue", "42", "--repo", str(make_repo(tmp)), env=env, cwd=tmp)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("CLAUDE_CODE_SESSION_ID", res.stderr)
        self.assertNotIn("Traceback", res.stderr)

    def test_cli_mark_missing_run_dir_is_clean_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            res = self._run("mark", "--run-dir", str(Path(tmp) / "nope"), "ready", cwd=tmp)
        self.assertNotEqual(res.returncode, 0)
        self.assertNotIn("Traceback", res.stderr)

    def test_cli_mark_and_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = make_run(tmp, marks={"start": iso(T0)})
            res = self._run("mark", "--run-dir", str(run_dir), "swarm_started", cwd=tmp)
            self.assertEqual(res.returncode, 0, res.stderr)
            res = self._run("mark", "--run-dir", str(run_dir), "ready", cwd=tmp)
            self.assertEqual(res.returncode, 0, res.stderr)
            marks = json.loads((run_dir / "marks.json").read_text())
            self.assertEqual(set(marks), {"start", "swarm_started", "ready"})

    def test_cli_report_missing_marks_is_clean_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = make_run(tmp, marks={"start": iso(T0)})
            res = self._run("report", "--run-dir", str(run_dir), cwd=tmp)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("ready", res.stderr)
        self.assertNotIn("Traceback", res.stderr)


if __name__ == "__main__":
    unittest.main()
