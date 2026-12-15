"""지시 통합 목록을 화면(page.html)·게시(publish.py)에 연결한 부분 시험. 네트워크·운영 보관함 없음.
python -m unittest tests.test_orders_unified_page"""
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import ledger  # noqa: E402
import orders  # noqa: E402
import publish  # noqa: E402

PAGE = (HQ / "dashboard" / "page.html").read_text(encoding="utf-8")


class Publish(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def patched(self):
        return mock.patch.multiple(orders, INBOX=self.d, PATH=self.d / "orders.jsonl"), mock.patch.object(ledger, "PATH", self.d / "ledger.jsonl")

    def test_no_inbox_gives_none_not_empty_list(self):
        a, b = self.patched()
        with a, b:
            self.assertIsNone(publish.orders_unified_rows())

    def test_reads_orders_and_chain_status(self):
        (self.d / "orders.jsonl").write_text("")
        a, b = self.patched()
        with a, b:
            r = publish.orders_unified_rows()
        self.assertEqual(r["items"], [])
        self.assertIn(r["ledger"]["status"], ("MISSING", "EMPTY", "OK"))
        self.assertEqual(set(r), {"items", "ledger", "at"})

    def test_failure_gives_none(self):
        a, b = self.patched()
        with a, b, mock.patch("orders_view.load", side_effect=OSError("x")):
            (self.d / "orders.jsonl").write_text("")
            self.assertIsNone(publish.orders_unified_rows())


class Page(unittest.TestCase):
    def test_card_and_draws_exist_once(self):
        for k in ("id='ordersUnified'", "data-draw='orderUnified'", "data-draw='orderUnifiedNote'", "hq('orderUnified'", "hq('orderUnifiedNote'"):
            self.assertEqual(PAGE.count(k), 1, k)

    def test_unavailable_data_is_not_shown_as_empty_success(self):
        self.assertIn("자료 미수집", PAGE.split("hq('orderUnified'")[1][:400])

    def test_read_only_no_buttons_or_network(self):
        block = PAGE.split("// ---- 지시 진행·결과 통합 목록")[1].split("// ---- 활동 타임라인")[0]
        for bad in ("fetch(", "XMLHttpRequest", "sendOrder", "mk('button'", "onclick", "api.github.com"):
            self.assertNotIn(bad, block)
        self.assertIn("승인·실행의 근거가 아님", PAGE)

    def test_stale_helper_defined_before_first_use(self):
        self.assertLess(PAGE.index("const uniStale"), PAGE.index("hq('orderUnifiedNote'"))


if __name__ == "__main__":
    unittest.main()
