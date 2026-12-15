"""Scheduled-run watch (schedwatch.evaluate) against 30 simulated days of random run histories.

Ground truth comes from the generator, not from schedwatch: every slot is given one scenario
(on time, late, missed, failed, skipped, duplicated, rescued by a manual run) and the verdict is
checked at ~6000 different "now" instants. Synthetic data only; no network.
Run: python -m unittest tests.test_schedwatch_fuzz_1215
"""
import random
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import schedwatch as sw  # noqa: E402

UTC = timezone.utc
START = datetime(2026, 12, 10, tzinfo=UTC)
DAYS = 30
SCENARIOS = ("ok", "ok", "ok", "late", "missed", "failed", "skipped", "dup", "rescued")


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


class History:
    """All runs, jobs and output commits of one task over the simulated month, plus per-slot truth."""

    def __init__(self, task, rng):
        self.task, self.rng = task, rng
        self.runs, self.jobs, self.commits, self.truth = [], {}, [], {}
        self.n = 0
        self.late_at = {}
        slots = sw.slots(task["cron"], START, START + timedelta(days=DAYS))
        for s in slots:
            if task.get("active_from") and s < sw._t(task["active_from"]):
                continue
            scenario = rng.choice(SCENARIOS)
            self.truth[s] = scenario
            getattr(self, "make_" + scenario)(s)

    def run(self, created, conclusion="success", event="schedule", minutes=3):
        self.n += 1
        r = {"id": self.n, "event": event, "head_branch": "main", "conclusion": conclusion,
             "created": created, "updated": created + timedelta(minutes=minutes)}
        self.runs.append(r)
        return r

    def output(self, run):
        if self.task.get("output"):
            self.commits.append(run["updated"] + timedelta(minutes=2))

    def make_ok(self, s):
        self.output(self.run(s + timedelta(minutes=self.rng.randint(0, self.task["on_time_min"] - 1))))

    def make_dup(self, s):
        gap = max(1, self.task["on_time_min"] // 3)
        for i in range(2):
            self.output(self.run(s + timedelta(minutes=1 + i * gap)))

    def make_late(self, s):
        at = s + timedelta(minutes=self.task["on_time_min"] + self.rng.randint(5, 60))
        self.late_at[s] = at
        self.output(self.run(at))

    def make_missed(self, s):
        pass

    def make_failed(self, s):
        self.run(s + timedelta(minutes=1), conclusion="failure")

    def make_skipped(self, s):
        r = self.run(s + timedelta(minutes=1))
        self.jobs[r["id"]] = [{"conclusion": "skipped"}]

    def make_rescued(self, s):
        self.run(s + timedelta(minutes=1), conclusion="failure")
        self.output(self.run(s + timedelta(minutes=40), event="workflow_dispatch"))

    def view(self, now):
        """What the GitHub API would show at `now`: runs not yet created are absent, unfinished ones are running."""
        runs = []
        for r in self.runs:
            if r["created"] > now:
                continue
            done = r["updated"] <= now
            runs.append({"id": r["id"], "event": r["event"], "head_branch": "main",
                         "status": "completed" if done else "in_progress",
                         "conclusion": r["conclusion"] if done else None,
                         "created_at": iso(r["created"]), "updated_at": iso(r["updated"])})
        commits = [{"commit": {"message": "x", "committer": {"date": iso(c)}}} for c in self.commits if c <= now]
        return runs, commits


class ScheduleFuzz(unittest.TestCase):
    def check_task(self, task, seed):
        rng = random.Random(seed)
        h = History(task, rng)
        slot_findings = 0
        checked = 0
        for step in range(0, DAYS * 24 * 60, 7):
            now = START + timedelta(minutes=step) + timedelta(hours=6)
            if now > START + timedelta(days=DAYS):
                break
            runs, commits = h.view(now)
            found = sw.evaluate(task, now, runs=runs, jobs=h.jobs, out_commits=commits if task.get("output") else None)
            by_slot = {}
            for f in found:
                if f["slot"] is not None:
                    by_slot.setdefault(f["slot"], set()).update(f["states"])
            horizon = now - timedelta(hours=sw.HORIZON_H)
            for s, scenario in h.truth.items():
                if not horizon <= s <= now:
                    continue
                checked += 1
                got = by_slot.get(s, set()) - {"WATCHER_MISSING"}
                deadline = s + timedelta(minutes=task["deadline_min"])
                where = "%s %s now=%s scenario=%s got=%s" % (task["id"], s, now, scenario, sorted(got))
                if scenario in ("ok", "dup"):
                    self.assertEqual(got, set(), where)  # no false alarm, duplicates included
                elif scenario == "late":
                    # a run that starts after the deadline was legitimately MISSED until it appeared
                    self.assertLessEqual(got, {"LATE"} if now >= h.late_at[s] else {"MISSED"}, where)
                elif scenario == "missed":
                    self.assertEqual(got, {"MISSED"} if now >= deadline else set(), where)  # never silent, never early
                elif scenario in ("failed", "skipped"):
                    first = s + timedelta(minutes=4)
                    decided = min(deadline, first + timedelta(minutes=sw.RETRY_GRACE_MIN))
                    want = {"FAILED"} if scenario == "failed" else {"SKIPPED"}
                    self.assertEqual(got, want if now >= decided else set(), where)
                elif scenario == "rescued":
                    self.assertLessEqual(got, {"LATE", "FAILED"}, where)
                    if now >= s + timedelta(minutes=45):
                        self.assertLessEqual(got, {"LATE"}, where)  # once the manual run finished, no failure alarm
                slot_findings += bool(got)
        return checked, slot_findings

    def test_every_runs_task_in_the_table(self):
        total = 0
        for i, task in enumerate(t for t in sw.load() if t["kind"] == "runs"):
            with self.subTest(task=task["id"]):
                checked, flagged = self.check_task(task, 1215 + i)
                self.assertGreater(checked, 100)
                self.assertGreater(flagged, 0, "the generator must really produce problems")
                total += checked
        self.assertGreater(total, 1000)

    def test_a_silent_month_is_flagged_for_every_task(self):
        """No runs at all: every slot past its deadline is MISSED, and the freshness check fires too."""
        now = START + timedelta(days=DAYS)
        for task in (t for t in sw.load() if t["kind"] == "runs"):
            with self.subTest(task=task["id"]):
                found = sw.evaluate(task, now, runs=[], jobs={}, out_commits=[] if task.get("output") else None)
                missed = [f for f in found if "MISSED" in f["states"]]
                due = [s for s in sw.slots(task["cron"], now - timedelta(hours=sw.HORIZON_H), now)
                       if now >= s + timedelta(minutes=task["deadline_min"])
                       and not (task.get("active_from") and s < sw._t(task["active_from"]))]
                self.assertEqual(len(missed), len(due))
                if task.get("stale_h"):
                    self.assertTrue(any("STALE" in f["states"] for f in found))


if __name__ == "__main__":
    unittest.main()
