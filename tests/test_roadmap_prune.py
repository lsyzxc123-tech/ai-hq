"""sync.prune_dates — 일정 표에서 낡은 줄 자동 정리."""
import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dashboard"))
import sync  # noqa: E402

TEXT = """## 일정
| 날짜 | 프로젝트 | 일 | 누가 |
|---|---|---|---|
| 지금 | A | 할 일 | 너 |
| 12-03 07:00 | A | 지난 자동 | 자동 |
| 11-28 | A | 지난 사용자 | 너 |
| 12-09 | A | 내일 자동 | 자동 |
| 12-07 ~ 12-18 | A | 기간 중 | 자동 |
| 지금 | A | PR 끝남 @x#1 | 너 |
| 지금 | A | PR 열림 @x#2 | 너 |

## 지표
| 항목 | 값 |
"""


class Prune(unittest.TestCase):
    def run_prune(self):
        states = {("x", "1"): "merged", ("x", "2"): "open"}
        orig, sync.pr_state = sync.pr_state, lambda r, n, c: states.get((r, n))
        try:
            log = []
            return sync.prune_dates(TEXT, log, date(2026, 12, 8)), log
        finally:
            sync.pr_state = orig

    def test_prune(self):
        out, log = self.run_prune()
        self.assertNotIn("지난 자동", out)
        self.assertNotIn("PR 끝남", out)
        for keep in ("할 일", "지난 사용자", "내일 자동", "기간 중", "PR 열림", "## 지표"):
            self.assertIn(keep, out)
        self.assertTrue(any("확인 필요" in x and "지난 사용자" in x for x in log))

    def test_last_date(self):
        t = date(2026, 12, 8)
        self.assertEqual(sync.last_date("12-07 ~ 12-18", t), date(2026, 12, 18))
        self.assertEqual(sync.last_date("2027-02-13 ~", t), date(2027, 2, 13))
        self.assertIsNone(sync.last_date("지금", t))


if __name__ == "__main__":
    unittest.main()
