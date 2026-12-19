"""야간 06 수정 후보 시험 (합성): GitHub 예약이 회차를 건너뛰어도 동시 다운 경보가 주기마다 한 번은 나간다.
상태 파일 없는 쿨다운 창(간격×2)만 쓰면, 실제처럼 하루 1회 안팎·불규칙하게 뜨는 회차가 창 밖에 떨어질 때 계속 QUIET.
--prev-run(바로 앞 실행 시각, GitHub 실행 기록)을 주면 '앞 회차가 이번 주기 경보를 낼 수 없었으면' 이번 회차가 낸다.
"""
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "prototype" / "pair_watch"))
import pair_watch as pw  # noqa: E402

DOWN = datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc)


def gh(path):
    if "/commits" not in path:
        return "ok", {}
    return "ok", [{"commit": {"committer": {"date": DOWN.strftime("%Y-%m-%dT%H:%M:%SZ")}}}]


def at(minutes, prev=None):
    now = DOWN + timedelta(minutes=minutes)
    p = None if prev is None else DOWN + timedelta(minutes=prev)
    return pw.run(gh, now, sleep=lambda s: None, prev_run=p)[:2]


class PrevRun(unittest.TestCase):
    def test_a_run_outside_the_window_alerts_when_the_previous_run_was_before_the_due_point(self):
        # 다운 뒤 첫 회차가 14시간 뒤(창 90~810분 밖): 예전엔 QUIET
        self.assertEqual(at(840), ("ALERT_BOTH_QUIET", 0))
        self.assertEqual(at(840, prev=-600), ("ALERT_BOTH", 1))           # 앞 회차는 다운 전 → 이번이 첫 경보

    def test_no_repeat_inside_the_same_cycle_once_a_run_after_the_due_point_existed(self):
        self.assertEqual(at(1200, prev=840), ("ALERT_BOTH_QUIET", 0))     # 840분 회차가 이미 경보 낼 수 있었음

    def test_next_cycle_alerts_again(self):
        self.assertEqual(at(90 + 1440 + 900, prev=1200), ("ALERT_BOTH", 1))  # 24시간 주기가 넘어감, 앞 회차는 그 전

    def test_without_prev_run_the_old_window_rule_is_unchanged(self):
        self.assertEqual(at(300), ("ALERT_BOTH", 1))
        self.assertEqual(at(840), ("ALERT_BOTH_QUIET", 0))

    def test_alive_or_short_silence_is_never_loud(self):
        self.assertEqual(at(60, prev=-600)[1], 0)


if __name__ == "__main__":
    unittest.main()
