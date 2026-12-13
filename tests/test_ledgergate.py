"""머지 전 승인 원장 검사 시험 (네트워크 없음)"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "dashboard"))
import ledgergate as expiry  # noqa: E402


class LedgerGate(unittest.TestCase):
    H = "54b3617" + "0" * 33

    def line(self, subject="ai-hq #228 54b3617", **kw):
        d = {"id": "D-1", "source_msg": "cmsg_x", "actor": "사용자", "subject": subject, "source_doc": "", "scope": "", "ruling": ""}
        d.update(kw)
        return d

    def gate(self, rows, grade="A", head=None, number="228"):
        return expiry.ledger_gate("ai-hq", number, head or self.H, grade, rows)

    def test_pass_with_line(self):
        self.assertTrue(self.gate([self.line()])[0])

    def test_missing_line_blocks(self):
        self.assertFalse(self.gate([])[0])

    def test_other_pr_number_blocks(self):
        self.assertFalse(self.gate([self.line()], number="22")[0])
        self.assertFalse(self.gate([self.line("ai-hq #2280 54b3617")], number="228")[0])

    def test_other_head_blocks(self):
        self.assertFalse(self.gate([self.line()], head="1" * 40)[0])

    def test_line_without_source_blocks(self):
        self.assertFalse(self.gate([self.line(source_msg="")])[0])
        self.assertFalse(self.gate([self.line(actor="")])[0])

    def test_unreadable_ledger_blocks(self):
        orig = expiry.read_decisions
        expiry.read_decisions = lambda path=None: None
        try:
            self.assertFalse(expiry.ledger_gate("ai-hq", "228", self.H, "S", None)[0])
        finally:
            expiry.read_decisions = orig

    def test_bc_pass_unknown_grade_blocks(self):
        self.assertTrue(self.gate([], grade="B")[0])
        self.assertTrue(self.gate([], grade="c")[0])
        self.assertFalse(self.gate([], grade="")[0])
        self.assertFalse(self.gate([], grade="Z")[0])

    def test_short_head_blocks(self):
        self.assertFalse(self.gate([self.line()], head="54b3617")[0])


if __name__ == "__main__":
    unittest.main()
