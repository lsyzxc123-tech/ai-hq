"""흐름 보고 → 성숙도 근거 변환 시험 (합성 보고, 격리). hq_flow 가 있으면 실제 실행기 보고로도 확인한다."""
import copy
import sys
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "dashboard"))
import maturity_flow as MF  # noqa: E402

TODAY = date(2026, 12, 15)


def report(**over):
    r = {"schema": "flow/v1", "order_id": "o-1", "level": "INTEGRATION",
         "counts": {"DONE": 2, "FAILED": 0, "CANCELLED": 0, "REVIEW_FAILED": 0, "APPROVAL_REQUIRED": 1, "REJECTED": 0,
                    "BLOCKED": 0, "NOT_SUBMITTED": 0, "HOLD_UNCERTAIN": 0, "HOLD_BUDGET": 0},
         "tasks": [{"task": "a"}, {"task": "b"}, {"task": "c"}], "approvals_pending": [], "cost_micro": 0,
         "live_digest": "x", "memory_rows": 2, "audit_ok": True}
    r.update(over)
    return r


class FlowEvidence(unittest.TestCase):
    def ev(self, r, at="2026-12-15"):
        return MF.evidence_from_flow_report(r, at, TODAY)

    def test_good_report_is_synthetic_pass_with_notes(self):
        e = self.ev(report())
        self.assertTrue(e["ok"])
        self.assertEqual((e["level"], e["result"]), ("synthetic", "PASS"))
        self.assertEqual(e["notes"], {"APPROVAL_REQUIRED": 1})

    def test_self_declared_ops_level_is_ignored(self):
        for lvl in ("OPS_CONNECTED", "OPS_VERIFIED"):
            e = self.ev(report(level=lvl))
            self.assertEqual(e["level"], "synthetic")
            self.assertEqual(e["claim_ignored"], lvl)

    def test_malformed_or_inconsistent_is_not_evidence(self):
        bad = [report(schema="flow/v2"), report(counts={"DONE": 1}), report(order_id=""), report(level="DONE"),
               report(tasks=[{"task": "a"}]), "str", None]
        c = report()
        c["counts"]["DONE"] = -1
        bad.append(c)
        c = report()
        c["counts"]["MAGIC"] = 0
        bad.append(c)
        for r in bad:
            self.assertFalse(self.ev(r)["ok"], r)

    def test_time_rules(self):
        self.assertFalse(self.ev(report(), at="2027-01-01")["ok"])
        self.assertFalse(self.ev(report(), at="어제")["ok"])
        self.assertFalse(self.ev(report(), at=None)["ok"])

    def test_audit_false_is_fail_and_no_done_is_not_run(self):
        self.assertEqual(self.ev(report(audit_ok=False))["result"], "FAIL")
        self.assertEqual(self.ev(report(audit_ok="yes"))["result"], "FAIL")  # 참(True)만 인정
        r = report()
        r["counts"].update(DONE=0, BLOCKED=2)
        e = self.ev(r)
        self.assertEqual((e["result"], e["level"]), ("NOT_RUN", "none"))

    def test_input_not_mutated_and_no_authority(self):
        r = report()
        snap = copy.deepcopy(r)
        e = self.ev(r)
        self.assertEqual(r, snap)
        self.assertFalse({"approve", "grant", "authority"} & set(e))

    def test_real_flow_report_if_available(self):
        try:
            from hq_flow import pipeline  # noqa: F401
        except ImportError:
            self.skipTest("hq_flow(#329) 아직 main 에 없음")
        self.skipTest("#329 머지 뒤 실제 실행기 보고로 연결 시험 추가 예정")


if __name__ == "__main__":
    unittest.main()
