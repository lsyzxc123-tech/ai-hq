"""머지 전 승인 원장 검사 시험 (네트워크 없음)"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "dashboard"))
import ledgergate as expiry  # noqa: E402


class LedgerGate(unittest.TestCase):
    H = "54b3617" + "0" * 33

    def line(self, subject="ai-hq #228 54b3617", **kw):
        d = {"id": "D-1", "source_msg": "cmsg_x", "actor": "사용자(이성윤)", "subject": subject, "source_doc": "", "scope": "", "ruling": "머지 승인"}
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

    def test_malformed_repo_or_number_blocks_with_reason_even_if_ledger_has_line(self):
        rows = [self.line()]
        for repo, num in (("../x", "228"), ("ai hq", "228"), ("", "228"), ("ai-hq", "22x"), ("ai-hq", ""), ("ai-hq", "-1")):
            ok, msg = expiry.ledger_gate(repo, num, self.H, "A", rows)
            self.assertFalse(ok, (repo, num))
            self.assertEqual(msg, "막음: 저장소·PR 번호 형식 오류")      # 이유 문장도 고정(다른 막음 사유와 구분)

    def test_short_or_missing_head_blocks_with_reason(self):
        for head in (None, "", "54b3617", "g" * 40):
            ok, msg = expiry.ledger_gate("ai-hq", "228", head, "A", [self.line()])
            self.assertFalse(ok, head); self.assertEqual(msg, "막음: 머지할 head SHA(40자리)가 없음")

    def test_messages_name_pr_and_seven_char_head(self):
        ok, msg = self.gate([self.line()])
        self.assertTrue(ok); self.assertIn("ai-hq#228 · 54b3617 승인 줄 있음", msg); self.assertIn("D-1", msg)
        ok, msg = self.gate([], head="1234567" + "0" * 33)
        self.assertFalse(ok); self.assertIn("ai-hq#228 · head 1234567 승인 줄 없음", msg); self.assertNotIn("12345670", msg)
        ok, msg = self.gate([], grade="Z")
        self.assertFalse(ok); self.assertIn("등급 Z 을 모름", msg)

    def test_bc_pass_unknown_grade_blocks(self):
        self.assertTrue(self.gate([], grade="B")[0])
        self.assertTrue(self.gate([], grade="c")[0])
        self.assertFalse(self.gate([], grade="")[0])
        self.assertFalse(self.gate([], grade="Z")[0])

    def test_deny_rulings_block(self):
        for w in ("거절", "보류", "철회", "승인 취소", "미승인", "승인 대기", "승인 필요", "승인 아님", "승인 전에"):
            self.assertFalse(self.gate([self.line(ruling="머지 " + w)])[0], w)
        self.assertFalse(self.gate([self.line(ruling="")])[0])

    def test_corrected_line_blocks(self):
        rows = [self.line(), self.line(id="D-2", subject="정정", correction_of="D-1")]
        self.assertFalse(self.gate(rows)[0])
        rows = [self.line(id="D-2", correction_of="D-0")]
        self.assertFalse(self.gate(rows)[0])
        rows = [self.line(), self.line(id="D-2", subject="정정", correction_of=["D-1"])]
        self.assertFalse(self.gate(rows)[0])

    def test_non_user_or_bad_msg_blocks(self):
        self.assertFalse(self.gate([self.line(actor="Claude")])[0])
        self.assertFalse(self.gate([self.line(source_msg="x")])[0])

    def test_short_head_blocks(self):
        self.assertFalse(self.gate([self.line()], head="54b3617")[0])


if __name__ == "__main__":
    unittest.main()
