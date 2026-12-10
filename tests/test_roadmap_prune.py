"""sync.prune_dates — 일정 표 자동 정리 (날짜 지난 줄은 지우지 않음, PR 끝난 줄은 일정 이력으로)."""
import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dashboard"))
import roadmap  # noqa: E402
import sync  # noqa: E402

TEXT = """## 일정
| 날짜 | 프로젝트 | 일 | 누가 | 상태 |
|---|---|---|---|---|
| 지금 | A | 할 일 | 너 | |
| 12-03 07:00 | A | 지난 자동 | 자동 | |
| 11-28 | A | 지난 사용자 | 너 | |
| 12-09 | A | 내일 자동 | 자동 | |
| 12-07 ~ 12-18 | A | 기간 중 | 자동 | |
| 지금 | A | PR 끝남 @x#1 | 너 | |
| 지금 | A | PR 열림 @x#2 | 너 | |
| 지금 | A | PR 닫힘 @x#3 | 너 | |

## 지표
| 항목 | 값 |
"""


class Prune(unittest.TestCase):
    def run_prune(self, text=TEXT):
        states = {("x", "1"): "merged", ("x", "2"): "open", ("x", "3"): "closed"}
        orig, sync.pr_state = sync.pr_state, lambda r, n, c: states.get((r, n))
        try:
            log = []
            return sync.prune_dates(text, log, date(2026, 12, 8)), log
        finally:
            sync.pr_state = orig

    def test_past_rows_are_kept_not_deleted(self):
        out, log = self.run_prune()
        for keep in ("할 일", "지난 자동", "지난 사용자", "내일 자동", "기간 중", "PR 열림"):
            self.assertIn(keep, out.split("## 일정 이력")[0])
        self.assertIn("## 지표", out)
        self.assertTrue(any("기한 초과" in x and "지난 자동" in x for x in log))
        self.assertTrue(any("기한 초과" in x and "지난 사용자" in x for x in log))

    def test_ended_pr_rows_move_to_history_with_evidence(self):
        out, _ = self.run_prune()
        top, hist = out.split("## 일정 이력")
        self.assertNotIn("PR 끝남", top)
        self.assertNotIn("PR 닫힘", top)
        rows = roadmap.history("## 일정 이력" + hist)
        by = {r["what"]: r for r in rows}
        self.assertEqual(by["PR 끝남"]["state"], "완료")
        self.assertIn("x#1", by["PR 끝남"]["evidence"])
        self.assertEqual(by["PR 닫힘"]["state"], "닫힘")  # 머지 없이 닫힘은 완료가 아님

    def test_unreadable_github_keeps_row(self):
        orig, sync.pr_state = sync.pr_state, lambda r, n, c: None
        try:
            out = sync.prune_dates(TEXT, [], date(2026, 12, 8))
        finally:
            sync.pr_state = orig
        self.assertIn("PR 끝남", out)
        self.assertNotIn("일정 이력", out)

    def test_last_date(self):
        t = date(2026, 12, 8)
        self.assertEqual(sync.last_date("12-07 ~ 12-18", t), date(2026, 12, 18))
        self.assertEqual(sync.last_date("2027-02-13 ~", t), date(2027, 2, 13))
        self.assertIsNone(sync.last_date("지금", t))


if __name__ == "__main__":
    unittest.main()
