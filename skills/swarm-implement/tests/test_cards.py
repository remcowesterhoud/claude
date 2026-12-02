import unittest
from pathlib import Path

from swarm import cards
from swarm.gate import GateResult

PROMPTS = Path(__file__).resolve().parent.parent / "prompts"
KEYS = {"approach", "files_changed", "tests_added", "test_result", "known_gaps"}


def _gate(passed=True, reason=None):
    return GateResult(passed=passed, reason=reason, commands=[], log_tail="")


class CardsTest(unittest.TestCase):
    def test_parse_report_ok(self):
        text = (
            "Done.\n```json\n"
            '{"approach": "a", "files_changed": ["A.java"], "tests_added": ["ATest"],'
            ' "test_result": "pass", "known_gaps": "none"}\n```\n'
        )
        r = cards.parse_worker_report(text)
        self.assertTrue(r["parsed"])
        self.assertEqual(KEYS, KEYS & set(r))
        self.assertEqual("a", r["approach"])
        self.assertEqual(["A.java"], r["files_changed"])

    def test_parse_report_partial_fills_unknown(self):
        r = cards.parse_worker_report('```json\n{"approach": "a"}\n```')
        self.assertTrue(r["parsed"])
        self.assertEqual("unknown", r["known_gaps"])

    def test_parse_report_garbage(self):
        text = "x" * 3000 + "THE-END"
        r = cards.parse_worker_report(text)
        self.assertFalse(r["parsed"])
        self.assertEqual(text[-1500:], r["approach"])
        self.assertTrue(r["approach"].endswith("THE-END"))
        for k in KEYS - {"approach"}:
            self.assertEqual("unknown", r[k])

    def test_card_truncated(self):
        report = {
            "approach": "y" * 10000,
            "files_changed": ["A.java"],
            "tests_added": ["ATest"],
            "test_result": "pass",
            "known_gaps": "none",
            "parsed": True,
        }
        card = cards.build_card("w03", report, " A.java | 2 +-\n 1 file changed", _gate(False, "tests failed"))
        self.assertLessEqual(len(card), 2500)
        self.assertIn("### w03", card)
        self.assertIn("Gate: FAIL", card)
        self.assertIn("tests failed", card)

    def test_card_passing_gate_and_small(self):
        report = cards.parse_worker_report("no json here")
        card = cards.build_card("w01", report, "diffstat", _gate())
        self.assertTrue(card.startswith("### w01"))
        self.assertIn("Gate: PASS", card)
        self.assertIn("diffstat", card)

    def test_card_truncates_even_with_huge_other_fields(self):
        report = {k: "z" * 5000 for k in KEYS}
        card = cards.build_card("w07", report, "d" * 5000, _gate(False, "r" * 5000))
        self.assertLessEqual(len(card), 2500)
        self.assertIn("### w07", card)
        self.assertIn("Gate: FAIL", card)

    def test_prompts_exist_and_mention_contract(self):
        for name in ("worker.md", "judge.md", "comparator.md"):
            self.assertTrue((PROMPTS / name).is_file(), name)
        worker = (PROMPTS / "worker.md").read_text()
        self.assertIn("--tests", worker)
        self.assertIn("json", worker)
        judge = (PROMPTS / "judge.md").read_text()
        for word in ("finalists", "feedback", "winner", "PHASE: shortlist", "PHASE: feedback", "PHASE: pick"):
            self.assertIn(word, judge)
        self.assertIn("backwards_compatibility", (PROMPTS / "comparator.md").read_text())


if __name__ == "__main__":
    unittest.main()
