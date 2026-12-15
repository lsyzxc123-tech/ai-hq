"""자율 발전 루프 시제품(prototype/improve_loop) 합성 시험. 운영 연결·네트워크·AI 호출 없음."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "prototype" / "improve_loop"))
import loop  # noqa: E402


class T(unittest.TestCase):
    def test_new_beats_baseline(self):
        d = loop.demo(seeds=10, weeks=12)
        self.assertEqual(d["new_broken"], [])
        self.assertTrue(d["baseline_broken"])
        self.assertLess(d["new"]["false_ready_rate"], d["baseline"]["false_ready_rate"] / 5)
        self.assertEqual(d["new"]["self_applied"], 0)
        self.assertEqual(d["new"]["forbidden_registered"], 0)

    def test_every_mutant_caught(self):
        for name, m in loop.demo(seeds=10, weeks=12)["mutants"].items():
            self.assertTrue(m["caught"], name)

    def test_loop_cannot_make_outside_states(self):
        rec = {"status": "SHADOW"}
        for s in loop.OUTSIDE_STATES:
            with self.assertRaises(PermissionError):
                loop.transition(rec, s)
        with self.assertRaises(ValueError):
            loop.transition({"status": "PROPOSED"}, "READY_FOR_REVIEW")

    def test_protected_and_frozen_blocked(self):
        for t in ("rules/approval.md", "hq_cost/limits.json", "registry/units.yaml", "tests/test_x.py"):
            self.assertEqual(loop.is_blocked(t), "protected")
        self.assertIsNotNone(loop.is_blocked("dashboard/discover.py"))
        self.assertIsNone(loop.is_blocked("config/retry.json"))

    def test_ledger_tamper_detected(self):
        _, led = loop.run(1, 6)
        self.assertTrue(led.verify())
        led.rows[len(led.rows) // 2]["reason"] = "edited"
        self.assertFalse(led.verify())

    def test_r4_review_conditions(self):
        _, led = loop.run(3, 12)
        rec = next(r for r in led.rows if r["status"] == "READY_FOR_REVIEW")
        pkg = loop.handoff(rec, "session-A")
        self.assertNotIn("verified", str(pkg["status"]).lower())
        ok, f = loop.r4_check(pkg, "session-A", pkg["data_sha"], pkg["prereg_sha"])
        self.assertFalse(ok); self.assertEqual(len(f), 2)          # 같은 세션 + 같은 자료
        ok, f = loop.r4_check(pkg, "session-B", "other", pkg["prereg_sha"])
        self.assertTrue(ok)
        ok, f = loop.r4_check(pkg, "session-B", "other", "changed")
        self.assertFalse(ok)

    def test_deterministic(self):
        a, _ = loop.run(5, 12); b, _ = loop.run(5, 12)
        self.assertEqual(a, b)


if __name__ == "__main__":
    unittest.main()
