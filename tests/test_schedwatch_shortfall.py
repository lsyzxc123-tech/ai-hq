"""schedwatch.shortfall: a declared schedule that really runs far less often than written (synthetic + a recorded real pattern).
Run: python -m unittest tests.test_schedwatch_shortfall"""
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import schedwatch as sw  # noqa: E402

UTC = timezone.utc
NOW = datetime(2026, 12, 15, 8, 0, tzinfo=UTC)
CRON = "7,27,47 * * * *"  # every 20 minutes, the declared schedule of the securities PR test workflow
# created_at of the real scheduled runs of that workflow, 12-04 .. 12-15 (24 in 11 days; read-only API, recorded)
REAL = ["2026-12-04T08:23:36", "2026-12-04T17:00:00", "2026-12-04T23:00:00", "2026-12-05T07:00:00", "2026-12-05T16:00:00",
        "2026-12-05T22:00:00", "2026-12-06T03:00:00", "2026-12-06T13:00:00", "2026-12-06T21:00:00", "2026-12-07T02:00:00",
        "2026-12-07T12:00:00", "2026-12-08T02:00:00", "2026-12-08T13:00:00", "2026-12-09T00:00:00", "2026-12-09T11:00:00",
        "2026-12-10T01:00:00", "2026-12-10T15:00:00", "2026-12-11T07:00:00", "2026-12-12T01:00:00", "2026-12-12T15:42:04",
        "2026-12-13T06:05:03", "2026-12-13T21:20:10", "2026-12-14T09:34:03", "2026-12-15T07:04:17"]


def run(at, event="schedule"):
    return {"id": hash(at) & 0xFFFFFF, "event": event, "head_branch": "main", "status": "completed",
            "conclusion": "success", "created_at": at.strftime("%Y-%m-%dT%H:%M:%SZ") if hasattr(at, "strftime") else at + "Z",
            "updated_at": "2026-12-15T07:05:00Z"}


class Shortfall(unittest.TestCase):
    def test_recorded_real_pattern_is_flagged(self):
        r = sw.shortfall(CRON, [run(t) for t in REAL], NOW, days=7)
        self.assertEqual(r["expected"], 7 * 72)
        self.assertLess(r["ratio"], 0.05)  # about 2 of every 72 daily slots are covered
        self.assertTrue(r["flagged"])

    def test_full_coverage_is_not_flagged_and_duplicates_count_once(self):
        times = sw.slots(CRON, NOW - timedelta(days=7), NOW)
        runs = [run(t + timedelta(minutes=2)) for t in times] + [run(times[5] + timedelta(minutes=4))]
        r = sw.shortfall(CRON, runs, NOW)
        self.assertEqual(r["covered"], r["expected"])
        self.assertEqual(r["ratio"], 1.0)
        self.assertEqual(r["dup_slots"], [times[5]])
        self.assertFalse(r["flagged"])

    def test_manual_runs_cover_their_slot_but_other_branches_and_events_do_not(self):
        times = sw.slots(CRON, NOW - timedelta(days=1), NOW)
        runs = [run(t + timedelta(minutes=1), event="workflow_dispatch") for t in times]
        self.assertEqual(sw.shortfall(CRON, runs, NOW, days=1)["ratio"], 1.0)  # external wake-ups count (cron-job.org)
        other = [dict(run(t + timedelta(minutes=1)), head_branch="feature") for t in times]
        self.assertEqual(sw.shortfall(CRON, other, NOW, days=1)["covered"], 0)
        push = [run(t + timedelta(minutes=1), event="push") for t in times]
        self.assertEqual(sw.shortfall(CRON, push, NOW, days=1)["covered"], 0)

    def test_too_few_slots_never_flag(self):
        r = sw.shortfall("0 12 * * 1", [], NOW, days=7)  # weekly: 1 slot
        self.assertEqual(r["expected"], 1)
        self.assertFalse(r["flagged"])

    def test_late_but_present_runs_still_cover_their_own_slot(self):
        times = sw.slots("7 0,9 * * *", NOW - timedelta(days=7), NOW)
        runs = [run(t + timedelta(minutes=95)) for t in times]  # the usual GitHub delay
        self.assertEqual(sw.shortfall("7 0,9 * * *", runs, NOW)["ratio"], 1.0)


if __name__ == "__main__":
    unittest.main()
