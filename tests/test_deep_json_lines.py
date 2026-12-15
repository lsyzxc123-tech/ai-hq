"""깊게 중첩된 JSON 줄(RecursionError) 한 줄이 읽기 전체를 멈추지 않는지 시험. 합성 자료만.
fail-closed 가 필요한 곳(원장 사슬·승인 서명·승인 원장 게이트)은 '완화'가 아니라 '깨진 줄과 같은 취급'인지 본다.
python -m unittest tests.test_deep_json_lines"""
import base64
import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import cost_rollup  # noqa: E402
import gates  # noqa: E402
import ledger  # noqa: E402
import ledgergate  # noqa: E402
import orders  # noqa: E402
import reports  # noqa: E402

DEEP = "[" * 100000 + "]" * 100000


class Deep(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_orders_read_skips_only_that_line(self):
        f = self.d / "o.jsonl"
        f.write_text(DEEP + "\n" + json.dumps({"id": "x"}) + "\n", encoding="utf-8")
        with mock.patch("sys.stderr"):
            self.assertEqual(orders.read(f), [{"id": "x"}])

    def test_ledger_parse_treats_it_as_broken_line_and_chain_stays_broken(self):
        rows = ledger._parse(DEEP + "\n" + json.dumps({"seq": 2}) + "\n")
        self.assertEqual(rows[0], {"_bad": 1})  # 깨진 줄로 표시 (건너뛰기 아님)
        ok, _, _, bad = ledger._verify_rows(rows)
        self.assertFalse(ok)  # 사슬 검증은 여전히 실패 (완화 0)
        self.assertEqual(bad, 1)

    def test_reports_seen_skips_it(self):
        f = self.d / "s.jsonl"
        f.write_text(DEEP + "\n" + json.dumps({"repo": "r", "path": "p"}) + "\n", encoding="utf-8")
        self.assertEqual(list(reports.seen(f)), [("r", "p")])

    def test_cost_console_skips_it(self):
        (self.d / "cost").mkdir()
        (self.d / "cost" / "console_manual.jsonl").write_text(DEEP + "\n" + json.dumps({"spend_usd": 1}) + "\n", encoding="utf-8")
        self.assertEqual(len(cost_rollup.read_console(self.d)), 1)

    def test_ledgergate_fails_closed_to_none(self):
        f = self.d / "d.jsonl"
        f.write_text(json.dumps({"id": "ok"}) + "\n" + DEEP + "\n", encoding="utf-8")
        self.assertIsNone(ledgergate.read_decisions(f))  # 깨진 줄과 같이 '원장을 믿을 수 없음'

    def test_gates_counts_it_as_unverified_line(self):
        try:
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
            from cryptography.hazmat.primitives import serialization
        except ImportError:
            self.skipTest("cryptography 없음")
        raw = Ed25519PrivateKey.generate().public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        kp = self.d / "approver.pub"
        kp.write_text(base64.b64encode(raw).decode() + "\nref cmsg_" + "a" * 30 + "\n", encoding="ascii")
        led = self.d / "approvals.jsonl"
        led.write_text(DEEP + "\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"HQ_APPROVER_FP": hashlib.sha256(raw).hexdigest()[:16]}):
            good, bad = gates._ledger(kp, led)
        self.assertEqual((good, bad), ([], 1))


if __name__ == "__main__":
    unittest.main()
