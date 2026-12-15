"""천축 디지털 트윈 시험 (합성, 네트워크 없음, 비용 $0): python -m unittest tests.test_twin

실제 Hub·Gate 를 임시 폴더에서 돌려 운영 분리·불변식·장애·정책 변경 동작을 확인한다 (Claude, 2026-12-15)."""
import os
import re
import socket
import unittest
from dataclasses import replace
from pathlib import Path

from hq_twin import twin as T
from hq_twin.twin import HOUR, MIN, Config, Fault, PolicyChange, run

HQ = Path(__file__).resolve().parent.parent
BASE = Config(projects=6, hours=4, seed=5)


class Isolation(unittest.TestCase):
    def test_source_reads_no_environment_or_operating_paths(self):
        for name in ("twin.py", "scenarios.py", "__main__.py", "__init__.py"):
            src = (HQ / "hq_twin" / name).read_text(encoding="utf-8")
            for bad in ("os.environ", "getenv", "HQ_", "_TOKEN", "SECRET", "ai-hq-inbox", "urllib", "requests",
                        "http.client", "subprocess", "anthropic"):
                self.assertNotIn(bad, src, f"{name}: {bad}")

    def test_network_guard_blocks_and_counts(self):
        counter = {"attempts": 0}
        with T.network_guard(counter):
            with self.assertRaises(T.NetworkBlocked):
                socket.create_connection(("127.0.0.1", 9))
        self.assertEqual(counter["attempts"], 1)
        self.assertIsNot(socket.create_connection, None)

    def test_run_leaves_no_files_and_uses_fresh_keys(self):
        a, b = T.Twin(BASE), T.Twin(BASE)
        self.assertNotEqual(a.keys[T.CEO], b.keys[T.CEO])
        r = a.run()
        self.assertFalse(os.path.exists(a.directory))
        self.assertEqual(r["network_attempts"], 0)
        self.assertTrue(r["invariants_ok"], r["invariants"])


class Baseline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run(BASE)

    def test_invariants_and_zero_cost(self):
        self.assertTrue(self.r["invariants_ok"], self.r["invariants"])
        self.assertEqual(self.r["spent_micro"], 0)
        self.assertNotIn("api", self.r["routes"])
        self.assertGreater(self.r["jobs"].get("succeeded", 0), 0)

    def test_deterministic_code_takes_tally_only(self):
        self.assertIn("code", self.r["routes"])
        self.assertIn("tally", self.r["latency"])

    def test_same_seed_same_outcome(self):
        again = run(BASE)
        for k in ("admitted", "jobs", "routes", "approvals"):
            self.assertEqual(again[k], self.r[k], k)


class Approvals(unittest.TestCase):
    def test_silence_is_not_approval(self):
        r = run(replace(BASE, approval_mode="never", hours=8))
        self.assertEqual(r["approvals"], 0)
        self.assertGreater(r["human_needed"]["pending_approvals"], 0)
        self.assertTrue(r["invariants_ok"], r["invariants"])

    def test_immediate_clears_queue(self):
        r = run(replace(BASE, approval_mode="immediate", hours=8))
        self.assertEqual(r["human_needed"]["pending_approvals"], 0)
        self.assertGreater(r["approvals"], 0)

    def test_policy_change_midrun_sends_work_back_for_approval(self):
        r = run(replace(BASE, hours=8, rate_per_hour=3, policy_changes=[
            PolicyChange(4 * HOUR, "policy", {"approval_actions": ["release", "review", "work"], "auto_limit": 0})]))
        self.assertEqual(len(r["policy_applied"]), 1)
        self.assertTrue(r["invariants_ok"], r["invariants"])
        self.assertGreater(r["human_needed"]["pending_approvals"], 0)


class Faults(unittest.TestCase):
    def test_usage_exhaustion_spills_to_other_subscription_never_to_paid(self):
        r = run(replace(BASE, claude_calls=6, gpt_calls=200, rate_per_hour=3))
        self.assertIn("gpt", r["routes"])
        self.assertNotIn("api", r["routes"])
        self.assertTrue(r["invariants_ok"], r["invariants"])

    def test_both_exhausted_defers_and_spends_nothing(self):
        r = run(replace(BASE, claude_calls=4, gpt_calls=4, rate_per_hour=3))
        self.assertGreater(sum(r["deferrals"].values()), 0)
        self.assertEqual(r["spent_micro"], 0)
        self.assertTrue(r["invariants_ok"], r["invariants"])

    def test_server_outage_loses_nothing_and_recovers(self):
        r = run(replace(BASE, rate_per_hour=6, faults=[Fault(HOUR, "server_down", 45 * MIN)]))
        self.assertTrue(r["invariants_ok"], r["invariants"])
        self.assertGreater(r["executor_deaths"], 0)
        self.assertGreater(r["jobs"].get("succeeded", 0), 0)

    def test_kill_switch_stops_new_work(self):
        r = run(replace(BASE, rate_per_hour=6, faults=[Fault(HOUR, "kill", 30 * MIN)]))
        self.assertTrue(r["invariants_ok"], r["invariants"])
        self.assertGreater(r["denied"].get("emergency stop engaged", 0), 0, r["denied"])
        self.assertFalse(r["human_needed"]["kill_engaged"])

    def test_archived_unit_takes_no_new_work(self):
        r = run(replace(BASE, rate_per_hour=3, faults=[Fault(HOUR, "unit_close", 0, "p002")]))
        self.assertEqual(r["links"].get("disconnected"), 1)
        self.assertTrue(any("unit" in k for k in r["denied"]), r["denied"])
        self.assertTrue(r["invariants_ok"], r["invariants"])


class PaidGate(unittest.TestCase):
    def test_gate_cap_holds_and_refusal_does_not_freeze(self):
        r = run(replace(BASE, allow_paid=True, cost_gate=True, claude_calls=4, gpt_calls=4, rate_per_hour=4,
                        approval_mode="immediate", gate_cap_micro=2_000))
        g = r["gate"]
        self.assertLessEqual(g["held_micro"], g["cap_micro"])
        self.assertGreater(g["blocked"], 0)
        self.assertEqual(r["frozen_units"], [])
        self.assertTrue(r["invariants_ok"], r["invariants"])


class EngineVariant(unittest.TestCase):
    """트윈 안 개선 후보(hq_twin.variants)는 결과가 기준 엔진과 같아야 한다 (같은 시드, 합성)."""
    def test_fair_due_bound_same_outcome(self):
        for cfg in (replace(BASE, rate_per_hour=5, claude_calls=20, gpt_calls=15),
                    replace(BASE, rate_per_hour=4, faults=[Fault(HOUR, "server_down", 45 * MIN)])):
            a, b = run(cfg), run(replace(cfg, engine="fair_due_bound"))
            for k in ("admitted", "jobs", "routes", "approvals", "denied", "blame", "links", "latency"):
                self.assertEqual(a[k], b[k], k)
            self.assertTrue(b["invariants_ok"], b["invariants"])


if __name__ == "__main__":
    unittest.main()
