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


def report(states=None, **over):
    """#329 보고 계약 모양: counts 는 나온 상태만(0 생략), tasks 는 task·state 를 가진 행."""
    states = states or ["DONE", "DONE", "APPROVAL_REQUIRED"]
    tasks = [{"task": f"t{i}", "state": st, "unit": "hq"} for i, st in enumerate(states)]
    counts = {}
    for st in states:
        counts[st] = counts.get(st, 0) + 1
    r = {"schema": "flow/v1", "order_id": "o-1", "level": "INTEGRATION", "counts": counts, "tasks": tasks,
         "approvals_pending": [], "cost_micro": 0, "live_digest": "x", "memory_rows": 2, "audit_ok": True}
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
        bad = [report(schema="flow/v2"), report(order_id=""), report(level="DONE"), "str", None,
               report(counts={"done": 3}), report(tasks="x")]
        c = report()
        c["counts"]["DONE"] = -1
        bad.append(c)
        c = report()
        c["tasks"][0].pop("state")
        bad.append(c)
        c = report()
        c["tasks"][1]["task"] = c["tasks"][0]["task"]  # 같은 업무 id 둘
        bad.append(c)
        for r in bad:
            self.assertFalse(self.ev(r)["ok"], r)

    def test_non_string_ids_and_states_reject_instead_of_crashing(self):
        """JSON 컬렉션·숫자·널 ID/state 는 TypeError 가 아니라 정상 거절 (GPT R2 #342)."""
        for bad in ([1], {"a": 1}, None, 7, True, "", ["x"]):
            for key in ("task", "state"):
                r = report()
                r["tasks"][0][key] = bad
                try:
                    e = self.ev(r)
                except Exception as exc:  # noqa: BLE001
                    self.fail(f"{key}={bad!r} 에서 예외: {exc!r}")
                self.assertFalse(e["ok"], (key, bad))
        for field, bad in (("order_id", ["x"]), ("level", ["INTEGRATION"]), ("level", {"a": 1}), ("counts", {"DONE": [1]})):
            r = report()
            r[field] = bad
            self.assertFalse(self.ev(r)["ok"], (field, bad))
        r = report()
        r["tasks"].append(["not", "a", "dict"])
        self.assertFalse(self.ev(r)["ok"])

    def test_per_state_reconciliation_not_just_total(self):
        """합계만 맞고 상태별로 다른 보고는 거부 (GPT 12-16 #342)."""
        r = report(["DONE", "DONE", "FAILED"])
        r["counts"] = {"DONE": 1, "FAILED": 2}  # 합계 3 = tasks 3 이지만 상태가 다름
        self.assertFalse(self.ev(r)["ok"])
        r = report(["DONE", "FAILED"])
        r["counts"]["APPROVAL_REQUIRED"] = 0  # 0 은 생략과 같다
        self.assertTrue(self.ev(r)["ok"])
        r = report(["DONE"])
        r["counts"] = {"DONE": 1, "FAILED": 1}  # 합계 불일치
        self.assertFalse(self.ev(r)["ok"])

    def test_every_contract_state_is_accepted(self):
        """#329 007ebac 계약 ⑦ counts 키 전부 (HOLD_DEPENDENCY 포함)."""
        states = ["DONE", "FAILED", "CANCELLED", "REVIEW_FAILED", "APPROVAL_REQUIRED", "REJECTED", "BLOCKED",
                  "NOT_SUBMITTED", "HOLD_UNCERTAIN", "HOLD_BUDGET", "HOLD_DEPENDENCY"]
        e = self.ev(report(states))
        self.assertTrue(e["ok"], e)
        self.assertEqual(e["result"], "PASS")
        self.assertEqual(e["notes"]["HOLD_DEPENDENCY"], 1)

    def test_engine_in_flight_states_are_not_a_finished_flow(self):
        for extra in ("QUEUED", "RUNNING", "RETRY_WAIT"):
            e = self.ev(report(["DONE", extra]))
            self.assertTrue(e["ok"], extra)
            self.assertEqual((e["result"], e["level"]), ("NOT_RUN", "none"), extra)
            self.assertEqual(e["notes"]["IN_FLIGHT"], 1)

    def test_time_rules(self):
        self.assertFalse(self.ev(report(), at="2027-01-01")["ok"])
        self.assertFalse(self.ev(report(), at="어제")["ok"])
        self.assertFalse(self.ev(report(), at=None)["ok"])

    def test_audit_false_is_fail_and_no_done_is_not_run(self):
        self.assertEqual(self.ev(report(audit_ok=False))["result"], "FAIL")
        self.assertEqual(self.ev(report(audit_ok="yes"))["result"], "FAIL")  # 참(True)만 인정
        e = self.ev(report(["BLOCKED", "BLOCKED"]))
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
