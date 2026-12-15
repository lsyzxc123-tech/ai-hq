"""todos_check(낡은 '내가 할 일' 줄 찾기) 시험. gh 호출은 가짜로 바꿈.
python -m unittest tests.test_todos_check"""
import sys
import unittest
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import todos_check as tc  # noqa: E402

T = """| 날짜 | 할 일 | 저장소 | 근거 |
|---|---|---|---|
| 날짜 없음 | v2 PR #1 승인 여부 | momentum-bot | https://github.com/lsyzxc123-tech/momentum-bot/pull/1 |
| 지금 | #5 승인 여부 | ai-hq | https://github.com/lsyzxc123-tech/ai-hq/pull/5 |
| 지금 | 서명 키 만들기 | ai-hq | https://github.com/lsyzxc123-tech/ai-hq/settings/variables/actions |
| 지금 | #7 와 #8 둘 다 | ai-hq | |
"""
STATE = {("momentum-bot", 1): ("closed", True), ("ai-hq", 5): ("open", False), ("ai-hq", 7): ("closed", False), ("ai-hq", 8): ("open", False)}


class Check(unittest.TestCase):
    def test_header_not_swallowed_by_date_column_text(self):
        self.assertEqual(len(tc.rows(T)), 4)  # '날짜 없음' 줄을 머리로 착각해 빼면 안 됨

    def test_only_finished_pr_row_is_flagged(self):
        out = tc.stale(T, state=lambda r, n: STATE[(r, n)])
        self.assertEqual([(o[1], o[2], o[3]) for o in out], [("momentum-bot", 1, "머지됨")])

    def test_unreadable_state_is_not_called_stale(self):
        self.assertEqual(tc.stale(T, state=lambda r, n: None), [])

    def test_row_without_pr_ref_is_ignored(self):
        self.assertEqual(tc.refs(("지금", "서명 키 만들기", "ai-hq", "https://github.com/lsyzxc123-tech/ai-hq/settings/variables/actions")), [])


if __name__ == "__main__":
    unittest.main()
