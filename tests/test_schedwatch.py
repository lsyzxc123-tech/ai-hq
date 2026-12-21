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
        "cron": "7 0,9 * * *", "on_time_min": 60, "deadline_min": 180,
        "output": {"repo": "ai-hq-dashboard", "within_min": 15, "mode": "latest"}, "stale_h": 18}
ENGINE = {"id": "e", "name": "엔진", "kind": "runs", "repo": "x-engine", "workflow": "d.yml", "cron": "7 22 * * 1-5",
          "on_time_min": 30, "deadline_min": 120, "output": {"repo": "x", "within_min": 15}}
ROUTINE = {"id": "hq-routine", "name": "예약 작업", "kind": "commits", "repo": "ai-hq-inbox", "commit_prefix": "agenda: 그림자 회차",
           "cron": "13 0,6,12 * * *", "on_time_min": 30, "deadline_min": 120, "stale_h": 14, "role": "watcher"}
PRE = {"id": "hq-precheck", "name": "사전 점검", "kind": "fresh", "repo": "ai-hq", "workflow": "hq-precheck.yml", "stale_h": 14,
       "role": "watcher"}


def table():
    return {t["id"]: t for t in sw.load()}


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
        stuck = prev + [run("2026-12-08T22:08", status="in_progress")]
        self.assertEqual(sw.evaluate(ENGINE, T("2026-12-08T23:00"), runs=stuck, out_commits=[commit("2026-12-07T22:12")]), [])  # 도는 중·기한 전
        st = states(sw.evaluate(ENGINE, T("2026-12-09T01:00"), runs=stuck, out_commits=[commit("2026-12-07T22:12")]))
        self.assertEqual(st, {"12-08 22:07": ["LATE"]})  # 기한 지나도 대기·실행 중 = 멈춘 실행

    def test_pr_runs_ignored(self):
        now = T("2026-12-09T01:00")
        r = run("2026-12-08T22:08", event="pull_request")
        self.assertEqual(states(sw.evaluate(ENGINE, now, runs=[r], out_commits=[]))["12-08 22:07"], ["MISSED"])


class NormalSweep(unittest.TestCase):
    """실제 표(schedules.json) 값으로 정상 운영 3일을 만들고 15분마다 '회차 직전'처럼 판정 → 아침 요약 포함 0건 (독립 검증 1차 오탐 2건 재현)."""
    def test_sweep_all_round_times(self):
        tb = table()
        start, end = T("2026-12-07T00:00"), T("2026-12-11T00:00")
        dash_runs, rout = [], []
        for s in sw.slots(tb["hq-dashboard"]["cron"], start - timedelta(days=2), end):
            dash_runs.append(run(s + timedelta(minutes=96)))  # 실측 GitHub 지연
            dash_runs.append(run(s + timedelta(minutes=130), event="workflow_dispatch"))  # 같은 창 지시·승인 깨우기
        for s in sw.slots(tb["hq-routine"]["cron"], start - timedelta(days=2), end):
            rout.append(commit(s + timedelta(minutes=3), "agenda: 그림자 회차"))
        pre = [run(t) for t in sw.slots("47 2,9,17,22 * * *", start - timedelta(days=2), end)]  # 사전 점검은 하루 몇 번만 뜸
        eng = tb["chart-daily"]
        eruns, eout = [], []
        for n, s in enumerate(sw.slots(eng["cron"], start - timedelta(days=4), end)):
            if n % 2:
                eruns.append(run(s + timedelta(minutes=1), "failure", event="workflow_dispatch"))  # 실패 뒤 재실행 성공
                eruns.append(run(s + timedelta(minutes=10), event="workflow_dispatch"))
                eout.append(commit(s + timedelta(minutes=15)))
            else:
                eruns.append(run(s + timedelta(minutes=1), event="workflow_dispatch"))
                eout.append(commit(s + timedelta(minutes=6)))
        t = start
        bad = []
        while t < end:
            seen = lambda xs: [x for x in xs if sw._t(x["created_at"]) + timedelta(minutes=3) <= t]  # noqa: E731
            pubs = [sw._t(r["created_at"]) + timedelta(minutes=4) for r in seen(dash_runs)]  # 실행마다 게시, 강제 push 라 마지막 1개만 남음
            dash_out = [commit(max(pubs))] if pubs else []
            wruns = [run(x + timedelta(minutes=40)) for x in sw.slots(tb["hq-watcher"]["cron"], start - timedelta(days=2), end)]
            f = (sw.evaluate(tb["hq-dashboard"], t, runs=seen(dash_runs), out_commits=dash_out)
                 + sw.evaluate(tb["hq-routine"], t, commits=[c for c in rout if sw._t(c["commit"]["committer"]["date"]) <= t])
                 + sw.evaluate(tb["hq-precheck"], t, runs=seen(pre))
                 + sw.evaluate(tb["hq-watcher"], t, runs=seen(wruns))
                 + sw.evaluate(eng, t, runs=seen(eruns), out_commits=[c for c in eout if sw._t(c["commit"]["committer"]["date"]) <= t]))
            got = sw.pick(f, t, summary=True)
            if got:
                bad.append((t, sw.lines(got)))
            t += timedelta(minutes=15)
        self.assertEqual(bad, [])

    def test_force_pushed_output_latest_only(self):
        """ai-hq-dashboard 는 강제 push 로 커밋 1개만 남음 → 지난 회차를 결과물 누락으로 보지 않음."""
        now = T("2026-12-09T00:14")
        runs = [run("2026-12-08T00:20"), run("2026-12-08T09:20")]
        self.assertEqual(sw.evaluate(DASH, now, runs=runs, out_commits=[commit("2026-12-08T09:24")]), [])
        st = states(sw.evaluate(DASH, T("2026-12-08T10:00"), runs=runs, out_commits=[commit("2026-12-08T00:24")]))
        self.assertEqual(st["12-08 09:07"], ["OUTPUT_MISSING"])  # 최근 실행 뒤 게시 없음은 잡음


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
        found = sw.evaluate(PRE, T("2026-12-09T16:00"), runs=[run("2026-12-09T01:00"), run("2026-12-09T02:00", "failure")])
        st = {tuple(f["states"]) for f in found}
        self.assertIn(("FAILED",), st)
        self.assertIn(("STALE", "WATCHER_MISSING"), st)

    def test_no_record_is_stale(self):
        st = states(sw.evaluate(PRE, self.NOW, runs=[]))
        self.assertEqual(st["-"], ["STALE", "WATCHER_MISSING"])


class Alerts(unittest.TestCase):
    def _round(self, now, data):
        def gh(path):
            for k, v in data.items():
                if k in path:
                    return v
            return {"jobs": []} if "/jobs" in path else None
        orig = sw.load
        sw.load = lambda path=None: [DASH, ROUTINE, {**ENGINE, "repo": "chart-ai-engine", "workflow": "chart-ai.yml"}]
        try:
            return sw.round_lines(now, gh=gh)
        finally:
            sw.load = orig

    def test_routine_does_not_flag_itself(self):
        cm = [commit("2026-12-08T12:15", "agenda: 그림자 회차"), commit("2026-12-09T00:15", "agenda: 그림자 회차")]
        out = self._round(T("2026-12-09T08:40"), {"ai-hq-inbox/commits": cm,
                                                 "hq-dashboard.yml/runs": {"workflow_runs": [run("2026-12-08T09:20"), run("2026-12-09T00:20")]},
                                                 "ai-hq-dashboard/commits": [commit("2026-12-09T00:24")],
                                                 "chart-ai.yml/runs": {"workflow_runs": [run("2026-12-08T22:08")]}, "chart-ai/commits": [commit("2026-12-08T22:12")]})
        self.assertEqual(out, [])  # 06:13 회차가 2시간 넘게 늦게(08:40) 돌아도 자기 회차를 미실행으로 안 봄

    def test_missed_morning_round_makes_next_round_summary(self):
        cm = [commit("2026-12-08T12:15", "agenda: 그림자 회차")]  # 00:13 회차 없음 → 06:13 회차가 요약
        out = self._round(T("2026-12-09T06:20"), {"ai-hq-inbox/commits": cm, "hq-dashboard.yml/runs": {"workflow_runs": [run("2026-12-08T09:20")]},
                                                 "ai-hq-dashboard/commits": [commit("2026-12-08T09:24")],
                                                 "chart-ai.yml/runs": {"workflow_runs": [run("2026-12-08T22:08")]}, "chart-ai/commits": [commit("2026-12-08T22:12")]})
        self.assertTrue(out and "지난 24시간" in out[0])
        self.assertTrue(any("12-09 09:07 회차" in l and "예약 미실행" in l for l in out))
        self.assertTrue(any("예약 작업" in l and "12-09 09:13 회차" in l for l in out))

    def _outage_data(self, routine):
        r = run("2026-12-08T22:10", "failure")
        r["run_attempt"] = 2  # heal 재실행 몫이 아님
        return {"ai-hq-inbox/commits": routine,
                "hq-dashboard.yml/runs": {"workflow_runs": [run("2026-12-09T00:20"), run("2026-12-09T09:20"), run("2026-12-10T00:20")]},
                "ai-hq-dashboard/commits": [commit("2026-12-09T00:24"), commit("2026-12-09T09:24"), commit("2026-12-10T00:24")],
                "chart-ai.yml/runs": {"workflow_runs": [r, run("2026-12-09T22:08")]},
                "chart-ai/commits": [commit("2026-12-09T22:12")]}

    def test_problem_during_routine_outage_is_recovered_by_next_round(self):
        # 야간 장애 시뮬 S5 재현: 예약 작업이 하루 통째로 빠지면 그 직전 생긴 실패(차트 12-09 07:07 KST 회차)가
        # 다음 아침 요약의 24시간 창 밖이라 아무 경보에도 안 나왔다 → 마지막으로 돈 회차 뒤부터 회수.
        out = self._round(T("2026-12-10T00:16"), self._outage_data([commit("2026-12-08T12:15", "agenda: 그림자 회차")]))
        self.assertTrue(any("12-09 07:07 회차" in l and "실행 실패" in l for l in out), out)
        self.assertTrue(any("감시 공백" in l for l in out), out)

    def test_recovered_outage_is_not_repeated_next_round(self):
        cm = [commit("2026-12-08T12:15", "agenda: 그림자 회차"), commit("2026-12-10T00:16", "agenda: 그림자 회차")]
        out = self._round(T("2026-12-10T06:20"), self._outage_data(cm))
        self.assertFalse(any("감시 공백" in l or "12-09 07:07 회차" in l for l in out), out)

    def test_failure_decided_after_morning_round_is_still_reported(self):
        # 야간 장애 시뮬 S9 재현: 08:47 KST 회차가 09:02 에 실패하면 09:13 아침 요약 때는 판정 보류(재시도 대기 30분),
        # 15:13 회차는 '아침 요약 뒤'만 보는데 실패 시각(09:02)으로 세서 빠지고, 다음 날 요약은 24시간 창 밖 → 영영 안 나왔다.
        task = {**ENGINE, "cron": "47 23 * * 1-5"}
        r = run("2026-12-08T23:52", "failure", dur_min=10)
        r["run_attempt"] = 2
        seen = []
        for now, summary in ((T("2026-12-09T00:16"), True), (T("2026-12-09T06:16"), False), (T("2026-12-09T12:16"), False),
                             (T("2026-12-10T00:16"), True)):
            seen += sw.pick(sw.evaluate(task, now, runs=[r], jobs={}, out_commits=[]), now, summary=summary)
        self.assertTrue(any("FAILED" in f["states"] and f["slot"] == T("2026-12-08T23:47") for f in seen), seen)

    def test_failure_finished_after_deadline_is_reported_with_its_own_time(self):
        # 기한(22:07+120분=00:07) 뒤에 끝난 실패는 끝난 시각이 판정 시각이다. 기한으로 당겨 적으면 이미 지난 회차로 묻혔다.
        r = run("2026-12-09T00:20", "failure", dur_min=10)
        found = sw.evaluate(ENGINE, T("2026-12-09T03:00"), runs=[r], jobs={}, out_commits=[])
        failed = [f for f in found if "FAILED" in f["states"]]
        self.assertTrue(failed, states(found))
        self.assertGreaterEqual(failed[0]["at"], T("2026-12-09T00:30"), failed[0])

    def test_heal_retry_failure_left_to_heal(self):
        r = run("2026-12-09T05:50", "failure")
        r["run_attempt"] = 1
        found = self._round(T("2026-12-09T06:20"), {"ai-hq-inbox/commits": [commit("2026-12-09T00:15", "agenda: 그림자 회차")],
                                                   "hq-dashboard.yml/runs": {"workflow_runs": [run("2026-12-08T09:20"), run("2026-12-09T00:20")]},
                                                   "ai-hq-dashboard/commits": [commit("2026-12-09T00:24")],
                                                   "chart-ai.yml/runs": {"workflow_runs": [run("2026-12-08T22:08")]},
                                                   "chart-ai/commits": [commit("2026-12-08T22:12")]})
        self.assertEqual(found, [])

    def test_latest_mode_two_runs_in_slot(self):
        runs = [run("2026-12-09T00:10"), run("2026-12-09T00:40", event="workflow_dispatch")]
        st = states(sw.evaluate(DASH, T("2026-12-09T02:00"), runs=runs, out_commits=[commit("2026-12-08T09:24")]))
        self.assertEqual(st["12-09 00:07"], ["OUTPUT_MISSING"])
        self.assertNotIn("12-09 00:07", states(sw.evaluate(DASH, T("2026-12-09T02:00"), runs=runs, out_commits=[commit("2026-12-09T00:45")])))

    def test_stale_repeated_in_summary(self):
        found = [{"task": "a", "name": "A", "slot": None, "states": ["STALE"], "at": T("2026-12-07T18:00"), "note": ""}]
        self.assertEqual(len(sw.pick(found, T("2026-12-09T00:14"), summary=True)), 1)  # 이틀째 이어지는 오래된 자료도 요약에 다시

    def test_summary_then_next_round_no_repeat(self):
        """아침 요약에 나온 것은 다음 회차(15:13 KST)에 다시 안 나오고, 지연은 요약에만."""
        found = [{"task": "a", "name": "A", "slot": T("2026-12-08T22:07"), "states": ["MISSED"], "at": T("2026-12-09T00:07"), "note": ""},
                 {"task": "b", "name": "B", "slot": T("2026-12-09T03:07"), "states": ["LATE"], "at": T("2026-12-09T04:00"), "note": ""},
                 {"task": "c", "name": "C", "slot": T("2026-12-09T03:07"), "states": ["FAILED"], "at": T("2026-12-09T04:10"), "note": ""}]
        morning = sw.pick(found, T("2026-12-09T00:14"), summary=True)
        self.assertEqual([f["task"] for f in morning], ["a"])
        nxt = sw.pick(found, T("2026-12-09T06:14"))
        self.assertEqual([f["task"] for f in nxt], ["c"])  # a 는 요약 몫, b(지연)는 다음 요약 몫
        again = sw.pick(found, T("2026-12-10T00:14"), summary=True)
        self.assertEqual(sorted(f["task"] for f in again), ["b", "c"])  # 24시간 넘은 a 는 다시 안 나옴

    def test_summary_late_round_still_summarizes(self):
        found = [{"task": "a", "name": "A", "slot": None, "states": ["STALE"], "at": T("2026-12-08T18:00"), "note": ""}]
        out = sw.pick(found, T("2026-12-09T01:30"), summary=(T("2026-12-09T01:30").astimezone(sw.KST).hour in sw.SUMMARY_HOURS))
        self.assertEqual(len(out), 1)  # 10:30 KST 로 늦은 아침 회차도 요약

    def test_watcher_recovered(self):
        cm = [commit("2026-12-08T12:15", "agenda: 그림자 회차"), commit("2026-12-09T12:15", "agenda: 그림자 회차")]
        gh = lambda path: cm if "ai-hq-inbox/commits" in path else None  # noqa: E731
        self.assertFalse(sw.watcher_check(T("2026-12-09T12:47"), gh=gh))  # 00:13·06:13 빠졌지만 12:15 기록 → 되살아남

    def test_pick_window(self):
        now = T("2026-12-09T12:13")
        found = sw.evaluate(DASH, now, runs=Reproduce1209.RUNS, out_commits=Reproduce1209.OUT)
        new = sw.pick(found, now)
        self.assertEqual(sorted(f["slot"].strftime("%H:%M") if f["slot"] else "-" for f in new), ["09:07"])  # 00:07 MISSED(기한 03:07Z)는 지난 회차 몫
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
            out = sw.round_lines(T("2026-12-09T03:00"), gh=fake, force_all=True)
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


class ActiveFrom(unittest.TestCase):
    def test_slots_before_active_from_not_judged(self):
        import schedwatch
        t = {"id": "w", "name": "w", "kind": "runs", "repo": "ai-hq", "workflow": "x.yml", "cron": "31 2,8,14 * * *",
             "on_time_min": 180, "deadline_min": 300, "role": "watcher", "active_from": "2026-12-09T11:30:00Z"}
        now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
        self.assertEqual(schedwatch.evaluate(t, now, runs=[]), [])
        later = datetime(2026, 12, 9, 20, 0, tzinfo=timezone.utc)  # 14:31 회차 기한(19:31) 지남 → 미실행
        f = schedwatch.evaluate(t, later, runs=[])
        self.assertEqual([x["states"] for x in f], [["MISSED", "WATCHER_MISSING"]])
        t.pop("active_from")
        self.assertTrue(len(schedwatch.evaluate(t, now, runs=[])) >= 2)
