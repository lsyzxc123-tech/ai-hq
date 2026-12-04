"""월 청구 대조 시험 (가짜 응답만 — 실제 금액·키 없음)."""
import io
import json
import sys
import unittest
from datetime import date
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import billing_check as B  # noqa: E402

CFG = {"tolerance_ratio": 0.2, "min_abs_usd": 0.5}


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class BillingTest(unittest.TestCase):
    def test_month_helpers(self):
        self.assertEqual(B.previous_month(date(2027, 1, 2)), "2026-12")
        self.assertEqual(B.month_range("2026-12"), (date(2026, 12, 1), date(2027, 1, 1)))

    def test_pagination_and_cents(self):
        pages = [{"data": [{"results": [{"amount": "150.5"}, {"amount": "49.5"}]}], "has_more": True, "next_page": "p2"},
                 {"data": [{"results": [{"amount": "300"}]}], "has_more": False}]
        seen = []

        def opener(req, timeout=0):
            seen.append(req.full_url)
            self.assertEqual(req.get_method(), "GET")
            return Resp(json.dumps(pages[len(seen) - 1]).encode())

        self.assertAlmostEqual(B.fetch_billed("2026-12", "k", opener), 5.0)
        self.assertIn("page=p2", seen[1])

    def test_judge(self):
        self.assertEqual(B.judge(10, 10.5, CFG)[0], "정상")
        self.assertEqual(B.judge(10, 20, CFG)[0], "차이 있음")
        self.assertEqual(B.judge(20, 10, CFG)[0], "차이 있음")
        self.assertEqual(B.judge(0.1, 0.4, CFG)[0], "정상")

    def test_no_key_prints_no_amount(self):
        import contextlib
        import os
        os.environ.pop("ANTHROPIC_ADMIN_KEY", None)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            B.main(["--inbox", "/nonexistent"])
        self.assertIn("못 읽음", out.getvalue())

    def test_only_get_calls_in_source(self):
        src = (HQ / "dashboard" / "billing_check.py").read_text(encoding="utf-8")
        for bad in ("POST", "DELETE", "PUT", "PATCH"):
            self.assertNotIn(f'method="{bad}"', src)


if __name__ == "__main__":
    unittest.main()
