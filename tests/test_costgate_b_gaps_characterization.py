"""Cost gate: characterization of three gaps named in docs/MODEL_ADAPTER_DESIGN.md (B2, B3, B5). Synthetic, $0, no SDK.
These tests PIN TODAY'S BEHAVIOUR so the gap is visible and a later fix must change them on purpose.
They are not a fix and not approval for one: when B2/B3/B5 land, flip the marked assertion in the same PR."""
from __future__ import annotations

from hq_cost import costgate as cg
from tests.costgate_helpers import TEST_CLIENT
from tests.test_costgate_c09_c15 import B, M, reply


class B2_NextAttemptWhilePreviousPending(B):
    def _run(self, g, send):
        return cg.run_with_retries(g, base_id="req1", project="pta", model=M, input_tokens=1000, max_output_tokens=4000, send=send,
                                   client=TEST_CLIENT, retryable=lambda e: True, sleep=lambda s: None, approval="ap")

    def test_today_a_second_attempt_is_reserved_while_the_first_is_pending(self):
        g, n = self.g(), {"k": 0}

        def send(c):
            n["k"] += 1
            if n["k"] == 1:
                raise RuntimeError("provider outcome unknown")
            return reply(1000, 100, "m2")
        self._run(g, send)
        states = dict(tuple(r) for r in g.db.execute("SELECT call_id, state FROM calls"))
        self.assertEqual(states["req1#a1"], "PENDING")      # B2 fix: a2 must be refused while a1 is PENDING/RESERVED(sent)
        self.assertEqual(states["req1#a2"], "COMMITTED")    # today it is sent anyway -> both may be charged

    def test_today_both_attempts_hold_money_at_once(self):
        g = self.g()
        n = {"k": 0}

        def send(c):
            n["k"] += 1
            if n["k"] == 1:
                raise RuntimeError("x")
            return reply(1000, 100, "m2")
        self._run(g, send)
        held = g.db.execute("SELECT COUNT(*) FROM calls WHERE state IN ('PENDING','COMMITTED')").fetchone()[0]
        self.assertEqual(held, 2)


class B3_AttemptCounterAfterRestart(B):
    def test_today_a_restarted_request_is_stopped_by_duplicate_id_not_by_the_ledger_counter(self):
        g = self.g()
        kw = dict(base_id="req1", project="pta", model=M, input_tokens=1000, max_output_tokens=4000, client=TEST_CLIENT, approval="ap")
        cg.run_with_retries(g, send=lambda c: reply(1000, 100, "m1"), **kw)
        with self.assertRaises(cg.DuplicateCall):            # safe but stuck: the loop restarts at n=1 and hits req1#a1
            cg.run_with_retries(g, send=lambda c: reply(1000, 100, "m2"), **kw)
        # B3 fix: the loop reads the last attempt number from the ledger and continues (or stops) from there.


class B5_InflightIsOneNumberForTheWholeGate(B):
    def test_today_one_project_filling_the_limit_blocks_every_other_project(self):
        g = self.g(max_inflight=1, require_approval=False)
        g.reserve("hold1", "pta", M, 0.01)
        with self.assertRaises(cg.Busy):
            g.reserve("other1", "other", M, 0.01)             # B5 fix: per-unit limit, global stays as the safety ceiling
