"""예약 작업 사전 점검 시험 (네트워크 없음)."""
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import precheck  # noqa: E402

HEAD = "at,repo,number,decision,status,note,source\n"
NOW = datetime(2026, 12, 3, 3, 13, tzinfo=timezone.utc)
ZERO = {"orders": 0, "reports": 0, "decisions": 0, "unreadable": [], "ledger": "OK"}


def run(minutes_ago):
    t = NOW.timestamp() - minutes_ago * 60
    return {"status": "completed", "conclusion": "success",
            "updated_at": datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}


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
            class FixtureClock(datetime):
                @classmethod
                def now(cls, tz=None):
                    return NOW.astimezone(tz)

            with patch.object(precheck.expiry, "datetime", FixtureClock):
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
        # 12-09 사고: _gh 만 가짜로 두면 kick() 이 "실행 0건"으로 보고 진짜 dispatch 를 쏜다(토큰 있는 세션에서).
        # 쓰기 경로(_dispatch·_post)와 subprocess 를 모두 막고, 쓰기 시도는 기록만 한다.
        sent = []
        fake_gh = lambda path, raw=False: None if raw else {"total_count": 0, "workflow_runs": []}  # noqa: E731

        def no_subprocess(cmd, *a, **k):
            raise AssertionError(f"시험이 실제 외부 호출을 시도함: {cmd[:4]}")
        with patch.object(precheck, "_gh", fake_gh), \
                patch.object(precheck, "_dispatch", lambda repo, wf, via=True: sent.append((repo, wf)) or True), \
                patch.object(precheck, "_post", lambda path: sent.append(path) or True), \
                patch.object(precheck.subprocess, "run", no_subprocess):
            self.assertEqual(precheck.gate(), 10)
        self.assertIsInstance(sent, list)  # 보낸 것은 전부 가짜 기록(실제 발송 0)

    def test_kick_skips_when_zero_runs(self):
        """읽기 성공 + 실행 0건이면 dispatch 안 함. 실행이 정말 늦었을 때는 여전히 깨움."""
        sent = []
        now = datetime(2026, 12, 9, 14, 0, tzinfo=timezone.utc)  # 수요일
        with patch.object(precheck, "_dispatch", lambda repo, wf, via=True: sent.append((repo, wf)) or True), \
                patch.object(precheck, "_gh", lambda path, raw=False: {"workflow_runs": []}):
            precheck.kick(now)
        self.assertEqual(sent, [])
        old = {"workflow_runs": [{"created_at": "2026-12-08T12:37:14Z"}]}  # 어제 실행만 있음 → 오늘 몫 없음
        with patch.object(precheck, "_dispatch", lambda repo, wf, via=True: sent.append((repo, wf)) or True), \
                patch.object(precheck, "_gh", lambda path, raw=False: old):
            precheck.kick(now)
        self.assertIn(("earnings-ai-engine", "daily.yml"), sent)

    def test_kick_dashboard_missed_slot(self):
        """12-13: 대시보드 예약 두 칸 연속 누락 → 지난 칸 이후 실행이 없으면 깨우고(via 없이), 있으면 안 깨운다."""
        sent = []
        now = datetime(2026, 12, 13, 12, 13, tzinfo=timezone.utc)
        disp = lambda repo, wf, via=True: sent.append((repo, wf, via)) or True  # noqa: E731
        stale = {"workflow_runs": [{"created_at": "2026-12-12T14:35:14Z"}]}
        with patch.object(precheck, "_dispatch", disp), patch.object(precheck, "_gh", lambda path, raw=False: stale):
            line = precheck._kick_dashboard(now)
        self.assertIn(("ai-hq", "hq-dashboard.yml", False), sent)
        self.assertIn("호출함", line)
        sent.clear()
        fresh = {"workflow_runs": [{"created_at": "2026-12-13T09:30:00Z"}]}
        with patch.object(precheck, "_dispatch", disp), patch.object(precheck, "_gh", lambda path, raw=False: fresh):
            self.assertIsNone(precheck._kick_dashboard(now))
        self.assertEqual(sent, [])
        early = datetime(2026, 12, 13, 3, 0, tzinfo=timezone.utc)  # 오늘 00:07 칸 이후 실행 있음
        with patch.object(precheck, "_dispatch", disp), \
                patch.object(precheck, "_gh", lambda path, raw=False: {"workflow_runs": [{"created_at": "2026-12-13T00:20:00Z"}]}):
            self.assertIsNone(precheck._kick_dashboard(early))
        self.assertEqual(sent, [])

    def test_real_write_paths_are_only_in_precheck(self):
        """진짜 쓰기(POST·dispatch)는 precheck.py 두 함수에만 있다. 새 곳이 생기면 이 시험이 깨져 시험 격리를 다시 확인하게 한다."""
        import re
        hits = set()
        for f in (Path(__file__).resolve().parent.parent / "dashboard").glob("*.py"):
            src = f.read_text(encoding="utf-8")
            if re.search(r'"-X",\s*"(POST|PUT|PATCH|DELETE)"|/dispatches', src):
                hits.add(f.name)
        # heal.py 는 경로 문자열만, 전송은 주입된 precheck._post. issue_reply.py(12-13) 는 이슈 댓글·닫기만, 시험은 call 주입(test_domain_orders.ReplyStep)
        self.assertEqual(hits, {"precheck.py", "heal.py", "issue_reply.py"})
        ir = (Path(__file__).resolve().parent.parent / "dashboard" / "issue_reply.py").read_text(encoding="utf-8")
        self.assertEqual(ir.count('"-X", "POST"') + ir.count('"-X", "PATCH"'), 2)  # 댓글 1 · 닫기 1 만
        self.assertNotIn("/dispatches", ir)
        src = (Path(__file__).resolve().parent.parent / "dashboard" / "precheck.py").read_text(encoding="utf-8")
        self.assertEqual(src.count('"-X", "POST"'), 2)  # _dispatch · _post 만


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


class NumleakBlind(unittest.TestCase):
    def test_blind_alert_once_a_day_at_morning_round(self):
        from datetime import timedelta
        kst = timezone(timedelta(hours=9))
        morning = datetime(2026, 12, 3, 9, 13, tzinfo=kst)
        noon = datetime(2026, 12, 3, 12, 13, tzinfo=kst)
        self.assertEqual(len(precheck.numleak_blind_lines(None, morning)), 1)   # 못 읽음 → 경보
        self.assertEqual(precheck.numleak_blind_lines(None, noon), [])          # 같은 날 다른 회차는 조용
        self.assertEqual(precheck.numleak_blind_lines([], morning), [])         # 읽었고 새 곳 없음
        self.assertEqual(precheck.numleak_blind_lines(["- x"], morning), [])    # 새 곳은 다른 경보로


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

class IntendedFailure(unittest.TestCase):
    RUN = {"id": 7, "event": "pull_request", "head_branch": "b", "head_repository": {"full_name": "lsyzxc123-tech/r"},
           "status": "completed", "conclusion": "failure", "workflow_id": 1, "name": "PR 시험", "created_at": "2026-12-03T14:00:00Z"}

    def _api(self, pr_state="closed", failed=("auto-merge-ok",)):
        def api(path):
            if "/pulls?" in path:
                return [{"state": pr_state}]
            return {"jobs": [{"name": n, "conclusion": "failure"} for n in failed] + [{"name": "smoke", "conclusion": "success"}]}
        return api

    def test_closed_pr_gate_failure_is_intended(self):
        import runs
        self.assertTrue(runs.intended_failure("r", self.RUN, self._api()))

    def test_open_pr_main_other_job_or_unreadable_stay_yellow(self):
        import runs
        self.assertFalse(runs.intended_failure("r", self.RUN, self._api(pr_state="open")))
        self.assertFalse(runs.intended_failure("r", self.RUN, self._api(failed=("auto-merge-ok", "smoke"))))
        self.assertFalse(runs.intended_failure("r", self.RUN, self._api(failed=("smoke",))))
        self.assertFalse(runs.intended_failure("r", dict(self.RUN, event="push"), self._api()))
        self.assertFalse(runs.intended_failure("r", dict(self.RUN, head_repository={"full_name": "x/y"}), self._api()))
        self.assertFalse(runs.intended_failure("r", self.RUN, lambda p: None))

    def test_judge_green_only_when_intended(self):
        import runs
        from datetime import datetime, timezone
        now = datetime(2026, 12, 4, tzinfo=timezone.utc)
        self.assertEqual(runs.judge([self.RUN], now, False, lambda r: True)[0], "초록")
        self.assertEqual(runs.judge([self.RUN], now, False, lambda r: False)[0], "노랑")


class Heal(unittest.TestCase):
    NOW = datetime(2026, 12, 3, 14, 13, tzinfo=timezone.utc)

    def r(self, wf, path, concl, mins_ago, event="schedule", attempt=1, branch="main", rid=1):
        t = self.NOW.timestamp() - mins_ago * 60
        iso = datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {"id": rid, "workflow_id": wf, "name": path, "path": f".github/workflows/{path}", "event": event,
                "status": "completed", "conclusion": concl, "run_attempt": attempt, "head_branch": branch,
                "created_at": iso, "updated_at": iso, "run_started_at": iso}

    def round(self, runs, repo="swing-lab-engine", private=(), now_shift=0):
        from datetime import timedelta
        calls = []
        log, alerts = __import__("heal").run_round([repo], set(private), lambda p: {"workflow_runs": runs},
                                                   lambda p: calls.append(p) or True, self.NOW - timedelta(minutes=now_shift))
        return log, alerts, calls

    def test_engine_failure_is_alert_only_never_rerun(self):
        """12-10: rerun-failed-jobs 는 성공한 gate 판정을 재사용해 run 만 다시 돎 → 같은 회차 중복·비용 위험. 알림만."""
        for repo, wf in (("swing-lab-engine", "screener.yml"), ("chart-ai-engine", "chart-ai.yml"),
                         ("earnings-ai-engine", "daily.yml")):
            log, alerts, calls = self.round([self.r(1, wf, "failure", 20, rid=77)], repo=repo)
            self.assertEqual(calls, [], repo)
            self.assertEqual(log, [])
            self.assertEqual(len(alerts), 1)
            self.assertIn("자동 재실행 안 함", alerts[0])

    def test_no_rerun_path_left_in_heal(self):
        import heal
        src = Path(heal.__file__).read_text(encoding="utf-8")
        self.assertNotIn("/rerun", src)  # rerun-failed-jobs·rerun 어느 쪽 주소도 만들지 않음
        for kind in ("failed",):
            for attempt in (1, 2):
                for event in ("schedule", "workflow_dispatch"):
                    p = {"kind": kind, "private": False, "repo": "chart-ai-engine", "file": "chart-ai.yml",
                         "attempt": attempt, "event": event, "age_min": 5, "new": True}
                    self.assertEqual(heal.decide(p), "alert")

    def test_failure_streak_alerts_once(self):
        """연속 실패는 첫 번째만 알림 (매시 실패해도 폭주 안 함 — 계속되는 건 아침 요약)."""
        runs = [self.r(1, "hq-precheck.yml", "failure", 10, rid=3), self.r(1, "hq-precheck.yml", "failure", 70, rid=2),
                self.r(1, "hq-precheck.yml", "success", 130, rid=1)]
        self.assertEqual(self.round(runs, repo="ai-hq")[1:], ([], []))
        log, alerts, calls = self.round(runs[1:], repo="ai-hq", now_shift=60)
        self.assertEqual((len(alerts), calls), (1, []))

    def test_rerun_failed_again_alerts_without_third_try(self):
        log, alerts, calls = self.round([self.r(1, "screener.yml", "failure", 10, attempt=2)])
        self.assertEqual(calls, [])
        self.assertEqual(len(alerts), 1)
        self.assertIn("재실행도 실패", alerts[0])  # 사람이 돌린 재실행(attempt 2)도 알림만

    def test_old_alert_is_quiet_dedup(self):  # 창(65분) 밖의 오래된 실패는 아침 요약이 맡음
        _, alerts, calls = self.round([self.r(1, "screener.yml", "failure", 300, attempt=2)])
        self.assertEqual((alerts, calls), ([], []))

    def test_not_allowed_or_private_never_acted(self):
        _, alerts, calls = self.round([self.r(1, "score.yml", "failure", 20)], repo="ai-securities-engine")
        self.assertEqual(calls, [])
        self.assertEqual(len(alerts), 1)  # 기본 거부 = 알림만
        slow = self.r(1, "screener.yml", "failure", 20)
        slow["run_started_at"] = "2026-12-03T13:00:00Z"  # 몇 분 돈 실패 = 코드 오류 (한도 막힘 아님)
        _, alerts, calls = self.round([slow], private=["swing-lab-engine"])
        self.assertEqual(calls, [])  # 비공개는 Actions 안 돌림
        self.assertEqual(len(alerts), 1)

    def test_other_branch_pr_and_blocked_ignored(self):
        runs = [self.r(1, "a.yml", "failure", 20, branch="claude/x", event="push"),
                self.r(2, "b.yml", "failure", 20, event="pull_request")]
        self.assertEqual(self.round(runs)[1:], ([], []))
        blocked = self.r(3, "c.yml", "failure", 20)
        blocked["run_started_at"] = blocked["updated_at"]  # 0초 = 한도 막힘
        self.assertEqual(self.round([blocked], repo="ai-securities", private=["ai-securities"])[1:], ([], []))

    def test_late_schedule_dispatch_or_alert(self):
        def sched(wf, p, start_h_ago):
            return [self.r(wf, p, "success", (start_h_ago + 24 * i) * 60, rid=10 + i) for i in range(4)]
        # hq-dashboard: DISPATCH_OK(엔진 아님·비용 0) → 처음 늦어진 회차에 깨움
        log, alerts, calls = self.round(sched(5, "hq-dashboard.yml", 61), repo="ai-hq")
        self.assertEqual(calls, ["repos/lsyzxc123-tech/ai-hq/actions/workflows/hq-dashboard.yml/dispatches?ref=main"])
        self.assertEqual(alerts, [])
        # 허용 밖은 알림만, 이미 오래 늦은 건 조용
        self.assertEqual(len(self.round(sched(6, "other.yml", 61), repo="ai-hq")[1]), 1)
        self.assertEqual(self.round(sched(6, "other.yml", 200), repo="ai-hq")[1:], ([], []))

    def test_private_repo_late_schedule_is_not_alert(self):  # 비공개 Actions 는 일부러 끔 → 예약 없음은 경보 아님
        runs = [self.r(7, "screener.yml", "success", (61 + 24 * i) * 60, rid=20 + i) for i in range(4)]
        self.assertEqual(self.round(runs, repo="swing-lab", private=["swing-lab"])[1:], ([], []))

    def test_allow_list_has_no_trading_or_publish(self):
        import heal
        repos = {r for r, _ in heal.ALLOW}
        self.assertTrue(repos <= {"swing-lab-engine", "chart-ai-engine", "earnings-ai-engine", "ai-hq"})
        self.assertNotIn("ai-securities-engine", repos)
        self.assertNotIn("price-tag-atlas-pipeline", repos)
        self.assertEqual(heal.DISPATCH_OK, {("ai-hq", "hq-dashboard.yml")})  # 엔진은 heal 이 깨우지 않음 (kick 담당)
        self.assertFalse({r for r, _ in heal.DISPATCH_OK} & {r for r, _ in heal.ENGINES})


class KickUnknown(unittest.TestCase):
    def test_timeout_is_unknown_no_retry_and_others_continue(self):
        import subprocess
        sent = []

        def slow(repo, wf, via=True):
            sent.append(repo)
            if repo == "swing-lab-engine":
                raise subprocess.TimeoutExpired("gh", 60)
            return True
        now = datetime(2026, 12, 9, 23, 30, tzinfo=timezone.utc)  # 수요일, swing·chart 예약 + 유예 지남
        old = {"workflow_runs": [{"created_at": "2026-12-08T22:40:00Z"}]}
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with patch.object(precheck, "_dispatch", slow), patch.object(precheck, "_gh", lambda path, raw=False: old), \
                redirect_stdout(buf):
            precheck.kick(now)
        self.assertEqual(sent.count("swing-lab-engine"), 1)  # 결과 불명 → 같은 회차 재호출 없음
        self.assertIn("chart-ai-engine", sent)  # 나머지는 계속
        self.assertIn("결과 불명", buf.getvalue())
