"""예약 감시(P0-A) 시험: python -m unittest tests.test_schedwatch
12-09 실제 누락(대시보드 예약 2회 미시작) 재현, 정상 회차 오탐 0, 7개 상태와 겹침, 표 ↔ 워크플로 cron 대조."""
import json
import re
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import schedwatch as sw  # noqa: E402

UTC = timezone.utc


def T(s):
    return datetime.strptime(s, "%Y-%m-%dT%H:%M").replace(tzinfo=UTC)


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


_id = [0]


def run(created, conclusion="success", event="schedule", dur_min=3, status="completed", branch="main"):
    _id[0] += 1
    c = T(created) if isinstance(created, str) else created
    return {"id": _id[0], "event": event, "status": status, "conclusion": conclusion if status == "completed" else None,
            "created_at": iso(c), "updated_at": iso(c + timedelta(minutes=dur_min)), "head_branch": branch}


def commit(at, msg="갱신"):
    t = T(at) if isinstance(at, str) else at
    return {"commit": {"message": msg, "committer": {"date": iso(t)}}}


DASH = {"id": "hq-dashboard", "name": "본사 대시보드 게시", "kind": "runs", "repo": "ai-hq", "workflow": "hq-dashboard.yml",
        "cron": "7 0,9 * * *", "on_time_min": 60, "deadline_min": 180, "output": {"repo": "ai-hq-dashboard", "within_min": 15},
        "stale_h": 14}
ENGINE = {"id": "e", "name": "엔진", "kind": "runs", "repo": "x-engine", "workflow": "d.yml", "cron": "7 22 * * 1-5",
          "on_time_min": 30, "deadline_min": 120, "output": {"repo": "x", "within_min": 15}}
ROUTINE = {"id": "hq-routine", "name": "예약 작업", "kind": "commits", "repo": "ai-hq-inbox", "commit_prefix": "agenda: 그림자 회차",
           "cron": "13 0,6,12 * * *", "on_time_min": 30, "deadline_min": 120, "stale_h": 8, "role": "watcher"}
PRE = {"id": "hq-precheck", "name": "사전 점검", "kind": "fresh", "repo": "ai-hq", "workflow": "hq-precheck.yml", "stale_h": 8,
       "role": "watcher"}


def states(found):
    return {(f["slot"].strftime("%m-%d %H:%M") if f["slot"] else "-"): f["states"] for f in found}


class Cron(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(sw.parse_cron("7 0,9 * * *"), ({7}, {0, 9}, set(range(7))))
        self.assertEqual(sw.parse_cron("37 22 * * 1-5")[2], {1, 2, 3, 4, 5})
        self.assertEqual(sw.parse_cron("*/15 1 * * 0")[0], {0, 15, 30, 45})
        for bad in ("7 0 1 * *", "61 0 * * *", "7 0 * *"):
            with self.assertRaises(ValueError):
                sw.parse_cron(bad)

    def test_weekday_slots(self):
        # 2026-12-12 토, 12-13 일 → 평일 예약 없음
        s = sw.slots("7 22 * * 1-5", T("2026-12-11T00:00"), T("2026-12-15T00:00"))
        self.assertEqual([x.strftime("%m-%d") for x in s], ["12-11", "12-14"])

    def test_table_matches_workflow(self):
        """표의 ai-hq 워크플로 cron 이 실제 파일과 같아야 한다 (예약을 바꾸고 표를 안 고치면 오탐)."""
        for t in sw.load():
            if t["repo"] == "ai-hq" and t["kind"] == "runs":
                text = (HQ / ".github" / "workflows" / t["workflow"]).read_text(encoding="utf-8")
                crons = re.findall(r'cron:\s*"([^"]+)"', text)
                self.assertEqual(crons, [t["cron"]], t["id"])
            for k in ("cron",):
                if k in t:
                    sw.parse_cron(t[k])
            self.assertIn(t["kind"], ("runs", "commits", "fresh"))


class Reproduce1209(unittest.TestCase):
    """12-09 실측: hq-dashboard 마지막 예약 실행 12-08 10:43Z(09:07 회차 96분 지연), 12-09 00:07 회차 미시작, 게시 커밋 12-08 10:46Z."""
    NOW = T("2026-12-09T11:10")
    RUNS = [run("2026-12-08T10:43"), run("2026-12-08T01:55", event="workflow_dispatch"), run("2026-12-08T01:49", event="workflow_dispatch"),
            run("2026-12-07T22:43")]
    OUT = [commit("2026-12-08T10:46")]

    def test_detects_missed_and_stale(self):
        found = sw.evaluate(DASH, self.NOW, runs=self.RUNS, out_commits=self.OUT)
        st = states(found)
        self.assertEqual(st["12-09 00:07"], ["MISSED"])
        self.assertEqual(st["12-08 09:07"], ["LATE"])
        self.assertEqual(st["-"], ["STALE"])
        self.assertNotIn("12-09 09:07", st)  # 기한(12:07Z) 전 → 판정 안 함
        lines = sw.lines(sw.pick(found, self.NOW, all_=True))
        self.assertTrue(any("예약 미실행" in l and "12-09 09:07 회차" in l for l in lines))  # KST 표시

    def test_after_deadline_second_slot(self):
        found = sw.evaluate(DASH, T("2026-12-09T12:30"), runs=self.RUNS, out_commits=self.OUT)
        self.assertEqual(states(found)["12-09 09:07"], ["MISSED"])

    def test_heal_would_not_alert(self):
        """기존 heal 판정으로는 같은 자료에서 '새 문제' 가 안 됨을 같이 기록 (원인 재현)."""
        import heal
        runs = [{**r, "workflow_id": 1, "name": "대시보드", "path": ".github/workflows/hq-dashboard.yml"} for r in self.RUNS]
        p = heal.problems("ai-hq", runs, self.NOW)
        self.assertEqual([x for x in p if x["kind"] == "late"], [])


class NoFalseAlarm(unittest.TestCase):
    def test_normal_week(self):
        """정시 실행 + 결과 커밋 + 평일만 + 같은 창 중복(건너뜀) → 판정 0건."""
        now = T("2026-12-16T05:00")  # 수
        runs, out = [], []
        for s in sw.slots(ENGINE["cron"], now - timedelta(hours=30 + 72), now):
            runs.append(run(s + timedelta(minutes=1), event="workflow_dispatch"))
            out.append(commit(s + timedelta(minutes=5)))
            dup = run(s + timedelta(hours=5))
            runs.append(dup)
        jobs = {r["id"]: [{"conclusion": "success"}, {"conclusion": "skipped"}] for r in runs if r["event"] == "schedule"}
        self.assertEqual(sw.evaluate(ENGINE, now, runs=runs, jobs=jobs, out_commits=out), [])

    def test_normal_dashboard_and_routine(self):
        now = T("2026-12-09T13:00")
        runs, out, cm = [], [], []
        for s in sw.slots(DASH["cron"], now - timedelta(hours=31), now):
            runs.append(run(s + timedelta(minutes=40)))
            out.append(commit(s + timedelta(minutes=44)))
        for s in sw.slots(ROUTINE["cron"], now - timedelta(hours=31), now):
            cm.append(commit(s + timedelta(minutes=2), "agenda: 그림자 회차"))
            cm.append(commit(s + timedelta(minutes=9), "사전 점검 숫자·작업 기록판 갱신"))
        self.assertEqual(sw.evaluate(DASH, now, runs=runs, out_commits=out), [])
        self.assertEqual(sw.evaluate(ROUTINE, now, commits=cm), [])
        self.assertEqual(sw.evaluate(PRE, now, runs=[run("2026-12-09T12:47")]), [])

    def test_pending_and_running_not_judged(self):
        now = T("2026-12-08T22:30")
        prev = [run("2026-12-07T22:08")]
        self.assertEqual(sw.evaluate(ENGINE, now, runs=prev, out_commits=[commit("2026-12-07T22:12")]), [])
        self.assertEqual(sw.evaluate(ENGINE, T("2026-12-09T01:00"), runs=prev + [run("2026-12-08T22:08", status="in_progress")],
                                     out_commits=[commit("2026-12-07T22:12")]), [])  # 12-08 22:07 회차 도는 중 → 판정 안 함

    def test_pr_runs_ignored(self):
        now = T("2026-12-09T01:00")
        r = run("2026-12-08T22:08", event="pull_request")
        self.assertEqual(states(sw.evaluate(ENGINE, now, runs=[r], out_commits=[]))["12-08 22:07"], ["MISSED"])


class States(unittest.TestCase):
    NOW = T("2026-12-09T03:00")

    def ev(self, runs, jobs=None, out=None):
        return states(sw.evaluate(ENGINE, self.NOW, runs=runs, jobs=jobs, out_commits=[] if out is None else out))["12-08 22:07"]

    def test_failed(self):
        self.assertEqual(self.ev([run("2026-12-08T22:08", "failure")]), ["FAILED"])

    def test_failed_then_rerun_ok(self):
        r = [run("2026-12-08T22:08", "failure"), run("2026-12-08T22:20")]
        self.assertNotIn("12-08 22:07", states(sw.evaluate(ENGINE, self.NOW, runs=r, out_commits=[commit("2026-12-08T22:24")])))

    def test_skipped(self):
        r = run("2026-12-08T22:08")
        self.assertEqual(self.ev([r], jobs={r["id"]: [{"conclusion": "success"}, {"conclusion": "skipped"}]}), ["SKIPPED"])

    def test_failed_and_skipped_together(self):
        a, b = run("2026-12-08T22:08", "failure"), run("2026-12-08T22:30")
        self.assertEqual(self.ev([a, b], jobs={b["id"]: [{"conclusion": "skipped"}]}), ["FAILED", "SKIPPED"])

    def test_late_and_output_missing_together(self):
        self.assertEqual(self.ev([run("2026-12-09T01:00")]), ["LATE", "OUTPUT_MISSING"])

    def test_output_missing(self):
        self.assertEqual(self.ev([run("2026-12-08T22:08")], out=[commit("2026-12-08T21:00")]), ["OUTPUT_MISSING"])

    def test_cancelled_only(self):
        self.assertEqual(self.ev([run("2026-12-08T22:08", "cancelled")]), ["FAILED"])

    def test_watcher_missing_commits(self):
        cm = [commit("2026-12-09T00:15", "agenda: 그림자 회차")]
        st = states(sw.evaluate(ROUTINE, T("2026-12-09T09:00"), commits=cm))
        self.assertEqual(st["12-09 06:13"], ["MISSED", "WATCHER_MISSING"])
        self.assertNotIn("12-09 00:13", st)

    def test_watcher_late(self):
        cm = [commit("2026-12-09T00:55", "agenda: 그림자 회차")]
        self.assertEqual(states(sw.evaluate(ROUTINE, T("2026-12-09T03:00"), commits=cm))["12-09 00:13"], ["LATE"])

    def test_fresh_watcher_stale_and_failed(self):
        found = sw.evaluate(PRE, T("2026-12-09T12:00"), runs=[run("2026-12-09T01:00"), run("2026-12-09T02:00", "failure")])
        st = {tuple(f["states"]) for f in found}
        self.assertIn(("FAILED",), st)
        self.assertIn(("STALE", "WATCHER_MISSING"), st)

    def test_no_record_is_stale(self):
        st = states(sw.evaluate(PRE, self.NOW, runs=[]))
        self.assertEqual(st["-"], ["STALE", "WATCHER_MISSING"])


class Alerts(unittest.TestCase):
    def test_pick_window(self):
        now = T("2026-12-09T12:13")
        found = sw.evaluate(DASH, now, runs=Reproduce1209.RUNS, out_commits=Reproduce1209.OUT)
        new = sw.pick(found, now)
        self.assertEqual(sorted(f["slot"].strftime("%H:%M") if f["slot"] else "-" for f in new), ["09:07"])  # 00:07 MISSED(기한 03:07Z)·STALE(00:46Z)은 지난 회차 몫
        self.assertEqual(len(sw.pick(found, now, all_=True)), len(found))

    def test_round_lines_summary_and_lost(self):
        def gh(path):
            if "hq-dashboard.yml/runs" in path:
                return {"workflow_runs": Reproduce1209.RUNS}
            if "/jobs" in path:
                return {"jobs": []}
            if "ai-hq-dashboard/commits" in path:
                return Reproduce1209.OUT
            return None
        orig = sw.load
        sw.load = lambda path=None: [DASH, ROUTINE]
        try:
            out = sw.round_lines(T("2026-12-09T00:30") + timedelta(hours=11), gh=gh, force_all=True)
        finally:
            sw.load = orig
        self.assertTrue(out[0].startswith("감시 경보:"))
        self.assertTrue(any("못 읽은 저장소: ai-hq-inbox" in l for l in out))

    def test_watcher_check(self):
        cm = [commit("2026-12-08T12:15", "agenda: 그림자 회차")]
        gh = lambda path: cm if "ai-hq-inbox/commits" in path else None  # noqa: E731
        self.assertTrue(sw.watcher_check(T("2026-12-09T08:30"), gh=gh))   # 00:13·06:13 둘 다 없음
        self.assertFalse(sw.watcher_check(T("2026-12-09T02:30"), gh=gh))  # 00:13 하나만
        self.assertIsNone(sw.watcher_check(T("2026-12-09T08:30"), gh=lambda p: None))

    def test_precheck_watch_round_read_only(self):
        """gate 의 감시 단계는 GET 만 부른다 (POST·dispatch 없음)."""
        import precheck
        calls = []
        orig = sw._gh

        def fake(path):
            calls.append(path)
            return None
        sw._gh = fake
        try:
            out = sw.round_lines(T("2026-12-09T03:00"), gh=fake)
        finally:
            sw._gh = orig
        self.assertTrue(calls)
        self.assertTrue(out and "못 읽은 저장소" in out[-1])
        src = (HQ / "dashboard" / "schedwatch.py").read_text(encoding="utf-8")
        self.assertNotIn('"POST"', src)
        self.assertNotIn("dispatches", src)
        self.assertTrue(hasattr(precheck, "watch_round"))


if __name__ == "__main__":
    unittest.main()
