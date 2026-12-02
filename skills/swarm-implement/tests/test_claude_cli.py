import json
import os
import signal
import tempfile
import threading
import time
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from swarm import claude_cli

FAKE = Path(__file__).parent / "fakes" / "fake_claude.py"


class FakeClaudeCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.cwd = self.tmp / "cwd"
        self.cwd.mkdir()
        self.prompt_file = self.tmp / "worker.md"
        self.prompt_file.write_text("system prompt")
        self.log = self.tmp / "log.jsonl"
        self.rules_path = self.tmp / "rules.json"
        env = {
            "SWARM_CLAUDE_BIN": str(FAKE),
            "FAKE_CLAUDE_RULES": str(self.rules_path),
            "FAKE_CLAUDE_LOG": str(self.log),
        }
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def set_rules(self, rules):
        self.rules_path.write_text(json.dumps(rules))

    def logged(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def run_claude(self, prompt="hello", **kw):
        kw.setdefault("model", "claude-haiku-5-5")
        return claude_cli.run_claude(
            prompt, cwd=self.cwd, system_prompt_file=self.prompt_file, **kw
        )


class TestRunClaude(FakeClaudeCase):
    def test_parses_result_object(self):
        self.set_rules([{"match": "hello", "result": "done!", "cost": 0.0123}])
        res = self.run_claude()
        self.assertEqual(res.text, "done!")
        uuid.UUID(res.session_id)  # fresh calls run under a generated --session-id
        argv = self.logged()[0]["argv"]
        self.assertEqual(argv[argv.index("--session-id") + 1], res.session_id)
        self.assertAlmostEqual(res.cost_usd, 0.0123)
        self.assertFalse(res.is_error)
        self.assertIsNone(res.error)

    def test_parses_event_list(self):
        events = [
            {"type": "system", "subtype": "init"},
            {"type": "result", "result": "first", "session_id": "s-a", "total_cost_usd": 0.5},
            {"type": "assistant", "message": "x"},
            {"type": "result", "result": "final", "session_id": "s-b", "total_cost_usd": 0.25,
             "is_error": False},
            {"type": "system", "subtype": "trailer"},
        ]
        self.set_rules([{"match": "hello", "raw_stdout": json.dumps(events)}])
        res = self.run_claude()
        self.assertEqual(res.text, "final")
        self.assertEqual(res.session_id, "s-b")
        self.assertAlmostEqual(res.cost_usd, 0.25)
        self.assertFalse(res.is_error)

    def test_flags_passed(self):
        self.set_rules([{"match": "hello", "result": "ok"}])
        self.run_claude(
            tools=[],
            allowed_tools=["Read", "Bash(./gradlew *)"],
            disallowed_tools=["Agent", "AskUserQuestion"],
            permission_mode="acceptEdits",
            max_budget_usd=1.5,
        )
        argv = self.logged()[0]["argv"]
        self.assertEqual(argv[argv.index("--model") + 1], "claude-haiku-5-5")
        self.assertIn("--disable-slash-commands", argv)
        self.assertEqual(argv[argv.index("--output-format") + 1], "json")
        # The prompt travels on stdin: `-p` has no value in argv.
        self.assertTrue(argv[argv.index("-p") + 1].startswith("--"))
        self.assertNotIn("hello", argv)
        self.assertEqual(self.logged()[0]["prompt"], "hello")
        self.assertEqual(
            argv[argv.index("--append-system-prompt-file") + 1], str(self.prompt_file)
        )
        i = argv.index("--tools")
        self.assertEqual(argv[i + 1], "")
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "acceptEdits")
        self.assertEqual(argv[argv.index("--max-budget-usd") + 1], "1.5")
        i = argv.index("--allowedTools")
        self.assertEqual(argv[i + 1 : i + 3], ["Read", "Bash(./gradlew *)"])
        i = argv.index("--disallowedTools")
        self.assertEqual(argv[i + 1 : i + 3], ["Agent", "AskUserQuestion"])
        self.assertEqual(self.logged()[0]["cwd"], str(self.cwd.resolve()))

    def test_isolation_flags_always_present(self):
        self.set_rules([{"match": "hello", "result": "ok"}])
        self.run_claude()
        self.run_claude(tools=["Read"], resume="sess-1")
        for entry in self.logged():
            argv = entry["argv"]
            i = argv.index("--setting-sources")
            self.assertEqual(argv[i + 1], "")
            self.assertIn("--strict-mcp-config", argv)

    def test_child_env_drops_session_vars_keeps_swarm_and_fake(self):
        self.set_rules([{"match": "hello", "result": "ok"}])
        leaked = {
            "CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "parent-sess", "CLAUDE_CODE_CHILD_SESSION": "1",
            "CLAUDE_CODE_SESSION_ATTENDED": "1", "CLAUDE_PID": "123",
            "CLAUDE_CODE_MESSAGING_SOCKET": "/tmp/s", "CLAUDE_CODE_MESSAGING_TOKEN": "t",
            "CLAUDE_CODE_ENTRYPOINT": "cli",
        }
        with mock.patch.dict(os.environ, leaked):
            res = self.run_claude()
            self.assertEqual(os.environ["CLAUDE_CODE_SESSION_ID"], "parent-sess")  # parent env untouched
        self.assertFalse(res.is_error, res.error)  # SWARM_CLAUDE_BIN / FAKE_* survived
        self.assertFalse(self.logged()[0]["has_session_env"])

    def test_huge_prompt_goes_via_stdin(self):
        self.set_rules([{"match": "needle", "result": "ok"}])
        prompt = "needle " + "x" * 3_000_000  # would hit E2BIG as an argv element
        res = self.run_claude(prompt)
        self.assertFalse(res.is_error, res.error)
        entry = self.logged()[0]
        self.assertEqual(entry["prompt"], prompt)
        self.assertNotIn(prompt, entry["argv"])

    def test_tools_list_and_omitted(self):
        self.set_rules([{"match": "hello", "result": "ok"}])
        self.run_claude(tools=["Read", "Grep", "Glob"])
        self.run_claude()
        first, second = [e["argv"] for e in self.logged()]
        i = first.index("--tools")
        self.assertEqual(first[i + 1 : i + 4], ["Read", "Grep", "Glob"])
        self.assertNotIn("--tools", second)
        self.assertNotIn("--resume", second)

    def test_resume_keeps_session(self):
        self.set_rules([{"match": "hello", "result": "ok"}])
        res = self.run_claude(resume="sess-1")
        argv = self.logged()[0]["argv"]
        self.assertEqual(argv[argv.index("--resume") + 1], "sess-1")
        self.assertEqual(res.session_id, "sess-1")

    def test_cli_error_not_raised(self):
        self.set_rules([{"match": "hello", "raw_stdout": "boom, not json", "exit": 2}])
        res = self.run_claude()
        self.assertTrue(res.is_error)
        self.assertTrue(res.error)

    def test_json_is_error_flag(self):
        self.set_rules([{"match": "hello", "result": "bad", "is_error": True}])
        res = self.run_claude()
        self.assertTrue(res.is_error)
        self.assertTrue(res.error)

    def test_timeout_not_raised(self):
        self.set_rules([{"match": "hello", "result": "ok", "sleep": 5}])
        res = self.run_claude(timeout_s=1)
        self.assertTrue(res.is_error)
        self.assertIn("timeout", res.error.lower())

    def test_missing_binary_not_raised(self):
        with mock.patch.dict(os.environ, {"SWARM_CLAUDE_BIN": str(self.tmp / "nope")}):
            res = self.run_claude()
        self.assertTrue(res.is_error)


FIXED_SID = uuid.UUID("12345678-1234-5678-1234-567812345678")
T0 = datetime(2026, 12, 2, 9, 0, 0, tzinfo=timezone.utc)


def _transcript_entry(request_id, ts, output_tokens):
    return {
        "type": "assistant", "requestId": request_id, "timestamp": ts.isoformat(),
        "message": {"model": "claude-opus-5-5", "usage": {"output_tokens": output_tokens}},
    }


class TestErrorCostEstimate(FakeClaudeCase):
    def setUp(self):
        super().setUp()
        self.projects = self.tmp / "projects"
        self.sid = str(FIXED_SID)
        uuid_patch = mock.patch("swarm.claude_cli.uuid.uuid4", return_value=FIXED_SID)
        uuid_patch.start()
        self.addCleanup(uuid_patch.stop)

    def write_transcript(self, entries, sid=None):
        path = self.projects / "-proj" / f"{sid or self.sid}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(json.dumps(e) for e in entries) + "\n")

    def run_err(self, **kw):
        return self.run_claude(projects_root=self.projects, **kw)

    def test_fresh_call_passes_session_id_and_returns_it_on_error(self):
        self.set_rules([{"match": "hello", "raw_stdout": "boom", "exit": 2}])
        res = self.run_err()
        self.assertTrue(res.is_error)
        self.assertEqual(res.session_id, self.sid)
        argv = self.logged()[0]["argv"]
        self.assertEqual(argv[argv.index("--session-id") + 1], self.sid)

    def test_resumed_call_has_no_session_id_flag(self):
        self.set_rules([{"match": "hello", "result": "ok"}])
        self.run_err(resume="sess-1")
        self.assertNotIn("--session-id", self.logged()[0]["argv"])

    def test_is_error_with_zero_cost_is_estimated_from_transcript(self):
        self.write_transcript([_transcript_entry("r1", T0, 1_000_000)])
        self.set_rules([{"match": "hello", "result": "bad", "is_error": True, "cost": 0}])
        res = self.run_err()
        self.assertTrue(res.is_error)
        self.assertAlmostEqual(res.cost_usd, 20.00)
        self.assertTrue(res.cost_estimated)

    def test_timeout_is_estimated_from_transcript(self):
        self.write_transcript([_transcript_entry("r1", T0, 500_000)])
        self.set_rules([{"match": "hello", "result": "ok", "sleep": 5}])
        res = self.run_err(timeout_s=1)
        self.assertIn("timeout", res.error.lower())
        self.assertAlmostEqual(res.cost_usd, 10.00)
        self.assertTrue(res.cost_estimated)
        self.assertEqual(res.session_id, self.sid)

    def test_resumed_error_prices_only_the_call_window(self):
        self.write_transcript([
            _transcript_entry("old", T0 - timedelta(days=1), 1_000_000),
            _transcript_entry("in", T0 + timedelta(seconds=30), 250_000),
            _transcript_entry("later", T0 + timedelta(hours=1), 1_000_000),
        ], sid="sess-1")
        self.set_rules([{"match": "hello", "result": "bad", "is_error": True}])
        with mock.patch("swarm.claude_cli._now", side_effect=[T0, T0 + timedelta(minutes=1)]):
            res = self.run_err(resume="sess-1")
        self.assertAlmostEqual(res.cost_usd, 5.00)
        self.assertTrue(res.cost_estimated)

    def test_missing_transcript_leaves_cost_zero(self):
        self.set_rules([{"match": "hello", "result": "bad", "is_error": True}])
        res = self.run_err()
        self.assertEqual(res.cost_usd, 0.0)
        self.assertFalse(res.cost_estimated)

    def test_reported_cost_is_not_replaced(self):
        self.write_transcript([_transcript_entry("r1", T0, 1_000_000)])
        self.set_rules([{"match": "hello", "result": "bad", "is_error": True, "cost": 0.25}])
        res = self.run_err()
        self.assertAlmostEqual(res.cost_usd, 0.25)
        self.assertFalse(res.cost_estimated)

    def test_success_is_not_estimated(self):
        self.write_transcript([_transcript_entry("r1", T0, 1_000_000)])
        self.set_rules([{"match": "hello", "result": "ok", "cost": 0.0}])
        res = self.run_err()
        self.assertEqual(res.cost_usd, 0.0)
        self.assertFalse(res.cost_estimated)


class TestKillAllChildren(FakeClaudeCase):
    def setUp(self):
        super().setUp()
        claude_cli.clear_abort()
        self.addCleanup(claude_cli.clear_abort)
        self.addCleanup(claude_cli.kill_all_children)  # never leak a sleeping child

    def start_call(self, **kw):
        out = {}
        t = threading.Thread(target=lambda: out.update(res=self.run_claude(**kw)))
        t.start()
        deadline = time.monotonic() + 10
        while not claude_cli._children and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(claude_cli._children, "child never registered")
        return t, out

    def test_registry_tracks_live_child_and_empties_afterwards(self):
        self.set_rules([{"match": "hello", "result": "ok", "sleep": 1}])
        t, out = self.start_call()
        self.assertEqual(len(claude_cli._children), 1)
        t.join(10)
        self.assertFalse(out["res"].is_error)
        self.assertEqual(claude_cli._children, set())

    def test_kill_all_children_terminates_sleeping_child(self):
        self.set_rules([{"match": "hello", "result": "ok", "sleep": 60}])
        t, out = self.start_call()
        started = time.monotonic()
        claude_cli.kill_all_children()
        t.join(10)
        self.assertFalse(t.is_alive())
        self.assertLess(time.monotonic() - started, 10)
        self.assertTrue(out["res"].is_error)
        self.assertEqual(claude_cli._children, set())

    def test_kill_all_children_escalates_to_sigkill(self):
        stubborn = self.tmp / "stubborn_claude.sh"  # ignores SIGTERM (and passes the ignore to its children)
        stubborn.write_text("#!/bin/sh\ntrap '' TERM\nsleep 60\n")
        stubborn.chmod(0o755)
        with mock.patch.dict(os.environ, {"SWARM_CLAUDE_BIN": str(stubborn)}), \
                mock.patch.object(claude_cli, "KILL_GRACE_S", 0.5):
            t, out = self.start_call()
            started = time.monotonic()
            claude_cli.kill_all_children()
            t.join(10)
        self.assertFalse(t.is_alive())
        self.assertLess(time.monotonic() - started, 8)
        self.assertEqual(claude_cli._children, set())

    def test_no_new_calls_after_kill(self):
        self.set_rules([{"match": "hello", "result": "ok"}])
        claude_cli.kill_all_children()
        res = self.run_claude()
        self.assertTrue(res.is_error)
        self.assertIn("abort", res.error.lower())
        self.assertFalse(self.log.exists())  # claude was never started
        claude_cli.clear_abort()
        self.assertFalse(self.run_claude().is_error)


class TestInstallHandlers(unittest.TestCase):
    def test_installs_in_main_thread_and_restores(self):
        before = (signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGHUP))
        restore = claude_cli.install_termination_handlers()
        self.assertTrue(callable(signal.getsignal(signal.SIGTERM)))
        self.assertNotEqual(signal.getsignal(signal.SIGTERM), before[0])
        self.assertNotEqual(signal.getsignal(signal.SIGHUP), before[1])
        restore()
        self.assertEqual((signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGHUP)), before)

    def test_handler_kills_children_then_exits_143(self):
        restore = claude_cli.install_termination_handlers()
        self.addCleanup(restore)
        self.addCleanup(claude_cli.clear_abort)
        with mock.patch.object(claude_cli, "kill_all_children") as kill:
            with self.assertRaises(SystemExit) as cm:
                signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
        self.assertEqual(cm.exception.code, 143)
        kill.assert_called_once()

    def test_not_installed_off_main_thread(self):
        before = signal.getsignal(signal.SIGTERM)
        seen = {}

        def work():
            restore = claude_cli.install_termination_handlers()
            seen["during"] = signal.getsignal(signal.SIGTERM)
            restore()

        t = threading.Thread(target=work)
        t.start()
        t.join()
        self.assertEqual(seen["during"], before)


class TestDecoding(FakeClaudeCase):
    def test_invalid_utf8_output_is_replaced_not_raised(self):
        wrapper = self.tmp / "bad_bytes_claude.sh"
        wrapper.write_text(
            "#!/bin/sh\ncat >/dev/null\n"
            "printf '{\"type\":\"result\",\"result\":\"a\\377b\",\"session_id\":\"s\",\"total_cost_usd\":0.1}'\n"
        )
        wrapper.chmod(0o755)
        with mock.patch.dict(os.environ, {"SWARM_CLAUDE_BIN": str(wrapper)}):
            res = self.run_claude()
        self.assertFalse(res.is_error, res.error)
        self.assertEqual(res.text, "a\ufffdb")


class TestFakeClaude(FakeClaudeCase):
    def test_write_creates_files_and_matches_prompt_file_basename(self):
        self.set_rules([
            {"match": "nomatch", "result": "wrong"},
            {"match": "worker.md", "result": "by-basename", "write": {"a/b.txt": "hi"}},
        ])
        res = self.run_claude()
        self.assertEqual(res.text, "by-basename")
        self.assertEqual((self.cwd / "a" / "b.txt").read_text(), "hi")


class TestExtractJson(unittest.TestCase):
    def test_extract_json_fenced_and_bare(self):
        fenced = 'intro\n```json\n{"a": 1}\n```\nmid\n```json\n{"b": {"c": 2}}\n```\nbye'
        self.assertEqual(claude_cli.extract_json(fenced), {"b": {"c": 2}})
        bare = 'Result follows {"x": 1} and finally {"ok": true, "n": {"k": "}"}}'
        self.assertEqual(claude_cli.extract_json(bare), {"ok": True, "n": {"k": "}"}})
        self.assertIsNone(claude_cli.extract_json("no json here { nope"))
        self.assertIsNone(claude_cli.extract_json(""))


if __name__ == "__main__":
    unittest.main()
