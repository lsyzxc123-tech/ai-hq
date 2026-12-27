"""신호등 '예약이 안 돔' 판정 시험 (네트워크 없음): python -m unittest tests.test_runs_lamp

옛 기준 = 마지막 예약 실행이 평소 간격(최근 예약 실행 사이 중앙값)의 2.5배보다 오래되면 빨강.
고친 점 = 그 기준에 걸렸어도 워크플로에 적힌 cron 의 다음 예정 회차가 아직 안 왔으면 빨강 대신 노랑 '쉬는 구간일 수 있음'.
          그 회차 뒤 평소 간격의 절반이 지나도 실행이 없으면 빨강.
지키는 것 = (1) 알아채는 시각은 전과 같다: 새 기준이 초록이 아닌 때 = 옛 기준이 빨강인 때
            (2) '다음 예정 회차 + 평소 간격의 절반'이 옛 기준 시각보다 앞인 멈춤은 빨강 시점도 전과 같다
            (3) cron 을 확실히 못 읽으면 옛 기준 그대로 빨강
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
WF_PATH = ".github/workflows/daily.yml"


def at(day, hour=0, minute=0):
    """2026-12 의 날짜(14 = 월요일)와 시각 → UTC 시각. 31 을 넘으면 다음 달로 넘어간다."""
    return datetime(2026, 12, 1, tzinfo=UTC) + timedelta(days=day - 1, hours=hour, minutes=minute)


def sched(times, wf=1, name="매일 작업", path=WF_PATH):
    return [{"status": "completed", "conclusion": "success", "workflow_id": wf, "name": name, "event": "schedule", "path": path,
             "created_at": t.strftime("%Y-%m-%dT%H:%M:%SZ")} for t in sorted(times, reverse=True)]


def lamp(times, now, crons="none"):
    if crons == "none":
        return runs.judge(sched(times), now)[0]
    return runs.judge(sched(times), now, crons=lambda r: crons)[0]


def first(times, crons, want, hours=24 * 30):
    """마지막 실행 뒤 처음 want 상태가 되는 시간(시간 단위). 없으면 None."""
    last = max(times)
    for k in range(1, hours):
        if lamp(times, last + k * H, crons) == want:
            return k
    return None


WEEKDAY = ["7 22 * * 1-5"]                            # 월~금 22:07
WEEK1 = [at(d, 22, 30) for d in (7, 8, 9, 10, 11)]    # 12-07(월)~12-11(금), 23분 늦게 돎
TO_THU = [at(d, 22, 30) for d in (2, 3, 4, 7, 8, 9, 10)]   # 목요일(12-10)까지 돌고 멈춤
BUNCHED = ["35 12 * * *", "35 17 * * *", "17 21 * * *", "50 21 * * *", "35 23 * * *"]  # 하루 다섯 번, 밤 공백 13시간
WATCHER = ["31 2,8,14 * * *"]                         # 하루 세 번, 밤 공백 12시간


def bunched_day(d):
    return [at(d, 12, 50), at(d, 17, 50), at(d, 21, 30), at(d, 22, 5), at(d, 23, 50)]


PATTERNS = [
    ("평일", WEEK1, WEEKDAY), ("평일 목요일 멈춤", TO_THU, WEEKDAY),
    ("매일", [at(d, 9, 20) for d in range(5, 12)], ["7 9 * * *"]),
    ("하루 다섯 번", bunched_day(10) + bunched_day(11), BUNCHED),
    ("6시간마다", [at(10) + i * 6 * H for i in range(8)], ["0 0,6,12,18 * * *"]),
    ("매시간 적었지만 5시간마다 돎", [at(10) + i * 5 * H for i in range(8)], ["23 * * * *"]),
    ("하루 세 번 08시 뒤 멈춤", [at(d, h, 40) for d in (9, 10) for h in (2, 8, 14)] + [at(11, 2, 40), at(11, 8, 40)], WATCHER),
    ("하루 세 번 14시 뒤 멈춤", [at(d, h, 40) for d in (9, 10, 11) for h in (2, 8, 14)], WATCHER),
    ("주 1회", [at(d, 12, 20) for d in (6, 13, 20, 27)], ["0 12 * * 0"]),
    ("하루 다섯 번 고르지 않게", [at(d, h, 10) for d in (9, 10) for h in (0, 4, 8, 12, 15)], ["0 0,4,8,12,15 * * *"]),
]


class NoticedAsEarlyAsBefore(unittest.TestCase):
    """느슨해지지 않음: 처음 알아채는 시각(초록이 아닌 첫 시각)이 옛 기준과 같다."""

    def test_not_green_exactly_when_old_rule_is_red(self):
        for label, times, cr in PATTERNS:
            last = max(times)
            for k in range(1, 24 * 20):
                now = last + k * H
                self.assertEqual(lamp(times, now, cr) != "초록", lamp(times, now) == "빨강", (label, k))

    def test_red_no_later_than_next_slot_plus_half_interval(self):
        # 빨강 시각 = max(옛 기준 시각, 다음 예정 회차 + 평소 간격의 절반). 다음 예정 회차는 늦어도 7일 안.
        for label, times, cr in PATTERNS:
            ts = sorted(times, reverse=True)[:7]
            med = sorted((a - b).total_seconds() / 3600 for a, b in zip(ts, ts[1:]))[(len(ts) - 1) // 2]
            nxt = runs.next_slot(cr, max(times))
            self.assertLessEqual(nxt - max(times), timedelta(days=7, minutes=1), label)
            old, new = first(times, "none", "빨강"), first(times, cr, "빨강")
            bound = int((nxt - max(times)).total_seconds() / 3600 + med / 2) + 1
            self.assertGreaterEqual(new, old, label)
            self.assertLessEqual(new, max(old, bound), label)

    def test_every_stop_ends_red(self):
        for label, times, cr in PATTERNS:
            k = first(times, cr, "빨강")
            self.assertIsNotNone(k, label)
            self.assertEqual(lamp(times, max(times) + (k + 24 * 30) * H, cr), "빨강", label)   # 한 번 빨강이면 계속 빨강

    def test_red_at_same_hour_when_next_slot_already_passed(self):
        # 다음 예정 회차가 옛 기준 시각 전에 이미 지난 멈춤: 노랑 구간 없이 전과 같은 시각에 빨강
        for label in ("평일 목요일 멈춤", "매일", "6시간마다", "매시간 적었지만 5시간마다 돎",
                      "하루 세 번 08시 뒤 멈춤", "하루 세 번 14시 뒤 멈춤", "주 1회"):
            times, cr = next((t, c) for n, t, c in PATTERNS if n == label)
            self.assertEqual(first(times, cr, "빨강"), first(times, "none", "빨강"), label)
            self.assertIsNone(first(times, cr, "노랑"), label)
        self.assertEqual(first(TO_THU, WEEKDAY, "빨강"), 61)        # 24시간 × 2.5 = 60시간을 넘긴 첫 시각 (일요일)

    def test_run_just_before_slot_does_not_skip_that_slot(self):
        last = at(10, 23, 34) + timedelta(seconds=30)               # 23:35 회차 30초 전에 생긴 실행
        self.assertEqual(runs.next_slot(BUNCHED, last), at(10, 23, 35))
        self.assertEqual(runs.next_slot(BUNCHED, at(10, 23, 35)), at(11, 12, 35))   # 회차 시각에 생긴 실행은 그 회차 것

    def test_cron_lookup_failing_once_shows_red_that_time(self):
        # 조회가 한 번 실패하면 그 회차만 빨강(엄격한 쪽), 다시 읽히면 노랑으로 돌아온다
        got = [runs.judge(sched(WEEK1), at(14, h), crons=lambda r, c=c: c)[0] for h, c in ((11, WEEKDAY), (12, None), (13, WEEKDAY))]
        self.assertEqual(got, ["노랑", "빨강", "노랑"])


class RestGap(unittest.TestCase):
    def test_weekend_is_yellow_with_next_slot_not_red(self):
        mon = at(14, 12)                                    # 금요일 실행 뒤 61.5시간 (월요일 낮, 월요일 회차 전)
        self.assertEqual(lamp(WEEK1, mon), "빨강")          # 옛 기준(cron 모름): 주말 공백을 멈춤으로 오판
        st, note, _ = runs.judge(sched(WEEK1), mon, crons=lambda r: WEEKDAY)
        self.assertEqual(st, "노랑")
        self.assertIn("쉬는 구간일 수 있음", note)
        self.assertIn("다음 예정 회차 12-15 07:07 KST", note)   # 월요일 22:07 UTC
        self.assertIn("매일 작업", note)

    def test_stop_after_friday_red_after_one_missed_slot(self):
        self.assertEqual(lamp(WEEK1, at(14, 23), WEEKDAY), "노랑")       # 월요일 회차 시각은 지났지만 여유 안
        self.assertEqual(lamp(WEEK1, at(15, 10), WEEKDAY), "노랑")       # 여유(평소 간격의 절반 = 12시간) 끝나기 직전
        st, note, _ = runs.judge(sched(WEEK1), at(15, 10, 30), crons=lambda r: WEEKDAY)
        self.assertEqual(st, "빨강")                                      # 예정 회차 1개를 놓치고 여유도 지남
        self.assertIn("예약이 안 돔", note)

    def test_night_gap_of_bunched_cron(self):
        times = bunched_day(10) + bunched_day(11)
        self.assertEqual(lamp(times, at(12, 10)), "빨강")                # 옛 기준: 몰린 실행 때문에 평소 간격이 짧게 잡혀 오판
        self.assertEqual(lamp(times, at(12, 10), BUNCHED), "노랑")       # 다음 회차 12:35 전
        self.assertEqual(lamp(times, at(12, 13), BUNCHED), "노랑")       # 12:35 지났지만 여유 안
        self.assertEqual(lamp(times, at(12, 16), BUNCHED), "빨강")       # 12:35 를 놓치고 여유도 지남

    def test_rest_note_joins_failure_note(self):
        failed = dict(sched([at(14, 11)], wf=2, name="알림", path=".github/workflows/n.yml")[0], conclusion="failure", event="push")
        st, note, _ = runs.judge(sched(WEEK1) + [failed], at(14, 12), crons=lambda r: WEEKDAY)
        self.assertEqual(st, "노랑")
        self.assertIn("마지막 실행 실패 — 알림", note)
        self.assertIn("쉬는 구간일 수 있음", note)

    def test_missed_slot_in_another_workflow_stays_red(self):
        other = sched([at(d, 9, 20) for d in range(5, 12)], wf=2, name="다른 작업", path=".github/workflows/o.yml")
        cr = {WF_PATH: WEEKDAY, ".github/workflows/o.yml": ["7 9 * * *"]}
        st, note, _ = runs.judge(sched(WEEK1) + other, at(14, 12), crons=lambda r: cr[r["path"]])
        self.assertEqual(st, "빨강")
        self.assertIn("다른 작업", note)
        self.assertNotIn("매일 작업", note)


class UnknownCronKeepsOldRule(unittest.TestCase):
    MON = at(14, 12)

    def test_unreadable_or_unsupported_cron_is_red(self):
        for cr in (None, [], ["0 0 1 * *"], ["엉뚱한 글"], ["7 22 * * 1-5", "bad"], ["7 22 * * 1-5", "5/15 * * * *"],
                   ["7 22 * * 1/2"], ["*/90 22 * * 1-5"], ["75 22 * * 1-5"], ["7 22 * * 1-7"], ["7 24 * * 1-5"]):
            self.assertEqual(lamp(WEEK1, self.MON, cr), "빨강", cr)

    def test_cron_lookup_error_is_red(self):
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
        self.assertEqual(runs.judge(sched(WEEK1), self.MON, crons=cr)[0], "노랑")
        self.assertEqual(calls, [WF_PATH])

    def test_private_repo_unchanged(self):
        self.assertEqual(runs.judge(sched(WEEK1), self.MON, private=True, crons=lambda r: WEEKDAY)[0], "초록")
        self.assertEqual(runs.judge(sched(WEEK1), at(30), private=True)[0], "초록")   # 비공개는 예약 없음이 경보가 아님 (전과 같음)

    def test_cron_ok_only_plain_shapes(self):
        for c in ("7 22 * * 1-5", "*/15 * * * *", "7,27,47 * * * *", "31 2,8,14 * * *", "0 12 * * 0"):
            self.assertTrue(runs.cron_ok(c), c)
        for c in ("5/15 * * * *", "0 0 * * 1/2", "*/90 * * * *", "0 0 1 * *", "0 0 * 1 *", "@daily", "0 0 * *", "0 0 * * MON", "0 0 * * 7", "0 0 * * */7",
                  "60 0 * * *", "0 24 * * *"):
            self.assertFalse(runs.cron_ok(c), c)


class CronSource(unittest.TestCase):
    TEXT = """on:
  schedule:
    - cron: "7 22 * * 1-5"   # 평일
    # - cron: '1 1 * * *'
    - cron: '50 21 * * *'
    - cron: 35 12 * * *
  workflow_dispatch:
"""
    WANT = ["7 22 * * 1-5", "50 21 * * *", "35 12 * * *"]

    def _content(self, text):
        return {"encoding": "base64", "content": base64.b64encode(text.encode("utf-8")).decode()}

    def test_cron_lines(self):
        self.assertEqual(runs.cron_lines(self.TEXT), self.WANT)
        self.assertIsNone(runs.cron_lines("on: push\n"))
        self.assertIsNone(runs.cron_lines(None))

    def test_partly_readable_file_is_none(self):
        base = 'on:\n  schedule:\n    - cron: "0 0 * * 1"\n'
        self.assertEqual(runs.cron_lines(base), ["0 0 * * 1"])
        for extra in ('    - {cron: "17 * * * *"}\n', '    - "cron": "17 * * * *"\n', "    - cron: >-\n        17 * * * *\n",
                      '      timezone: "Asia/Seoul"\n', '    - "cr\\x6fn": "17 * * * *"\n', '    - cron: "0 0 1 * *"\n', '    - cron: "5/15 * * * *"\n', "jobs:\n  a:\n    steps:\n      - run: 'echo cron: x'\n"):
            self.assertIsNone(runs.cron_lines(base + extra), extra)   # 성긴 cron 만 읽혀 느슨해지는 일을 막음

    def test_workflow_crons_reads_default_branch_file_and_caches(self):
        seen = []

        def api(path):
            seen.append(path)
            return self._content(self.TEXT)
        cache = {}
        run = {"path": ".github/workflows/x.yml@refs/heads/main"}
        self.assertEqual(runs.workflow_crons("r", run, api, cache), self.WANT)
        self.assertEqual(runs.workflow_crons("r", run, api, cache), self.WANT)
        self.assertEqual(seen, [f"repos/{runs.OWNER}/r/contents/.github/workflows/x.yml"])

    def test_workflow_crons_unreadable_is_none(self):
        self.assertIsNone(runs.workflow_crons("r", {"path": "a.yml"}, lambda p: None))
        self.assertIsNone(runs.workflow_crons("r", {"path": "a.yml"}, lambda p: {"encoding": "base64", "content": "!!"}))
        self.assertIsNone(runs.workflow_crons("r", {"path": "a.yml"}, lambda p: [1]))
        self.assertIsNone(runs.workflow_crons("r", {}, lambda p: 1 / 0))
        self.assertIsNone(runs.workflow_crons("r", {"path": "a.yml"}, lambda p: self._content("on: push\n")))


class CollectWiring(unittest.TestCase):
    def _collect(self, contents):
        real_api, real_dt = runs._api, runs.datetime

        class Fixed(datetime):
            @classmethod
            def now(cls, tz=None):
                return at(14, 12)
        calls = []

        def api(path):
            calls.append(path)
            if "/actions/runs?" in path:
                return {"workflow_runs": sched(WEEK1)}
            return contents
        runs._api, runs.datetime = api, Fixed
        try:
            return runs.collect(["r"])[0], calls
        finally:
            runs._api, runs.datetime = real_api, real_dt

    def test_collect_reads_cron_and_shows_yellow(self):
        row, calls = self._collect({"encoding": "base64", "content": base64.b64encode(b'on:\n  schedule:\n    - cron: "7 22 * * 1-5"\n').decode()})
        self.assertEqual(row["state"], "노랑")
        self.assertIn("다음 예정 회차", row["note"])
        self.assertEqual(calls[1], f"repos/{runs.OWNER}/r/contents/{WF_PATH}")
        self.assertEqual(len(calls), 2)

    def test_collect_unreadable_cron_stays_red(self):
        row, _ = self._collect(None)
        self.assertEqual(row["state"], "빨강")


if __name__ == "__main__":
    unittest.main()
