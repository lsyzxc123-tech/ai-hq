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


def pr(repo, n, title, created, draft=False):
    return {"repository_url": "https://api.github.com/repos/o/" + repo, "number": n, "title": title,
            "created_at": created + "T01:00:00Z", "html_url": f"https://github.com/o/{repo}/pull/{n}", "draft": draft}


class Stale(unittest.TestCase):
    def test_only_old_waiting(self):
        items = [pr("a", 1, "승인 대기 A", "2026-11-28"), pr("a", 2, "승인 B", "2026-12-01"),
                 pr("b", 3, "그냥 PR", "2026-11-20"), pr("b", 4, "승인 초안", "2026-11-20", draft=True),
                 pr("c", 5, "승인 C", "2026-11-29")]
        rows = precheck.stale_waiting(items, "2026-12-03")
        self.assertEqual([(r[0], r[1], r[2]) for r in rows], [(5, "a", 1), (4, "c", 5)])  # 4일 이상, 오래된 순

    def test_due_column_optional(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "n.md"
            f.write_text("| 저장소 | PR | 승인하면 | 버튼 | 마감 |\n|---|---|---|---|---|\n"
                         "| a | 1 | x |  | 12/4 크레딧 뒤 |\n| a | 2 | y |  |  |\n| a | 3 | z | 숨김 |\n", encoding="utf-8")
            due = precheck.due_notes(f)
            self.assertEqual(due[("a", "1")], "12/4 크레딧 뒤")
            self.assertEqual(due[("a", "2")], "급하지 않음")
            self.assertEqual(due[("a", "3")], "급하지 않음")
            self.assertEqual(precheck.hidden_prs(f), {("a", "3")})

    def test_due_soon(self):
        items = [pr("a", 1, "x", "2026-11-20"), pr("a", 2, "y", "2026-11-20"), pr("a", 3, "z", "2026-11-20"), pr("a", 4, "w", "2026-11-20")]
        dues = {("a", "1"): "12/2 크레딧", ("a", "2"): "12/4 크레딧", ("a", "3"): "12/5 뒤", ("a", "4"): "급하지 않음"}
        rows = precheck.due_soon(items, "2026-12-03", dues)
        self.assertEqual([(r[0], r[2]) for r in rows], [(-1, 1), (1, 2)])  # 지남, 내일. 12/5·날짜 없음은 제외

    def test_due_year_rollover(self):
        from datetime import date
        self.assertEqual(precheck.due_date("1/3 무렵", "2026-12-30"), date(2027, 1, 3))

    def test_skip_decided(self):
        items = [pr("a", 1, "승인 A", "2026-11-20")]
        self.assertEqual(precheck.stale_waiting(items, "2026-12-03", {("a", "1")}), [])

    def test_once_a_day_by_hour(self):
        from datetime import timedelta
        kst = timezone(timedelta(hours=9))
        self.assertEqual(precheck.stale(now=datetime(2026, 12, 3, 12, 13, tzinfo=kst)), 0)  # 조용(호출 없이 끝)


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

    def test_expired_approval_not_due_and_asked_again(self):
        body = ("2026-11-28T00:00:00Z,ai-hq,6,승인,처리 대기,,사이트\n"   # 72시간 지남 → 만료
                "2026-12-02T23:00:00Z,ai-hq,7,승인,처리 대기,,사이트\n")  # 아직 유효
        self.assertEqual(self.due(body), 1)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "decisions.csv"
            p.write_text(HEAD + body, encoding="utf-8")
            self.assertEqual(precheck.decided_prs(p), {("ai-hq", "7")})  # 만료된 6번은 다시 알림에 잡힘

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
        self.assertIn('cron: "47 * * * *"', wf)  # 매시 47분 = 예약 작업(매시 13분) 26분 전
        self.assertIn("contents: read", wf)
        self.assertNotIn("pull_request_target", wf)
        self.assertNotIn("GITHUB_STEP_SUMMARY", wf)
        for f in ("hq-order.yml", "hq-decision.yml"):
            self.assertIn("gh workflow run hq-precheck.yml", (HQ / ".github/workflows" / f).read_text(encoding="utf-8"))


class KickDue(unittest.TestCase):
    def test_kick_due(self):
        from datetime import datetime, timezone
        D = lambda h, m, d=3: datetime(2026, 12, d, h, m, tzinfo=timezone.utc)  # 12-03 은 목요일
        self.assertTrue(precheck.kick_due(D(13, 0), None, "12:37", range(0, 5)))  # 지났고 실행 없음 → 깨움
        self.assertFalse(precheck.kick_due(D(13, 0), D(12, 40), "12:37", range(0, 5)))  # 이미 실행됨
        self.assertFalse(precheck.kick_due(D(13, 0), None, "12:37", range(0, 3)))  # 요일 아님
        self.assertFalse(precheck.kick_due(D(12, 45), None, "12:37", range(0, 5)))  # 유예 안
        self.assertTrue(precheck.kick_due(D(13, 0), D(3, 0), "12:37", range(0, 5)))  # 어제·새벽 실행은 오늘 몫 아님


if __name__ == "__main__":
    unittest.main()


class Lamps(unittest.TestCase):
    def test_lamp_lines_only_red_yellow_and_unknown_apart(self):
        import precheck
        rows = [{"state": "빨강", "repo": "a", "note": "예약 안 돔"}, {"state": "노랑", "repo": "b", "note": "실패"},
                {"state": "초록", "repo": "c", "note": ""}, {"state": "모름", "repo": "d", "note": ""}]
        out, unk = precheck.lamp_lines(rows)
        self.assertEqual(len(out), 2)
        self.assertEqual(unk, ["d"])
        self.assertNotIn("c", " ".join(out))


class Blocked(unittest.TestCase):
    def _run(self, secs, wf=1, name="PR 시험"):
        return {"status": "completed", "conclusion": "failure", "workflow_id": wf, "name": name, "event": "pull_request",
                "created_at": "2026-12-02T11:30:21Z", "run_started_at": "2026-12-02T11:30:21Z",
                "updated_at": f"2026-12-02T11:30:{21 + secs:02d}Z"}

    def test_fast_fail_in_private_repo_is_blocked_not_yellow(self):
        import runs
        from datetime import datetime, timezone
        now = datetime(2026, 12, 3, tzinfo=timezone.utc)
        self.assertEqual(runs.judge([self._run(3)], now, private=True)[0], "막힘")
        self.assertEqual(runs.judge([self._run(3)], now, private=False)[0], "노랑")
        self.assertEqual(runs.judge([self._run(12)], now, private=True)[0], "노랑")

    def test_real_failure_beats_blocked(self):
        import runs
        from datetime import datetime, timezone
        now = datetime(2026, 12, 3, tzinfo=timezone.utc)
        st, note, _ = runs.judge([self._run(3, 1), self._run(20, 2, "알림")], now, private=True)
        self.assertEqual(st, "노랑")
        self.assertIn("알림", note)