#!/usr/bin/env python3
"""Unit tests for bench/reconcile.py build_plan (pure, no API)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from reconcile import build_plan  # noqa: E402


def row(rid, memory="m", created="2026-12-09T06:56:29+00:00", **meta):
    return {"id": rid, "memory": memory, "created_at": created, "metadata": meta}


class TestBuildPlan(unittest.TestCase):
    def test_legacy_supersedes_active_target(self):
        rows = [
            row("old", "ctx 12288"),
            row("new", "ctx 4096", supersedes="old"),
        ]
        plan = build_plan(rows)
        self.assertEqual(plan["issues"], [])
        self.assertEqual(len(plan["actions"]), 1)
        a = plan["actions"][0]
        self.assertEqual(a["type"], "mark_superseded")
        self.assertEqual(a["target"], "old")
        self.assertEqual(a["superseded_by"], "new")
        self.assertEqual(a["valid_until"], "2026-12-09T06:56:29+00:00")

    def test_fork_reported_not_repaired(self):
        rows = [
            row("old"),
            row("a", supersedes="old"),
            row("b", supersedes="old"),
        ]
        plan = build_plan(rows)
        self.assertEqual(plan["actions"], [])
        self.assertEqual([i["type"] for i in plan["issues"]], ["fork"])

    def test_superseded_missing_valid_until_filled_from_successor(self):
        rows = [
            row("old", status="superseded", superseded_by="new"),
            row("new", valid_from="2026-12-09T12:00:00+00:00"),
        ]
        plan = build_plan(rows)
        self.assertEqual(plan["issues"], [])
        self.assertEqual(plan["actions"], [
            {"type": "set_valid_until", "target": "old",
             "valid_until": "2026-12-09T12:00:00+00:00"}])

    def test_dangling_supersedes_reported(self):
        rows = [row("new", supersedes="missing")]
        plan = build_plan(rows)
        self.assertEqual(plan["actions"], [])
        self.assertEqual([i["type"] for i in plan["issues"]], ["dangling_supersedes"])

    def test_clean_chain_no_actions(self):
        rows = [
            row("old", status="superseded", superseded_by="new",
                valid_until="2026-12-09T12:00:00+00:00"),
            row("new", supersedes="old", valid_from="2026-12-09T12:00:00+00:00"),
        ]
        plan = build_plan(rows)
        self.assertEqual(plan, {"actions": [], "issues": []})


class TestDanglingLinks(unittest.TestCase):
    def test_dangling_superseded_by_reported_even_with_valid_until(self):
        rows = [row("old", status="superseded", superseded_by="ghost",
                    valid_until="2026-12-09T12:00:00+00:00")]
        plan = build_plan(rows)
        self.assertEqual([i["type"] for i in plan["issues"]],
                         ["dangling_superseded_by"])

    def test_active_with_unreciprocated_superseded_by_reported(self):
        rows = [row("old", superseded_by="new"), row("new")]
        plan = build_plan(rows)
        self.assertEqual([i["type"] for i in plan["issues"]],
                         ["active_with_superseded_by"])

    def test_reciprocal_link_not_flagged(self):
        rows = [row("old", superseded_by="new"), row("new", supersedes="old")]
        plan = build_plan(rows)
        self.assertEqual(plan["issues"], [])
        self.assertEqual(plan["actions"][0]["type"], "mark_superseded")


if __name__ == "__main__":
    unittest.main()
