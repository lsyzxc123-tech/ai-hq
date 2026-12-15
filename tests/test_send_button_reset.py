"""지시 보내기 버튼: 한 번 보낸 뒤에도 다시 눌려야 한다 (12-15 결함: idle 이 done 클래스를 안 지워 pointer-events:none 이 남음).
python -m unittest tests.test_send_button_reset"""
import re
import unittest
from pathlib import Path

PAGE = (Path(__file__).resolve().parent.parent / "dashboard" / "page.html").read_text(encoding="utf-8")


class SendButtonReset(unittest.TestCase):
    def test_idle_clears_done_class(self):
        m = re.search(r"const idle = \(b, label\) => \{(.*?)\};", PAGE)
        self.assertIsNotNone(m)
        self.assertIn("classList.remove('busy', 'done')", m.group(1))
        self.assertIn(".hq-btn.done{pointer-events:none}", PAGE)  # done 이 남으면 눌리지 않는 이유

    def test_finished_orders_hidden_after_one_day(self):
        self.assertIn("const CUT = Date.now() - 24 * 3600e3;", PAGE)
        self.assertNotIn("3 * 24 * 3600e3", PAGE)


if __name__ == "__main__":
    unittest.main()
