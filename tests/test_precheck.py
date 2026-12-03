"""예약 작업 사전 점검 시험 (네트워크 없음)."""
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import precheck  # noqa: E402

HEAD = "at,repo,number,decision,status,note,source\n"
NOW = datetime(2026, 12, 3, 3, 13, tzinfo=timezone.utc)
ZERO = {"orders": 0, "reports": 0, "decisions": 0, "unreadable": []}


def run(minutes_ago):
    t = NOW.timestamp() - minutes_ago * 60
    return {"updated_at": datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}


class Decisions(unittest.TestCase):
    def due(self, body, today="2026-12-03"):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "decisions.csv"
            p.write_text(HEAD + body, encoding="utf-8")
            return precheck.decisions_due(p, today)

    def test_last_row_wins(self):
        body = ("t,ai-securities,1,승인,처리 대기,,사이트\n"
                "t,ai-securities,1,승인,처리됨,머지,Claude\n"
                "t,chart-ai,2,보류,처리 대기,,사이트\n")
        self.assertEqual(self.due(body), 1)

    def test_reservation_by_date(self):
        body = ("t,ai-securities,3,승인,예약,처리일 2026-12-03 · head abc,사용자\n"
                "t,ai-securities,4,승인,예약,처리일 2026-12-05 · head abc,사용자\n"
                "t,ai-securities,5,승인,예약,날짜 없음,사용자\n")
        self.assertEqual(self.due(body), 2)  # 오늘 처리일 + 날짜를 못 읽은 것

    def test_real_file_reads(self):
        self.assertIsInstance(precheck.decisions_due(), int)


class Gate(unittest.TestCase):
    def test_zero_and_fresh_ends(self):
        self.assertEqual(precheck.decide(ZERO, run(30), NOW), (True, "처리할 것 없음"))

    def test_work_found(self):
        ok, line = precheck.decide({**ZERO, "reports": 2}, run(30), NOW)
        self.assertFalse(ok)
        self.assertIn("보고서 2", line)

    def test_stale_or_missing_run_checks_all(self):
        self.assertFalse(precheck.decide(ZERO, run(101), NOW)[0])
        self.assertFalse(precheck.decide(ZERO, None, NOW)[0])

    def test_bad_flag_or_unreadable_checks_all(self):
        self.assertFalse(precheck.decide(None, run(10), NOW)[0])
        self.assertFalse(precheck.decide({"orders": 0}, run(10), NOW)[0])
        self.assertFalse(precheck.decide({**ZERO, "unreadable": ["chart-ai"]}, run(10), NOW)[0])
        self.assertFalse(precheck.decide({k: v for k, v in ZERO.items() if k != "unreadable"}, run(10), NOW)[0])


class GateNoRuns(unittest.TestCase):
    def test_no_success_run_yet(self):
        orig = precheck._gh
        precheck._gh = lambda path, raw=False: None if raw else {"total_count": 0, "workflow_runs": []}
        try:
            self.assertEqual(precheck.gate(), 10)
        finally:
            precheck._gh = orig


class Workflow(unittest.TestCase):
    def test_runs_before_schedule_and_is_quiet(self):
        wf = (HQ / ".github/workflows/hq-precheck.yml").read_text(encoding="utf-8")
        self.assertIn('cron: "47 2-23/3 * * *"', wf)  # UTC 2·5…23시 47분 = KST 예약 작업(3시간마다 13분) 26분 전
        self.assertIn("contents: read", wf)
        self.assertNotIn("pull_request_target", wf)
        self.assertNotIn("GITHUB_STEP_SUMMARY", wf)
        for f in ("hq-order.yml", "hq-decision.yml"):
            self.assertIn("gh workflow run hq-precheck.yml", (HQ / ".github/workflows" / f).read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
