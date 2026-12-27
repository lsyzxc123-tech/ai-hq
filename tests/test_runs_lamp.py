"""신호등 '예약이 안 돔' 판정 시험 (네트워크 없음): python -m unittest tests.test_runs_lamp

옛 기준 = 마지막 예약 실행이 평소 간격(최근 예약 실행 사이 중앙값)의 2.5배보다 오래됨.
고친 점 = 워크플로에 적힌 cron 으로 보면 아직 늦지 않은 때(주말을 쉬는 예약의 월요일, 하루 여러 번 몰린 예약의 밤 공백)는 빨강이 아님.
지키는 것 = 새 기준이 옛 기준보다 먼저 빨강이 되는 일은 없고, 일정한 예약에서는 빨강이 되는 시점이 옛 기준과 같다.
"""
import base64
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "dashboard"))
import runs  # noqa: E402

UTC = timezone.utc
H = timedelta(hours=1)


def at(day, hour=0, minute=0):
    """2026-12 의 날짜(14 = 월요일)와 시각 → UTC 시각. 31 을 넘으면 다음 달로 넘어간다."""
    return datetime(2026, 12, 1, tzinfo=UTC) + timedelta(days=day - 1, hours=hour, minutes=minute)


def sched(times, wf=1, name="매일 작업", path=".github/workflows/daily.yml"):
    return [{"status": "completed", "conclusion": "success", "workflow_id": wf, "name": name, "event": "schedule", "path": path,
             "created_at": t.strftime("%Y-%m-%dT%H:%M:%SZ")} for t in sorted(times, reverse=True)]


def lamp(times, now, crons="none"):
    if crons == "none":
        return runs.judge(sched(times), now)[0]
    return runs.judge(sched(times), now, crons=lambda r: crons)[0]


WEEKDAY = ["7 22 * * 1-5"]                       # 월~금 22:07
WEEK1 = [at(d, 22, 30) for d in (7, 8, 9, 10, 11)]   # 12-07(월)~12-11(금), 23분 늦게 돎
BUNCHED = ["35 12 * * *", "35 17 * * *", "17 21 * * *", "50 21 * * *", "35 23 * * *"]  # 하루 다섯 번, 밤 공백 13시간


class Weekend(unittest.TestCase):
    def test_monday_is_not_red_when_cron_skips_weekend(self):
        mon = at(14, 12)                           # 금요일 실행 뒤 61.5시간 (월요일 낮, 월요일 회차 전)
        self.assertEqual(lamp(WEEK1, mon), "빨강")           # 옛 기준(cron 모름): 주말 공백을 멈춤으로 오판
        self.assertEqual(lamp(WEEK1, mon, WEEKDAY), "초록")  # cron 으로 보면 다음 회차가 아직 안 옴

    def test_real_stop_after_friday_turns_red_after_two_missed_slots(self):
        self.assertEqual(lamp(WEEK1, at(15, 22), WEEKDAY), "초록")       # 화요일 회차 직전: 놓친 회차 1개(월)
        self.assertEqual(lamp(WEEK1, at(16, 10), WEEKDAY), "초록")       # 월·화 회차를 놓치고 12시간이 되기 직전
        self.assertEqual(lamp(WEEK1, at(16, 10, 30), WEEKDAY), "빨강")   # 예정 회차 2개 + 평소 간격의 절반

    def test_midweek_stop_same_moment_as_before(self):
        runs_ = [at(d, 22, 30) for d in (7, 8, 9)]                      # 수요일까지 돌고 멈춤 (목·금 회차를 놓침)
        t = at(9, 22, 30)
        for k in range(1, 24 * 6):
            now = t + k * H
            self.assertEqual(lamp(runs_ + [at(4, 22, 30), at(3, 22, 30), at(2, 22, 30)], now, WEEKDAY),
                             lamp(runs_ + [at(4, 22, 30), at(3, 22, 30), at(2, 22, 30)], now), now.isoformat())


class Uniform(unittest.TestCase):
    def test_daily_cron_red_at_same_hour_with_or_without_cron(self):
        times = [at(d, 9, 20) for d in range(5, 12)]
        last = times[-1]
        first_red = {}
        for label, cr in (("old", "none"), ("new", ["7 9 * * *"])):
            for k in range(1, 24 * 5):
                if lamp(times, last + k * H, cr) == "빨강":
                    first_red[label] = k
                    break
        self.assertEqual(first_red["old"], first_red["new"])
        self.assertEqual(first_red["old"], 61)       # 24시간 × 2.5 = 60시간을 넘긴 첫 시각

    def test_six_hourly_cron_same_as_before(self):
        times = [at(10) + i * 6 * H + timedelta(minutes=12) for i in range(8)]
        cr = ["0 0,6,12,18 * * *"]
        for k in range(1, 40):
            now = times[-1] + k * H
            self.assertEqual(lamp(times, now, cr), lamp(times, now), k)


class Bunched(unittest.TestCase):
    def day(self, d):
        return [at(d, 12, 50), at(d, 17, 50), at(d, 21, 30), at(d, 22, 5), at(d, 23, 50)]

    def test_night_gap_is_not_red(self):
        times = self.day(10) + self.day(11)
        now = at(12, 10)                             # 마지막 실행(23:50) 뒤 10시간, 다음 회차 12:35 전
        self.assertEqual(lamp(times, now), "빨강")             # 옛 기준: 몰린 실행 때문에 평소 간격이 짧게 잡혀 오판
        self.assertEqual(lamp(times, now, BUNCHED), "초록")

    def test_two_missed_slots_turn_red(self):
        times = self.day(10) + self.day(11)
        self.assertEqual(lamp(times, at(12, 17, 30), BUNCHED), "초록")   # 12:35 하나만 놓침
        self.assertEqual(lamp(times, at(12, 20), BUNCHED), "빨강")       # 12:35·17:35 를 놓치고 여유도 지남


class NeverLooserWhenUnknown(unittest.TestCase):
    MON = at(14, 12)

    def test_no_cron_source_keeps_old_rule(self):
        for cr in (None, [], ["0 0 1 * *"], ["엉뚱한 글"], ["7 22 * * 1-5", "bad"]):
            self.assertEqual(lamp(WEEK1, self.MON, cr), "빨강", cr)   # 못 읽음·해석 못 함 = 느슨해지지 않음

    def test_cron_lookup_error_keeps_old_rule(self):
        def boom(run):
            raise RuntimeError("x")
        self.assertEqual(runs.judge(sched(WEEK1), self.MON, crons=boom)[0], "빨강")

    def test_cron_lookup_only_when_median_rule_says_late(self):
        calls = []

        def cr(run):
            calls.append(run["path"])
            return WEEKDAY
        self.assertEqual(runs.judge(sched(WEEK1), at(12, 12), crons=cr)[0], "초록")   # 토요일 낮: 중앙값 기준으로도 정상
        self.assertEqual(calls, [])                                                    # → API 를 부르지 않음
        self.assertEqual(runs.judge(sched(WEEK1), self.MON, crons=cr)[0], "초록")
        self.assertEqual(calls, [".github/workflows/daily.yml"])

    def test_new_rule_never_red_before_old_rule(self):
        patterns = [(WEEK1, WEEKDAY), ([at(d, 9, 20) for d in range(5, 12)], ["7 9 * * *"]),
                    (Bunched().day(10) + Bunched().day(11), BUNCHED),
                    ([at(10) + i * 6 * H for i in range(8)], ["0 0,6,12,18 * * *"]),
                    ([at(10) + i * 5 * H for i in range(8)], ["23 * * * *"])]   # 매시간 적었지만 실제로는 5시간마다 도는 예약
        for times, cr in patterns:
            last = max(times)
            for k in range(1, 24 * 8):
                now = last + k * H
                if lamp(times, now, cr) == "빨강":
                    self.assertEqual(lamp(times, now), "빨강", (cr, k))

    def test_private_repo_unchanged(self):
        self.assertEqual(runs.judge(sched(WEEK1), self.MON, private=True, crons=lambda r: WEEKDAY)[0], "초록")
        self.assertEqual(runs.judge(sched(WEEK1), at(30), private=True)[0], "초록")   # 비공개는 예약 없음이 경보가 아님 (전과 같음)


class CronSource(unittest.TestCase):
    TEXT = """on:
  schedule:
    - cron: "7 22 * * 1-5"   # 평일
    # - cron: '1 1 * * *'
    - cron: '50 21 * * *'
    - cron: 35 12 * * *
  workflow_dispatch:
"""

    def test_cron_lines(self):
        self.assertEqual(runs.cron_lines(self.TEXT), ["7 22 * * 1-5", "50 21 * * *", "35 12 * * *"])
        self.assertEqual(runs.cron_lines("on: push\n"), [])
        self.assertEqual(runs.cron_lines(None), [])

    def test_workflow_crons_reads_default_branch_file_and_caches(self):
        seen = []

        def api(path):
            seen.append(path)
            return {"encoding": "base64", "content": base64.b64encode(self.TEXT.encode("utf-8")).decode()}
        cache = {}
        run = {"path": ".github/workflows/x.yml@refs/heads/main"}
        self.assertEqual(runs.workflow_crons("r", run, api, cache), ["7 22 * * 1-5", "50 21 * * *", "35 12 * * *"])
        self.assertEqual(runs.workflow_crons("r", run, api, cache), ["7 22 * * 1-5", "50 21 * * *", "35 12 * * *"])
        self.assertEqual(seen, [f"repos/{runs.OWNER}/r/contents/.github/workflows/x.yml"])

    def test_workflow_crons_unreadable_is_none(self):
        self.assertIsNone(runs.workflow_crons("r", {"path": "a.yml"}, lambda p: None))
        self.assertIsNone(runs.workflow_crons("r", {"path": "a.yml"}, lambda p: {"encoding": "base64", "content": "!!"}))
        self.assertIsNone(runs.workflow_crons("r", {}, lambda p: 1 / 0))
        self.assertIsNone(runs.workflow_crons("r", {"path": "a.yml"},
                                              lambda p: {"encoding": "base64", "content": base64.b64encode(b"on: push\n").decode()}))


if __name__ == "__main__":
    unittest.main()
