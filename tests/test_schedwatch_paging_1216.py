"""예약 감시 커밋 쪽 넘김 시험 (12-16): 보관함 커밋이 하루 100개를 넘어 첫 쪽만 읽으면
본사 회차(그림자 회차 커밋)가 '미실행'으로 오탐됐다 (12-15 09:13·15:13 KST 실제 기록 있음).
python -m unittest tests.test_schedwatch_paging_1216"""
import re
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import schedwatch as sw  # noqa: E402

UTC = timezone.utc
ROUTINE = {"id": "hq-routine", "name": "예약 작업", "kind": "commits", "repo": "ai-hq-inbox", "commit_prefix": "agenda: 그림자 회차",
           "cron": "13 0,6,12 * * *", "on_time_min": 30, "deadline_min": 120, "stale_h": 14, "role": "watcher"}


def T(s):
    return datetime.strptime(s, "%Y-%m-%dT%H:%M").replace(tzinfo=UTC)


def commit(t, msg="bridge claim X"):
    return {"commit": {"message": msg, "committer": {"date": t.strftime("%Y-%m-%dT%H:%M:%SZ")}}}


def paged(all_commits):
    """GitHub 처럼 최신순 100개씩. 호출 경로 기록."""
    calls = []
    newest = sorted(all_commits, key=lambda c: c["commit"]["committer"]["date"], reverse=True)

    def gh(path):
        calls.append(path)
        if "ai-hq-inbox/commits" not in path:
            return None
        m = re.search(r"[?&]page=(\d+)", path)
        p = int(m.group(1)) if m else 1
        return newest[(p - 1) * 100:p * 100]
    return gh, calls


def day_1215():
    """12-14 17:00Z~12-16 00:20Z: 회차 커밋 3개 + 잡음 커밋 155개 (실측 158개와 같은 모양)."""
    rounds = [T("2026-12-15T00:17"), T("2026-12-15T06:15"), T("2026-12-15T12:16")]
    cs = [commit(t, "agenda: 그림자 회차 s") for t in rounds]
    t = T("2026-12-15T09:14")
    for i in range(155):
        cs.append(commit(t + timedelta(minutes=5 * i)))
    return cs


class Paging1216(unittest.TestCase):
    now = T("2026-12-16T00:10")

    def test_reproduce_false_missed_on_first_page_only(self):
        """옛 동작(첫 쪽만) 재현: 첫 쪽엔 09:14Z 뒤 잡음만 → 00:13·06:13 회차 미실행 오탐."""
        newest = sorted(day_1215(), key=lambda c: c["commit"]["committer"]["date"], reverse=True)[:100]
        f = sw.evaluate(ROUTINE, self.now, commits=newest)
        missed = sorted(x["slot"].strftime("%H:%M") for x in f if x["slot"] and "MISSED" in x["states"])
        self.assertIn("00:13", missed)
        self.assertIn("06:13", missed)

    def test_paging_reads_all_and_no_false_missed(self):
        gh, calls = paged(day_1215())
        kw, lost = sw.fetch(ROUTINE, self.now, gh)
        self.assertEqual(lost, [])
        self.assertEqual(len(kw["commits"]), 158)
        self.assertTrue(any("page=2" in c for c in calls))
        f = sw.evaluate(ROUTINE, self.now, **kw)
        bad = [x for x in f if x["slot"] and x["slot"].date() == T("2026-12-15T00:00").date() and "MISSED" in x["states"]]
        self.assertEqual(bad, [])

    def test_watcher_check_not_tripped_by_volume(self):
        gh, _ = paged(day_1215())
        orig = sw.load
        sw.load = lambda path=None: [ROUTINE]
        try:
            self.assertFalse(sw.watcher_check(T("2026-12-15T18:00"), gh=gh))
        finally:
            sw.load = orig

    def test_cap_full_is_unreadable_not_missed(self):
        """상한(10쪽)까지 꽉 차면 일부만 본 것 → 판정하지 않고 못 읽음 (fail closed)."""
        t = T("2026-12-15T00:00")
        many = [commit(t + timedelta(seconds=30 * i)) for i in range(sw.COMMIT_PAGES * 100 + 5)]
        gh, calls = paged(many)
        kw, lost = sw.fetch(ROUTINE, self.now, gh)
        self.assertIsNone(kw)
        self.assertEqual(lost, ["ai-hq-inbox"])
        self.assertEqual(len(calls), sw.COMMIT_PAGES)

    def test_page_error_is_unreadable(self):
        n = [0]

        def gh(path):
            n[0] += 1
            return [commit(T("2026-12-15T00:00"))] * 100 if n[0] == 1 else None
        kw, lost = sw.fetch(ROUTINE, self.now, gh)
        self.assertIsNone(kw)
        self.assertEqual(lost, ["ai-hq-inbox"])

    def test_output_commits_paged_too(self):
        task = {"id": "e", "name": "엔진", "kind": "runs", "repo": "x-engine", "workflow": "d.yml", "cron": "7 22 * * 1-5",
                "on_time_min": 30, "deadline_min": 120, "output": {"repo": "x", "within_min": 15}}
        seen = []

        def gh(path):
            seen.append(path)
            if "/runs?" in path:
                return {"workflow_runs": []}
            if "repos/lsyzxc123-tech/x/commits" in path:
                return [commit(T("2026-12-15T00:00"))] * (100 if "page=1&" in path else 3)
            return None
        kw, lost = sw.fetch(task, self.now, gh)
        self.assertEqual(lost, [])
        self.assertEqual(len(kw["out_commits"]), 103)


if __name__ == "__main__":
    unittest.main()
