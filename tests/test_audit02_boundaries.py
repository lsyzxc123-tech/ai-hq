"""GPT 12-15 후속 감사 2 (SYS-05·07) 경계 시험. 네트워크·실제 dispatch 없음(모두 mock).
python -m unittest tests.test_audit02_boundaries"""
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


class ReportsListing(unittest.TestCase):
    """SYS-05: 조회 실패·접근 상실이 '보고서 없음'(빈 목록)으로 바뀌지 않는다."""
    class P:
        def __init__(self, rc, out, err=""):
            self.returncode, self.stdout, self.stderr = rc, out, err

    def run_list(self, *results):
        it = iter(results)
        with mock.patch.object(reports.subprocess, "run", side_effect=lambda *a, **k: next(it)):
            return reports.list_reports("zz-no-local-repo")

    NF = P(1, '{"message":"Not Found"}', "gh: Not Found (HTTP 404)")

    def test_404_with_readable_repo_is_empty(self):
        self.assertEqual(self.run_list(self.NF, self.P(0, json.dumps({"name": "zz-no-local-repo"}))), [])

    def test_404_with_lost_repo_is_unknown(self):
        self.assertIsNone(self.run_list(self.NF, self.NF))

    def test_forbidden_and_rate_limit_unknown(self):
        self.assertIsNone(self.run_list(self.P(1, "{}", "gh: Forbidden (HTTP 403)")))
        self.assertIsNone(self.run_list(self.P(1, "{}", "gh: rate limit (HTTP 429)")))

    def test_non_list_and_bad_items_unknown(self):
        self.assertIsNone(self.run_list(self.P(0, '{"message":"Bad credentials"}')))
        self.assertIsNone(self.run_list(self.P(0, '["a","b"]')))
        self.assertIsNone(self.run_list(self.P(0, json.dumps([{"type": "file", "name": "2026-12-14-x.md", "path": 5, "sha": "a"}]))))

    def test_normal(self):
        self.assertEqual(self.run_list(self.P(0, "[]")), [])
        ok = [{"type": "file", "name": "2026-12-14-x.md", "path": "reports/2026-12-14-x.md", "sha": "a" * 40},
              {"type": "dir", "name": "decisions", "path": "reports/decisions", "sha": "b" * 40}]
        self.assertEqual(self.run_list(self.P(0, json.dumps(ok))), [("reports/2026-12-14-x.md", "a" * 40)])


class DecideBoundaries(unittest.TestCase):
    """SYS-07: 음수·bool·미래 시각·이상한 unreadable 은 '처리할 것 없음' 이 못 된다."""
    NOW = D(14, 12, 0)
    RUN = {"status": "completed", "conclusion": "success", "updated_at": "2026-12-14T11:50:00Z"}

    def flag(self, **k):
        return {"orders": 0, "reports": 0, "decisions": 0, "unreadable": [], "ledger": "OK", **k}

    def test_clean_flag_still_ends(self):
        self.assertEqual(precheck.decide(self.flag(), self.RUN, self.NOW), (True, "처리할 것 없음"))

    def test_counters(self):
        for bad in ({"orders": 1, "reports": -1}, {"orders": True}, {"reports": False}, {"decisions": -1}, {"orders": 1.0}, {"orders": None}):
            ok, line = precheck.decide(self.flag(**bad), self.RUN, self.NOW)
            self.assertFalse(ok, bad)
        self.assertEqual(precheck.decide(self.flag(orders=2), self.RUN, self.NOW)[0], False)  # 할 일 있음

    def test_future_run_time(self):
        self.assertFalse(precheck.decide(self.flag(), {**self.RUN, "updated_at": "2027-01-01T00:00:00Z"}, self.NOW)[0])
        self.assertTrue(precheck.decide(self.flag(), {**self.RUN, "updated_at": "2026-12-14T12:03:00Z"}, self.NOW)[0])  # 5분 이내 시계 어긋남은 허용

    def test_unreadable_types(self):
        for bad in ("abc", 5, {"a": 1}, [1], None):
            self.assertFalse(precheck.decide(self.flag(unreadable=bad), self.RUN, self.NOW)[0], bad)
        self.assertFalse(precheck.decide(self.flag(unreadable=["x"]), self.RUN, self.NOW)[0])


if __name__ == "__main__":
    unittest.main()
