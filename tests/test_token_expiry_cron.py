"""cron-dispatch 토큰 만료일이 명부에 있고, 만료 30일 전부터 대시보드 '할 일' 에 뜨는지 고정 (읽기 전용, 네트워크 없음).

알림(alerts.py TOKEN_DAYS)은 A2 고정 파일이라 이 시험은 바꾸지 않고 현재 값만 확인한다: python -m unittest tests.test_token_expiry_cron
"""
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))
import alerts  # noqa: E402
import build  # noqa: E402
import registry  # noqa: E402

EXPIRES = "2027-03-16"


def _fake_now(y, m, d):
    class FakeDT(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(y, m, d, 12, 0, tzinfo=tz or timezone.utc)
    return FakeDT


class CronDispatchExpiry(unittest.TestCase):
    def test_in_registry_with_date(self):
        t = [x for x in registry.tokens(registry.load()) if x["name"] == "cron-dispatch"]
        self.assertEqual(len(t), 1)
        self.assertEqual(t[0]["expires"], EXPIRES)

    def _rows(self, y, m, d):
        with mock.patch.object(build, "datetime", _fake_now(y, m, d)):
            return [r for r in build.todos([]) if "cron-dispatch" in r["task"]]

    def test_todo_row_appears_30_days_before(self):
        self.assertEqual(self._rows(2027, 2, 13), [])          # 31일 전: 아직 없음
        self.assertEqual(len(self._rows(2027, 2, 14)), 1)       # 30일 전: 뜸
        self.assertEqual(len(self._rows(2027, 3, 16)), 1)       # 당일
        self.assertEqual(len(self._rows(2027, 3, 20)), 1)       # 지난 뒤에도 계속

    def test_chat_alert_threshold_documented(self):
        # 채팅 경보는 지금 14일 전부터. 30일로 앞당기려면 alerts.py(A2 고정) 수정이 필요 → A2 판정 뒤 별도 PR
        self.assertEqual(alerts.TOKEN_DAYS, 14)
        tok = {"name": "cron-dispatch", "secret_in": "ai-hq", "expires": EXPIRES}
        today = datetime(2027, 3, 1).date()
        out = alerts.find({"tokens": [{**tok, "left": 15}]}, today)
        self.assertFalse(any("cron-dispatch" in line for _, line in out))
        out = alerts.find({"tokens": [{**tok, "left": 14}]}, today)
        self.assertTrue(any("cron-dispatch" in line for _, line in out))


if __name__ == "__main__":
    unittest.main()
