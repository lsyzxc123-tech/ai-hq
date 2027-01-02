"""GPT 12-15 후속 감사 2 (SYS-04) 경계 시험. 네트워크·실제 dispatch 없음(모두 mock).
python -m unittest tests.test_kick_midnight"""
import json
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "dashboard"))
import precheck  # noqa: E402
import reports  # noqa: E402

UTC = timezone.utc
D = lambda d, h, m: datetime(2026, 12, d, h, m, tzinfo=UTC)  # 2026-12-14 = 월요일
DAYS = range(0, 5)


class KickDueMidnight(unittest.TestCase):
    """SYS-04: 23:47 예약(+유예 20분 = 다음 날 00:07)은 예전에는 어떤 시각에도 True 가 될 수 없었다."""
    def test_monday_slot(self):
        self.assertFalse(precheck.kick_due(D(14, 23, 40), None, "23:47", DAYS))  # 예약 전
        self.assertFalse(precheck.kick_due(D(14, 23, 59), None, "23:47", DAYS))  # 유예 안
        self.assertFalse(precheck.kick_due(D(15, 0, 6), None, "23:47", DAYS))     # 유예 안(00:07 전)
        self.assertTrue(precheck.kick_due(D(15, 0, 7), None, "23:47", DAYS))
        self.assertTrue(precheck.kick_due(D(15, 0, 13), None, "23:47", DAYS))

    def test_already_ran_is_not_kicked(self):
        self.assertFalse(precheck.kick_due(D(15, 0, 13), D(14, 23, 52), "23:47", DAYS))  # 정상 예약 실행이 있음
        self.assertTrue(precheck.kick_due(D(15, 0, 13), D(14, 22, 0), "23:47", DAYS))    # 그 전 실행은 이 회차 몫 아님

    def test_friday_into_saturday_and_weekend(self):
        self.assertTrue(precheck.kick_due(D(19, 0, 13), None, "23:47", DAYS))   # 금 23:47 몫을 토 00:13 에
        self.assertFalse(precheck.kick_due(D(20, 0, 13), None, "23:47", DAYS))  # 토 몫 없음(일 00:13)
        self.assertFalse(precheck.kick_due(D(21, 0, 13), None, "23:47", DAYS))  # 일 몫 없음(월 00:13)
        self.assertFalse(precheck.kick_due(D(19, 23, 59), None, "23:47", DAYS))  # 토 23:59 아님: 토 몫 없음

    def test_old_slots_not_kicked(self):
        self.assertFalse(precheck.kick_due(D(15, 2, 0), None, "23:47", DAYS))   # 02시 이후는 어제 몫도 포기
        self.assertFalse(precheck.kick_due(D(15, 9, 0), None, "23:47", DAYS))
        self.assertFalse(precheck.kick_due(D(15, 23, 0), None, "23:47", DAYS))  # 하루 지난 몫(월)은 화 23:00 에 안 깨움, 화 몫은 아직

    def test_same_day_slots_unchanged(self):
        self.assertTrue(precheck.kick_due(D(14, 13, 0), None, "12:37", DAYS))
        self.assertFalse(precheck.kick_due(D(14, 13, 0), D(14, 12, 40), "12:37", DAYS))
        self.assertFalse(precheck.kick_due(D(14, 12, 45), None, "12:37", DAYS))
        self.assertFalse(precheck.kick_due(D(14, 1, 0), None, "12:37", DAYS))  # 새벽엔 어제 몫 안 봄(자정을 안 넘는 예약)
        self.assertFalse(precheck.kick_due(D(20, 13, 0), None, "12:37", DAYS))  # 토요일




if __name__ == "__main__":
    unittest.main()
