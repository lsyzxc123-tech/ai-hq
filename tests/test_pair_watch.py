"""A1·Micro 동시 다운 외부 감시 합성 시험. 가짜 GitHub 응답·주입 시계만. 서버·API·보관함 접속 0.
python -m unittest tests.test_pair_watch
"""
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "prototype" / "pair_watch"))
import pair_watch as pw  # noqa: E402

T0 = datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc)


def fake(ages, now, errors=0):
    """ages: {경로: 분 | None(없음) | 'err'}. errors: 앞 N번 호출은 오류."""
    box = {"n": 0}

    def gh(path):
        if path.endswith(f"/{pw.REPO}"):
            return ("absent", None) if ages.get("__repo__") == "gone" else ("ok", {})
        box["n"] += 1
        if box["n"] <= errors:
            return "error", None
        for p, a in ages.items():
            if p in path:
                if "sha=heartbeat" not in path:
                    return "error", None
                if a is None:
                    return "absent", None
                if a == "err":
                    return "error", None
                t = now - timedelta(minutes=a)
                return "ok", [{"commit": {"committer": {"date": t.strftime("%Y-%m-%dT%H:%M:%SZ")}}}]
        return "absent", None
    return gh


def go(a1, mi, silence_after=0, **kw):
    """둘의 마지막 박동 나이를 now 기준으로 주고 한 회차 실행."""
    now = T0
    gh = fake({"a1_watch": a1, "micro_watch": mi}, now)
    return pw.run(gh, now, sleep=lambda s: None, **kw)


class Verdicts(unittest.TestCase):
    def test_healthy(self):
        self.assertEqual(go(10, 20)[:2], ("OK", 0))

    def test_not_armed_before_install(self):
        self.assertEqual(go(None, None)[:2], ("NOT_ARMED", 0))

    def test_one_side_absent_is_not_stale(self):
        self.assertEqual(go(10, None)[:2], ("OK", 0))
        self.assertEqual(go(500, None)[0], "ALERT_ONE")  # 있던 쪽이 6시간 넘게 조용

    def test_both_down_is_caught(self):  # 구멍 재현: 서로만 보면 무음이던 경우
        v, c, _, s = go(100, 130)
        self.assertEqual((v, c), ("ALERT_BOTH", 1))
        self.assertEqual(round(s), 100)

    def test_boundary_ninety(self):
        self.assertEqual(go(90, 90)[0], "OK")           # 정확히 기준은 정상
        self.assertEqual(go(91, 95)[0], "ALERT_BOTH")

    def test_single_side_down_is_not_pair_alert(self):  # 한쪽만 죽음 = 서로 보는 경로 몫, 여기선 조용
        for a1, mi in ((300, 10), (10, 300)):
            self.assertEqual(go(a1, mi)[:2], ("OK", 0))

    def test_one_side_long(self):                        # 6시간 넘게 못 알렸으면 외부가 알림
        v, c, _, _ = go(400, 10)
        self.assertEqual((v, c), ("ALERT_ONE", 1))

    def test_api_error_is_unknown_not_ok(self):
        now = T0
        gh = fake({"a1_watch": "err", "micro_watch": 10}, now)
        v, c, _, _ = pw.run(gh, now, sleep=lambda s: None)
        self.assertEqual((v, c), ("UNKNOWN", 2))

    def test_transient_error_retried(self):
        now = T0
        gh = fake({"a1_watch": 10, "micro_watch": 10}, now, errors=2)
        self.assertEqual(pw.run(gh, now, sleep=lambda s: None)[:2], ("OK", 0))   # 3회 안에 회복하면 오탐 없음

    def test_future_heartbeat_is_not_alive(self):         # 시계가 앞선 쪽이 '살아 있음'을 위조하지 못함
        self.assertEqual(go(-300, 500)[:2], ("UNKNOWN", 2))   # 위조된 쪽은 살아 있다고 안 셈, 모름으로 시끄럽게
        self.assertNotEqual(go(-300, 100)[0], "OK")

    def test_both_down_even_if_one_future_is_unknown(self):
        self.assertEqual(go(-300, 200)[1], 2)


class Cooldown(unittest.TestCase):
    def test_alerts_only_in_windows_with_six_hourly_runs(self):
        outage = T0
        fired = []
        for h in range(0, 48, 6):                       # 6시간마다 회차, 침묵은 10분 전부터라 가정
            now = outage + timedelta(hours=h, minutes=95)
            gh = fake({"a1_watch": h * 60 + 95, "micro_watch": h * 60 + 95}, now)
            v, c, _, _ = pw.run(gh, now, sleep=lambda s: None)
            fired.append((h, v, c))
        loud = [x for x in fired if x[2] == 1]
        # 사건 시작 창(회차 2번)과 24시간 뒤 창에서만 시끄럽다. 창 밖은 조용
        self.assertEqual([x[0] for x in loud], [0, 6, 24, 30])
        self.assertTrue(all(x[1] == "ALERT_BOTH_QUIET" for x in fired if x[2] == 0))

    def test_no_cooldown_alerts_every_run(self):
        self.assertEqual(go(400, 400, cooldown=False)[1], 1)

    def test_recovery_then_new_outage_alerts_again(self):
        self.assertEqual(go(100, 100)[1], 1)             # 새 사건 = 침묵 시작이 다시 짧음
        self.assertEqual(go(5, 5)[1], 0)

    def test_window_math(self):
        self.assertTrue(pw.in_window(90, 90, 360, 1440))
        self.assertTrue(pw.in_window(809, 90, 360, 1440))
        self.assertFalse(pw.in_window(810, 90, 360, 1440))
        self.assertTrue(pw.in_window(1530, 90, 360, 1440))

    def _loud_count(self, spacing_run, first_silence, days=5, spacing_arg=360):
        loud, t = 0, first_silence
        for _ in range(int(days * 1440 / spacing_run)):
            now = T0
            gh = fake({"a1_watch": t, "micro_watch": t}, now)
            loud += pw.run(gh, now, spacing_min=spacing_arg, sleep=lambda s: None)[1] == 1
            t += spacing_run
        return loud

    def test_every_phase_alerts_at_least_once(self):      # 검토 C1: 위상·지터에 따라 사건을 놓치면 안 됨
        for run_every in (360, 361, 420, 300):
            for first in range(91, 91 + run_every, 7):
                self.assertGreaterEqual(self._loud_count(run_every, first, days=3), 1, (run_every, first))

    def test_daily_runs_never_go_silent(self):            # 하루 1회 회차: 영구 무음 금지
        for first in (95, 300, 500, 800, 1200):
            self.assertGreaterEqual(self._loud_count(1440, first, spacing_arg=1440), 5, first)


class Guards(unittest.TestCase):
    def test_repo_unreadable_is_unknown_not_not_armed(self):   # 토큰 권한 빠짐=404 가 초록불이 되면 안 됨 (검토 C2)
        now = T0
        gh = fake({"__repo__": "gone", "a1_watch": None, "micro_watch": None}, now)
        self.assertEqual(pw.run(gh, now, sleep=lambda s: None)[:2], ("UNKNOWN", 2))

    def test_require_armed_missing_file_is_unknown(self):
        self.assertEqual(go(None, None, require_armed=True)[:2], ("UNKNOWN", 2))

    def test_bad_side_not_hidden_by_cooldown(self):            # 검토 개선 1
        now = T0
        gh = fake({"a1_watch": 900, "micro_watch": "err"}, now)
        self.assertEqual(pw.run(gh, now, sleep=lambda s: None)[:2], ("UNKNOWN", 2))

    def test_gh_api_classification(self):
        from unittest import mock
        import subprocess

        def cp(rc, out="", err=""):
            return subprocess.CompletedProcess([], rc, out, err)
        cases = [(cp(0, "[]"), "ok"), (cp(1, "", "gh: Not Found (HTTP 404)"), "absent"),
                 (cp(1, "", "gh: Bad Gateway (HTTP 502) req 7A04:404B"), "error"), (cp(0, "x{"), "error")]
        for res, want in cases:
            with mock.patch("subprocess.run", return_value=res):
                self.assertEqual(pw.gh_api("x")[0], want)
        for exc in (subprocess.TimeoutExpired("gh", 60), FileNotFoundError()):
            with mock.patch("subprocess.run", side_effect=exc):
                self.assertEqual(pw.gh_api("x")[0], "error")

    def test_bad_args_exit_2(self):
        self.assertEqual(pw.main(["--repeat-min", "0"]), 2)
        self.assertEqual(pw.main(["--stale-min", "100", "--one-stale-min", "50"]), 2)

    def test_retry_sleeps_backoff(self):
        waits = []
        gh = lambda p: ("error", None)
        pw.last_commit_time(gh, "x", sleep=waits.append)
        self.assertEqual(waits, [1, 2])


class Message(unittest.TestCase):
    def test_message_has_no_secret_fields(self):
        v, c, sides, s = go(100, 130)
        m = pw.message(v, sides, s)
        self.assertIn("ALERT_BOTH", m)
        self.assertNotIn("token", m.lower())

    def test_default_files_are_status_paths_only(self):
        self.assertTrue(all(p.startswith("status/") for p in pw.DEFAULT_FILES.values()))


if __name__ == "__main__":
    unittest.main()
