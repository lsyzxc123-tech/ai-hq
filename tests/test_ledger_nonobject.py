"""원장 파서: 객체가 아닌 JSON 값 시험 (GPT 12-15 SYS-02). 네트워크·운영 보관함 없음."""
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "dashboard"))
import ledger  # noqa: E402


class LedgerNonObject(unittest.TestCase):
    """GPT 12-15 SYS-02: 원장에 객체가 아닌 JSON 값이 있으면 예외가 아니라 '깨진 줄'로 막는다 (fail closed, 원본 바이트 불변)."""
    def test_non_object_json_is_bad_line(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "ledger.jsonl"
            for txt in ("[]", "1", "null", '"s"', "true", "{broken"):
                p.write_text(txt + "\n", encoding="utf-8")
                before = p.read_bytes()
                ok, n, _, bad = ledger.verify(p)
                self.assertEqual((ok, bad), (False, 1), txt)
                self.assertEqual(p.read_bytes(), before)
            p.write_bytes(b"\xff\xfe\n")
            self.assertEqual(ledger.verify(p)[0], False)

    def test_bad_ledger_blocks_check(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "ledger.jsonl"
            p.write_text("[]\n", encoding="utf-8")
            ok, why = ledger.check_at("t", "ai-hq#1", "a" * 40, datetime(2026, 12, 14, tzinfo=timezone.utc), path=p)
            self.assertFalse(ok)
            self.assertIn("막음", why)


if __name__ == "__main__":
    unittest.main()
