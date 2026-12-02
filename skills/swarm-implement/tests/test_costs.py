import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from swarm import costs

SID = "sess-1"
T0 = datetime(2026, 12, 2, 9, 0, 0, tzinfo=timezone.utc)
T1 = datetime(2026, 12, 2, 10, 0, 0, tzinfo=timezone.utc)


def entry(request_id, model, usage, ts="2026-12-02T09:30:00.000Z", type_="assistant"):
    return {
        "type": type_,
        "requestId": request_id,
        "timestamp": ts,
        "message": {"model": model, "usage": usage},
    }


def write_jsonl(path: Path, entries):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(e) for e in entries) + "\n")


class PriceUsageTest(unittest.TestCase):
    def test_price_usage_opus(self):
        usage = {"input_tokens": 1_000_000, "output_tokens": 1_000_000}
        self.assertAlmostEqual(costs.price_usage("claude-opus-5-5", usage), 24.00)

    def test_price_usage_cache_split(self):
        usage = {
            "cache_creation": {
                "ephemeral_5m_input_tokens": 1_000_000,
                "ephemeral_1h_input_tokens": 1_000_000,
            },
            "cache_read_input_tokens": 1_000_000,
        }
        self.assertAlmostEqual(
            costs.price_usage("claude-sonnet-5-5", usage), 2.50 + 4.00 + 0.10
        )

    def test_cache_creation_without_split_is_5m(self):
        usage = {"cache_creation_input_tokens": 1_000_000}
        self.assertAlmostEqual(costs.price_usage("claude-sonnet-5-5", usage), 2.50)

    def test_haiku_long_context_tier(self):
        usage = {
            "input_tokens": 50_000,
            "cache_read_input_tokens": 60_000,
            "output_tokens": 1_000_000,
        }
        # 110k prompt tokens > 100k: output at 2.50/MTok, input 0.50, read 0.05
        expected = 2.50 + 50_000 * 0.50 / 1e6 + 60_000 * 0.05 / 1e6
        self.assertAlmostEqual(costs.price_usage("claude-haiku-5-5", usage), expected)

    def test_haiku_short_context_tier(self):
        usage = {"input_tokens": 50_000, "output_tokens": 1_000_000}
        expected = 0.50 + 50_000 * 0.10 / 1e6
        self.assertAlmostEqual(costs.price_usage("claude-haiku-5-5", usage), expected)

    def test_haiku45_dated_id(self):
        usage = {"output_tokens": 1_000_000}
        self.assertAlmostEqual(
            costs.price_usage("claude-haiku-4-5-20251001", usage), 5.00
        )

    def test_unknown_model_returns_none(self):
        self.assertIsNone(costs.price_usage("claude-future-9", {"output_tokens": 1}))


class SessionCostTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def cost(self):
        return costs.session_cost(SID, T0, T1, projects_root=self.root)

    def test_dedupes_by_request_id(self):
        usage = {"output_tokens": 1_000_000}
        write_jsonl(
            self.root / "-proj" / f"{SID}.jsonl",
            [entry("req_1", "claude-opus-5-5", usage) for _ in range(3)],
        )
        result = self.cost()
        self.assertEqual(result.requests, 1)
        self.assertAlmostEqual(result.total_usd, 20.00)
        self.assertAlmostEqual(result.by_model["claude-opus-5-5"], 20.00)

    def test_keeps_highest_output_tokens_per_request_id(self):
        # Streamed partial entries share a requestId; only the last (largest) is final.
        usages = [{"output_tokens": n} for n in (16, 16, 16, 479)]
        write_jsonl(
            self.root / "-proj" / f"{SID}.jsonl",
            [entry("req_1", "claude-opus-5-5", u) for u in usages],
        )
        result = self.cost()
        self.assertEqual(result.requests, 1)
        self.assertAlmostEqual(result.total_usd, 479 * 20.00 / 1e6)

    def test_skips_synthetic_and_zero_token_entries(self):
        write_jsonl(
            self.root / "-proj" / f"{SID}.jsonl",
            [
                entry("req_1", "<synthetic>", {"output_tokens": 500}),
                entry("req_2", "claude-opus-5-5", {"input_tokens": 0, "output_tokens": 0}),
                entry("req_3", "claude-opus-5-5", {"output_tokens": 1_000_000}),
            ],
        )
        result = self.cost()
        self.assertEqual(result.requests, 1)
        self.assertEqual(result.unpriced_models, {})
        self.assertAlmostEqual(result.total_usd, 20.00)

    def test_iterations_summed_per_model(self):
        usage = {
            "input_tokens": 1,
            "output_tokens": 1,
            "iterations": [
                {"type": "message", "input_tokens": 1_000_000, "output_tokens": 0},
                {
                    "type": "advisor_message",
                    "model": "claude-opus-5-5",
                    "input_tokens": 1_000_000,
                    "output_tokens": 1_000_000,
                },
            ],
        }
        write_jsonl(
            self.root / "-proj" / f"{SID}.jsonl",
            [entry("req_1", "claude-sonnet-5-5", usage)],
        )
        result = self.cost()
        self.assertAlmostEqual(result.by_model["claude-sonnet-5-5"], 2.00)
        self.assertAlmostEqual(result.by_model["claude-opus-5-5"], 24.00)
        self.assertAlmostEqual(result.total_usd, 26.00)

    def test_time_window(self):
        usage = {"output_tokens": 1_000_000}
        write_jsonl(
            self.root / "-proj" / f"{SID}.jsonl",
            [
                entry("req_before", "claude-opus-5-5", usage, ts="2026-12-02T08:59:59Z"),
                entry("req_in", "claude-opus-5-5", usage, ts="2026-12-02T09:30:00Z"),
                entry("req_after", "claude-opus-5-5", usage, ts="2026-12-02T10:00:01Z"),
            ],
        )
        result = self.cost()
        self.assertEqual(result.requests, 1)
        self.assertAlmostEqual(result.total_usd, 20.00)

    def test_includes_subagents(self):
        usage = {"output_tokens": 1_000_000}
        write_jsonl(
            self.root / "-proj" / f"{SID}.jsonl",
            [entry("req_main", "claude-opus-5-5", usage)],
        )
        write_jsonl(
            self.root / "-proj" / SID / "subagents" / "agent-x.jsonl",
            [entry("req_sub", "claude-haiku-5-5", usage)],
        )
        (self.root / "-proj" / SID / "subagents" / "agent-x.meta.json").write_text("{}")
        result = self.cost()
        self.assertEqual(result.requests, 2)
        self.assertAlmostEqual(result.by_model["claude-haiku-5-5"], 0.50)
        self.assertAlmostEqual(result.total_usd, 20.50)

    def test_finds_transcript_in_any_project_dir(self):
        write_jsonl(
            self.root / "-other-dir" / f"{SID}.jsonl",
            [entry("req_1", "claude-opus-5-5", {"output_tokens": 1_000_000})],
        )
        self.assertAlmostEqual(self.cost().total_usd, 20.00)

    def test_ignores_non_assistant_and_usage_less_lines(self):
        path = self.root / "-proj" / f"{SID}.jsonl"
        write_jsonl(
            path,
            [
                entry("req_u", "claude-opus-5-5", {"output_tokens": 1}, type_="user"),
                {"type": "assistant", "requestId": "req_n", "timestamp": "2026-12-02T09:30:00Z",
                 "message": {"model": "claude-opus-5-5"}},
            ],
        )
        with path.open("a") as f:
            f.write("not json\n")
        result = self.cost()
        self.assertEqual(result.requests, 0)
        self.assertEqual(result.total_usd, 0)

    def test_unknown_model_reported_not_zero(self):
        write_jsonl(
            self.root / "-proj" / f"{SID}.jsonl",
            [
                entry(
                    "req_1",
                    "claude-future-9",
                    {"input_tokens": 100, "output_tokens": 50, "cache_read_input_tokens": 25},
                )
            ],
        )
        result = self.cost()
        self.assertEqual(result.unpriced_models, {"claude-future-9": 175})
        self.assertEqual(result.total_usd, 0)
        self.assertNotIn("claude-future-9", result.by_model)

    def test_missing_session_is_empty(self):
        result = self.cost()
        self.assertEqual(result.requests, 0)
        self.assertEqual(result.total_usd, 0)


if __name__ == "__main__":
    unittest.main()
