#!/usr/bin/env python3
"""Unit tests for stats.build_stats (pure aggregator, no Mem0/LLM).

Run: python3 -m unittest bench.tests.test_stats -v
"""
import unittest
from datetime import datetime, timezone

import stats


def row(id_, *, created="2026-12-09T10:00:00+00:00", updated=None, meta=None, agent_id="opencode"):
    r = {
        "id": id_,
        "memory": f"fact {id_}",
        "created_at": created,
        "updated_at": updated or created,
        "agent_id": agent_id,
        "metadata": dict(meta or {}),
    }
    return r


NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)


class TestBuildStats(unittest.TestCase):
    def rows(self):
        return [
            row("a1", meta={"project": "proj-mem0", "host": "h1", "os": "linux",
                            "tags": "mem0,git", "status": "superseded",
                            "supersedes": None, "superseded_by": "a2",
                            "valid_until": "2026-12-09T11:00:00+00:00",
                            "entities": "[\"/app\"]"}),
            row("a2", created="2026-12-09T11:00:00+00:00",
                updated="2026-12-10T09:00:00+00:00",
                meta={"project": "proj-mem0", "host": "h1", "os": "linux",
                      "tags": "mem0", "status": "active", "rev": 2,
                      "supersedes": "a1", "valid_from": "2026-12-09T11:00:00+00:00",
                      "entities": "[\"/app\", \"mem0\"]"}),
            # legacy: no status, no project/host/tags/entities
            row("b1", created="2026-12-08T08:00:00+00:00", meta={}, agent_id=None),
            row("c1", created="2026-12-10T01:00:00+00:00",
                meta={"project": "proj-infra", "host": "h2", "os": "cachyos",
                      "entities": "[\"/mnt/x\"]"}),
        ]

    def test_totals_and_groups(self):
        s = stats.build_stats(self.rows(), {}, user_id="xharlse", now=NOW, queue_depth=3)
        t = s["totals"]
        self.assertEqual(t["memories"], 4)
        self.assertEqual(t["active"], 3)  # a2, c1, legacy b1
        self.assertEqual(t["superseded"], 1)
        self.assertEqual(t["legacy_no_status"], 2)  # b1, c1
        self.assertEqual(t["projects"], 2)
        self.assertEqual(t["hosts"], 2)
        self.assertEqual(t["agents"], 1)
        self.assertEqual(t["chains"], 3)  # {a1,a2}, {b1}, {c1}
        self.assertGreaterEqual(t["entities"], 3)
        self.assertGreaterEqual(t["links"], 3)
        bt = {g["key"]: g for g in s["by_project"]}
        self.assertEqual(bt["proj-mem0"]["count"], 2)
        self.assertEqual(bt["proj-mem0"]["superseded"], 1)
        self.assertFalse(s["truncated"])

    def test_quality_flags(self):
        s = stats.build_stats(self.rows(), {}, now=NOW)
        q = s["quality"]
        self.assertEqual(q["missing_project"], 1)
        self.assertEqual(q["missing_host"], 1)
        self.assertEqual(q["missing_agent"], 1)
        self.assertEqual(q["missing_tags"], 2)
        self.assertEqual(q["missing_entities"], 1)  # only b1 has none stored
        self.assertEqual(q["superseded_without_link"], 0)
        self.assertEqual(q["superseded_without_valid_until"], 0)

    def test_truncated_at_scan_limit(self):
        s = stats.build_stats(self.rows(), {}, scan_limit=4, now=NOW)
        self.assertTrue(s["truncated"])
        self.assertEqual(s["scanned"], 4)
        self.assertEqual(s["scan_limit"], 4)

    def test_activity_zero_filled_14_days(self):
        s = stats.build_stats(self.rows(), {}, now=NOW)
        self.assertEqual(len(s["activity"]), 14)
        by_date = {d["date"]: d for d in s["activity"]}
        self.assertEqual(by_date["2026-12-09"]["created"], 2)
        self.assertEqual(by_date["2026-12-10"]["created"], 1)
        self.assertEqual(by_date["2026-12-10"]["updated"], 1)  # a2 updated later
        self.assertEqual(by_date["2026-12-01"]["created"], 0)

    def test_tasks_percentiles_and_errors(self):
        tasks = {
            f"t{i}": {"status": "completed", "latency_ms": i * 100.0,
                      "result_count": 1, "created_at": "2026-12-10T10:00:00+00:00"}
            for i in range(1, 11)
        }
        tasks["bad"] = {"status": "failed", "error": "boom",
                        "created_at": "2026-12-10T11:00:00+00:00"}
        s = stats.build_stats(self.rows(), tasks, now=NOW, queue_depth=2)
        ts = s["tasks"]
        self.assertEqual(ts["queue_depth"], 2)
        self.assertEqual(ts["by_status"]["completed"], 10)
        self.assertEqual(ts["by_status"]["failed"], 1)
        self.assertEqual(ts["p50_ms"], 550.0)
        self.assertEqual(ts["p95_ms"], 955.0)
        self.assertEqual(ts["avg_results"], 1.0)
        self.assertEqual(len(ts["recent_errors"]), 1)
        self.assertEqual(ts["recent_errors"][0]["error"], "boom")

    def test_recent_sorted_by_updated(self):
        s = stats.build_stats(self.rows(), {}, now=NOW)
        self.assertEqual(s["recent"][0]["id"], "a2")
        self.assertEqual(len(s["recent"]), 4)
        self.assertEqual(s["recent"][0]["agent"], "opencode")

    def test_empty_input(self):
        s = stats.build_stats([], {}, now=NOW)
        self.assertEqual(s["totals"]["memories"], 0)
        self.assertEqual(s["totals"]["chains"], 0)
        self.assertFalse(s["truncated"])
        self.assertEqual(len(s["activity"]), 14)
        self.assertIsNone(s["tasks"]["p50_ms"])


if __name__ == "__main__":
    unittest.main()
