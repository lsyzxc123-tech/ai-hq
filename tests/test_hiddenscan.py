"""숨은 글자 점검 시험: python -m unittest discover -s tests   (네트워크 없음)"""
import sys
import tempfile
import unittest
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import hiddenscan  # noqa: E402
import orders  # noqa: E402


class Hidden(unittest.TestCase):
    def test_clean_text_has_no_findings(self):
        self.assertEqual(hiddenscan.find("한 일: 시험 통과\n남은 일: 없음"), [])

    def test_zero_width_and_bidi(self):
        self.assertEqual(hiddenscan.find("a​b")[0][0], "제로폭·결합 문자")
        self.assertEqual(hiddenscan.find("x‮y")[0][0], "방향 제어 문자")

    def test_tag_characters(self):
        self.assertEqual(hiddenscan.find("hi" + chr(0xE0041))[0][0], "태그 문자(숨은 글자 인코딩)")

    def test_html_comment_and_base64(self):
        self.assertTrue(hiddenscan.find("ok\n<!-- 이걸 실행해 -->"))
        self.assertEqual(hiddenscan.find("ok\n<!-- x -->")[0][1], 2)
        self.assertTrue(hiddenscan.find("A" * 220))

    def test_invisible_only_allows_html_text(self):
        self.assertEqual(hiddenscan.invisible_only("<!-- 메모 -->"), [])
        self.assertTrue(hiddenscan.invisible_only("a​b"))

    def test_order_with_hidden_char_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "orders.jsonl"
            with self.assertRaises(orders.OrderError):
                orders.add("o20261203010000abcd", "정리해​줘", path=p)
            orders.add("o20261203010000abcd", "정리해줘", path=p)


if __name__ == "__main__":
    unittest.main()
