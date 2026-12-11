"""GPT independent review 2026-12-11 (C-01 .. C-08) as executable tests. Each test states the SAFE behavior.
Run against #213 head 380c6c5 they FAIL/ERROR (evidence the defect or the missing control is real); run against the
fix branch they pass. Synthetic only: no network, no paid call, fake SDK module."""
import calendar
import hashlib
import inspect
import os
import sys
import tempfile
import types
import unittest

from hq_cost import costgate as cg
from hq_cost.costgate import Busy, CostBlocked, DuplicateCall
from tests.costgate_helpers import AutoCaps, guarded_call as _manual_guarded_call


class _G(AutoCaps, cg.Gate):
    def reserve(self, *a, **k):          # manual estimates: tests only (the real Gate exposes none)
        return self._reserve(*a, **k)

DEC1 = calendar.timegm((2026, 12, 1, 0, 0, 0)) * 1000
DAY = 24 * 3600 * 1000
NEW = hasattr(cg, "approval_message")           # the fix branch has signed human actions


def _verify(message, signature):
    return signature == "sig:" + hashlib.sha256(message).hexdigest()


def _sig(g, kind, *fields):
    return "sig:" + hashlib.sha256(cg.approval_message(kind, g.ledger_id, *fields)).hexdigest()


class _C:
    def __init__(self, **kw):
        self.__dict__.update(kw)


BLESSED = _C(max_retries=0)
if hasattr(cg, "_BLESSED"):
    cg._BLESSED.add(BLESSED)


class Base(unittest.TestCase):
    def freeze(self, g):
        r = g.db.execute("SELECT call_id, since_ms FROM freezes").fetchone()
        return (r[0], r[1])

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, "c.sqlite")
        self.t = DEC1 + 10 * DAY
        self.clock = lambda: self.t

    def gate(self, **kw):
        if NEW:
            kw.setdefault("grant_verifier", _verify)
        g = _G(self.path, create=not os.path.exists(self.path), clock=self.clock, **kw)
        self.addCleanup(g.close)
        return g

    def grant(self, g, aid="ap", project="pta", usd=5.0, calls=10, ttl=DAY):
        exp = self.t + ttl
        if NEW:
            g.grant(aid, project, usd, calls, exp, actor="user", evidence="card",
                    signature=_sig(g, "grant", aid, project, cg.to_micro(usd), calls, exp))
        else:
            g.grant(aid, project, usd, calls, exp, actor="user", evidence="card")


class C01_ApprovalRecheckAtSend(Base):
    def test_revoked_between_reserve_and_send_blocks_the_send(self):
        g = self.gate(max_inflight=3); self.grant(g)
        g.reserve("a", "pta", "opus", 0.1, "ap")
        g.revoke("ap", actor="user", evidence="card")
        with self.assertRaises(CostBlocked):
            g.mark_sent("a")

    def test_expired_between_reserve_and_send_blocks_the_send(self):
        g = self.gate(max_inflight=3); self.grant(g, ttl=1000)
        g.reserve("a", "pta", "opus", 0.1, "ap")
        self.t += 1000
        with self.assertRaises(CostBlocked):
            g.mark_sent("a")

    def test_guarded_call_does_not_send_when_the_approval_dies_before_send(self):
        g = self.gate(max_inflight=3); self.grant(g, ttl=1000)
        sent = []
        real = g._reserve
        def reserve_then_expire(*a, **k):
            r = real(*a, **k); self.t += 1000; return r
        g._reserve = reserve_then_expire
        with self.assertRaises(CostBlocked):
            _manual_guarded_call(g, call_id="a", project="pta", model="opus", est_usd=0.1, send=lambda: sent.append(1) or {},
                            cost_of=lambda r: 0, client=BLESSED, approval="ap")
        self.assertEqual(sent, [])


class C02_MarkSentOnce(Base):
    def test_second_mark_sent_is_refused(self):
        g = self.gate(max_inflight=3); self.grant(g)
        g.reserve("a", "pta", "opus", 0.1, "ap"); g.mark_sent("a")
        with self.assertRaises(CostBlocked):
            g.mark_sent("a")                                  # one reservation = one send

    def test_marking_does_not_extend_the_lease_of_an_old_reservation(self):
        g = self.gate(max_inflight=3); self.grant(g)
        g.reserve("a", "pta", "opus", 0.1, "ap")
        self.t += cg.DEFAULT_LEASE_MS + 1
        with self.assertRaises(CostBlocked):
            g.mark_sent("a")


class C03_LeaseExpiryWhileCallMayLive(Base):
    def test_orphaned_call_keeps_its_concurrency_slot(self):
        g = self.gate(max_inflight=1); self.grant(g)
        g.reserve("a", "pta", "opus", 0.1, "ap"); g.mark_sent("a")
        self.t += cg.DEFAULT_LEASE_MS + 1                      # a call with no heartbeat for a whole lease: maybe still running
        with self.assertRaises(Busy):
            g.reserve("b", "pta", "opus", 0.1, "ap")           # a second paid call must not start next to it

    def test_a_late_result_of_the_orphan_is_settled_only_by_a_signed_reconcile_which_frees_the_slot(self):
        g = self.gate(max_inflight=1); self.grant(g)
        g.reserve("a", "pta", "opus", 0.1, "ap"); g.mark_sent("a")
        self.t += cg.DEFAULT_LEASE_MS + 1
        g.sweep()
        if NEW:
            with self.assertRaises(CostBlocked):
                g.commit("a", 0.05)                              # review B1
            g.reconcile("a", 0.05, actor="user", evidence="Console", signature=_sig(g, "reconcile", "a", cg.to_micro(0.05)))
        else:
            g.commit("a", 0.05)
        g.reserve("b", "pta", "opus", 0.1, "ap")

    def test_the_only_client_the_gate_accepts_cannot_outlive_its_lease(self):
        if not NEW:
            self.fail("gated_anthropic_client does not exist")
        fake = types.ModuleType("anthropic")
        fake.Anthropic = lambda **kw: _C(**kw)
        sys.modules["anthropic"] = fake
        self.addCleanup(sys.modules.pop, "anthropic", None)
        c = cg.gated_anthropic_client(600)
        self.assertEqual((c.max_retries, c.timeout), (0, 600.0))
        for bad in (cg.DEFAULT_LEASE_MS / 1000, 10 ** 6, 0, -1, True, float("nan"), "600"):
            with self.assertRaises(CostBlocked, msg=repr(bad)):
                cg.gated_anthropic_client(bad)


class C04_NoSwitchForApprovals(Base):
    def test_constructor_has_no_way_to_turn_approvals_off(self):
        self.assertNotIn("require_approval", inspect.signature(cg.Gate.__init__).parameters)
        with self.assertRaises(TypeError):
            _G(os.path.join(self.dir.name, "x.sqlite"), create=True, require_approval=False)

    def test_default_gate_refuses_a_call_without_an_approval(self):
        g = _G(os.path.join(self.dir.name, "y.sqlite"), create=True, clock=self.clock)
        self.addCleanup(g.close)
        with self.assertRaises(CostBlocked):
            g.reserve("a", "pta", "opus", 0.1)

    def test_open_gate_forwards_no_approval_switch(self):
        self.gate().close()
        with self.assertRaises(TypeError):
            cg.open_gate({"HQ_COST_DB": self.path}, require_approval=False)


class C05_HumanActionsAreSigned(Base):
    def test_grant_without_a_signature_is_refused(self):
        g = self.gate()
        with self.assertRaises((CostBlocked, TypeError)):
            g.grant("ap", "pta", 5.0, 10, self.t + DAY, actor="user", evidence="card")      # old head: accepted

    def test_no_verifier_configured_means_no_grant(self):
        g = _G(os.path.join(self.dir.name, "z.sqlite"), create=True, clock=self.clock)
        self.addCleanup(g.close)
        with self.assertRaises((CostBlocked, TypeError)):
            g.grant("ap", "pta", 5.0, 10, self.t + DAY, actor="user", evidence="card", signature="sig:x")

    def test_a_signature_cannot_be_replayed_for_another_amount_count_project_or_expiry(self):
        g = self.gate()
        exp = self.t + DAY
        good = _sig(g, "grant", "ap", "pta", cg.to_micro(1.0), 2, exp) if NEW else None
        for args in (("ap", "pta", 50.0, 2, exp), ("ap", "pta", 1.0, 200, exp), ("ap", "chart", 1.0, 2, exp), ("ap", "pta", 1.0, 2, exp + 1)):
            with self.assertRaises((CostBlocked, TypeError)):
                g.grant(*args, actor="user", evidence="card", signature=good)

    def test_reconcile_needs_a_signature_too(self):
        g = self.gate(max_inflight=3); self.grant(g)
        g.reserve("a", "pta", "opus", 0.5, "ap"); g.mark_sent("a"); g.hold("a", "x")
        extra = {"signature": ""} if NEW else {}
        with self.assertRaises(CostBlocked):
            g.reconcile("a", 0, actor="user", evidence="Console shows nothing", **extra)   # old head: frees the budget unsigned
        if NEW:
            with self.assertRaises(CostBlocked):                                           # a signature for a different amount
                g.reconcile("a", 0, actor="user", evidence="Console", signature=_sig(g, "reconcile", "a", cg.to_micro(0.2, allow_zero=True)))
        self.assertEqual(g.report()["by_state"]["PENDING"]["micro"], 500_000)

    def test_forged_actor_name_is_not_authority(self):
        g = self.gate()
        with self.assertRaises((CostBlocked, TypeError)):
            g.grant("ap2", "pta", 5.0, 10, self.t + DAY, actor="user", evidence="card", signature="")


class C06_ActualAboveEstimate(Base):
    def test_overrun_freezes_the_project_until_a_signed_acknowledgement(self):
        g = self.gate(max_inflight=3); self.grant(g, usd=10)
        g.reserve("a", "pta", "opus", 0.1, "ap"); g.mark_sent("a"); g.commit("a", 0.9)     # real cost 9x the estimate
        with self.assertRaises(CostBlocked):
            g.reserve("b", "pta", "opus", 0.1, "ap")
        if NEW:
            with self.assertRaises(CostBlocked):
                g.ack_overrun("pta", actor="user", evidence="card", signature="")
            g.ack_overrun("pta", actor="user", evidence="card", signature=_sig(g, "ack_overrun", "pta", *self.freeze(g)))
            g.reserve("b", "pta", "opus", 0.1, "ap")

    def test_other_projects_are_not_frozen_by_an_overrun(self):
        g = self.gate(max_inflight=3); self.grant(g, usd=10); self.grant(g, aid="ap2", project="chart", usd=10)
        g.reserve("a", "pta", "opus", 0.1, "ap"); g.mark_sent("a"); g.commit("a", 0.9)
        g.reserve("c", "chart", "opus", 0.1, "ap2")

    def test_reserve_from_the_requests_own_limits(self):
        g = self.gate(max_inflight=3); self.grant(g)
        g.reserve_call("a", "pta", "claude-opus-5-5", 1000, 16000, "ap")        # (1000*2*4 + 16000*20) / 1000 = 328 -> $0.328000
        self.assertEqual(g.report()["held_micro"], 328_000)

    def test_worst_case_table(self):
        w = cg.worst_case_micro
        self.assertEqual(w("claude-opus-5-5", 0, 1_000_000), 20_000_000)
        self.assertEqual(w("claude-sonnet-5-5", 1_000_000, 0), 4_000_000)                # input counted at 2x (1h cache write)
        self.assertEqual(w("claude-haiku-5-5", 100_000, 0), 20_000)
        self.assertEqual(w("claude-haiku-5-5", 100_001, 0), 100_001)                    # long-prompt tier: 0.50 * 2 / 1M * tokens
        self.assertEqual(w("claude-opus-5-5", 0, 0), 1)                                  # never zero
        for model in ("claude-unknown", "", "opus", None):
            with self.assertRaises(CostBlocked, msg=model):
                w(model, 1, 1)
        for bad in ((-1, 1), (1, -1), (True, 1), (1.5, 1), ("1", 1)):
            with self.assertRaises(CostBlocked):
                w("claude-opus-5-5", *bad)

    def test_unknown_model_cannot_be_reserved_from_limits(self):
        g = self.gate(max_inflight=3); self.grant(g)
        with self.assertRaises(CostBlocked):
            g.reserve_call("a", "pta", "claude-made-up", 10, 10, "ap")
        self.assertEqual(g.report()["by_state"]["RESERVED"]["n"], 0)


class C07_TrustBoundary(Base):
    def test_the_caller_cannot_declare_a_failure_unbilled(self):
        self.assertNotIn("unbilled", inspect.signature(cg.guarded_call).parameters)
        self.assertNotIn("unbilled", inspect.signature(cg.run_with_retries).parameters)
        self.assertFalse(hasattr(cg, "_force_release"))

    def test_a_duck_typed_client_is_refused(self):
        g = self.gate(max_inflight=3); self.grant(g)
        class Fake:
            max_retries = 0
        sent = []
        with self.assertRaises(CostBlocked):
            _manual_guarded_call(g, call_id="a", project="pta", model="opus", est_usd=0.1, send=lambda: sent.append(1),
                            cost_of=lambda r: 0, client=Fake(), approval="ap")
        self.assertEqual(sent, [])

    def test_retries_and_timeout_cannot_be_overridden_through_the_factory(self):
        if not NEW:
            self.fail("gated_anthropic_client does not exist")
        fake = types.ModuleType("anthropic"); fake.Anthropic = lambda **kw: _C(**kw)
        sys.modules["anthropic"] = fake
        self.addCleanup(sys.modules.pop, "anthropic", None)
        for kw in ({"max_retries": 3}, {"timeout": 9999}):
            with self.assertRaises(CostBlocked):
                cg.gated_anthropic_client(60, **kw)

    def test_a_gated_client_works_through_guarded_call(self):
        if not NEW:
            self.fail("gated_anthropic_client does not exist")
        fake = types.ModuleType("anthropic")
        rep = types.SimpleNamespace(id="m1", model="opus", usage=types.SimpleNamespace(input_tokens=1, output_tokens=1))
        fake.Anthropic = lambda **kw: _C(messages=types.SimpleNamespace(create=lambda **k: rep), **kw)
        sys.modules["anthropic"] = fake
        self.addCleanup(sys.modules.pop, "anthropic", None)
        g = self.gate(max_inflight=3); self.grant(g)
        c = cg.gated_anthropic_client(60)
        send = lambda: c.messages.create(model="opus", max_tokens=10, messages=[])
        self.assertIs(_manual_guarded_call(g, call_id="a", project="pta", model="opus", est_usd=0.1, send=send,
                                      cost_of=lambda r: 0.01 if r.id == "m1" else 1, client=c, approval="ap"), rep)


class C08_SpendBeforeTheGate(Base):
    def seed(self, g, project, usd, period="2026-12", **kw):
        return g.seed_opening(project, period, usd, actor="user", evidence="rollup 12-10",
                              signature=_sig(g, "seed_opening", project, period, cg.to_micro(usd)), **kw)

    def test_opening_balance_counts_against_the_month_cap(self):
        g = self.gate(max_inflight=3); self.grant(g, usd=10)
        self.seed(g, "pta", 18.10); self.seed(g, "console-residual", 0.92); self.seed(g, "chart", 0.232)
        self.assertEqual(g.report("2026-12")["held_micro"], 19_252_000)
        g2 = self.gate(max_inflight=3, cap_micro=19_500_000)
        g2.reserve("a", "pta", "opus", 0.248, "ap")
        with self.assertRaises(CostBlocked):
            g2.reserve("b", "pta", "opus", 0.001, "ap")

    def test_opening_balance_is_booked_once_and_needs_a_signature(self):
        g = self.gate(max_inflight=3)
        self.seed(g, "pta", 1.0)
        with self.assertRaises(DuplicateCall):
            self.seed(g, "pta", 2.0)
        for sig in ("", "sig:x", _sig(g, "seed_opening", "pta", "2026-12", cg.to_micro(9.0))):
            with self.assertRaises(CostBlocked):
                g.seed_opening("chart", "2026-12", 1.0, actor="user", evidence="rollup", signature=sig)

    def test_opening_balance_is_per_month_and_rejects_bad_numbers(self):
        g = self.gate(max_inflight=3)
        self.seed(g, "pta", 1.0)
        g.seed_opening("pta", "2027-01", 2.0, actor="user", evidence="rollup", signature=_sig(g, "seed_opening", "pta", "2027-01", cg.to_micro(2.0)))
        self.assertEqual(g.report("2027-01")["held_micro"], 2_000_000)
        for usd in (0, -1, float("nan"), float("inf"), True, "1", 51):
            with self.assertRaises(CostBlocked, msg=repr(usd)):
                g.seed_opening("x", "2026-12", usd, actor="user", evidence="rollup", signature="sig:y")



class D_SecondReview(Base):
    """Findings B1..B7 of the independent (no-context) review of 80ad2f4, plus the carry rule for earlier-month PENDING."""
    def pending(self, g, cid="a", est=1.0):
        g.reserve(cid, "pta", "claude-sonnet-5-5", est, "ap"); g.mark_sent(cid); g.hold(cid, "Timeout")

    def test_B1_commit_can_never_erase_an_unknown_reservation(self):
        g = self.gate(max_inflight=3); self.grant(g)
        self.pending(g)
        with self.assertRaises(CostBlocked):
            g.commit("a", 0)
        self.assertEqual(g.report()["held_micro"], 1_000_000)
        self.assertEqual(g.report()["by_state"]["PENDING"]["n"], 1)

    def test_B2_an_overrun_acknowledgement_cannot_be_replayed_for_the_next_freeze(self):
        g = self.gate(max_inflight=3); self.grant(g, usd=20)
        g.reserve("o1", "pta", "opus", 0.1, "ap"); g.mark_sent("o1"); g.commit("o1", 0.5)
        first = _sig(g, "ack_overrun", "pta", *self.freeze(g))
        g.ack_overrun("pta", actor="user", evidence="card", signature=first)
        self.t += 5
        g.reserve("o2", "pta", "opus", 0.1, "ap"); g.mark_sent("o2"); g.commit("o2", 0.5)
        with self.assertRaises(CostBlocked):
            g.ack_overrun("pta", actor="user", evidence="card", signature=first)       # old signature, new freeze
        with self.assertRaises(CostBlocked):
            g.reserve("o3", "pta", "opus", 0.1, "ap")

    def test_B3_a_connection_cannot_raise_the_ledgers_limits(self):
        g = self.gate(max_inflight=1); self.grant(g)
        g.reserve("a", "pta", "opus", 0.1, "ap")
        wide = _G(self.path, clock=self.clock, max_inflight=50, lease_ms=10 ** 12, stale_ms=10 ** 12, grant_verifier=_verify)
        self.addCleanup(wide.close)
        self.assertEqual(wide.max_inflight, 1)
        self.assertLessEqual(wide.lease_ms, cg.DEFAULT_LEASE_MS)
        self.assertLessEqual(wide.stale_ms, cg.DEFAULT_STALE_MS)
        with self.assertRaises(Busy):
            wide.reserve("b", "pta", "opus", 0.1, "ap")

    def test_B3_code_ceiling_on_concurrency(self):
        g = _G(os.path.join(self.dir.name, "big.sqlite"), create=True, clock=self.clock, max_inflight=500)
        self.addCleanup(g.close)
        self.assertEqual(g.max_inflight, cg.MAX_INFLIGHT_CEILING)

    def test_B4_a_call_without_a_gated_client_is_refused(self):
        g = self.gate(max_inflight=3); self.grant(g)
        sent = []
        with self.assertRaises((CostBlocked, TypeError)):
            _manual_guarded_call(g, call_id="a", project="pta", model="opus", est_usd=0.1, send=lambda: sent.append(1), cost_of=lambda r: 0,
                            client=None, approval="ap")
        with self.assertRaises(CostBlocked):
            _manual_guarded_call(g, call_id="b", project="pta", model="opus", est_usd=0.1, send=lambda: sent.append(1), cost_of=lambda r: 0,
                            client=None, approval="ap")
        self.assertEqual(sent, [])

    def test_B4_the_venture_adapter_needs_a_gated_client_too(self):
        from hq_cost.adapter import UnitGate
        g = self.gate(max_inflight=3); self.grant(g, project="venture")
        with self.assertRaises((CostBlocked, TypeError)):
            UnitGate(g, "ap", project="venture")
        UnitGate(g, "ap", client=BLESSED, project="venture")

    def test_B5_a_bad_clock_does_not_leave_the_write_lock_held(self):
        g = self.gate(max_inflight=3); self.grant(g)
        good = g.clock
        g.clock = lambda: -1
        with self.assertRaises(CostBlocked):
            g.reserve("a", "pta", "opus", 0.1, "ap")
        self.assertFalse(g.db.in_transaction)
        g.clock = good
        g.reserve("a", "pta", "opus", 0.1, "ap")                   # the same connection works again

    def test_B6_every_project_cap_row_needs_a_signature(self):
        g = self.gate(max_inflight=3)
        g.set_project_cap("pta", "2026-12", 5)
        g.set_project_cap("pta", "2026-12", 1)
        for usd in (4, 0.5):                                  # raising AND lowering are signed human actions now (K6)
            with self.assertRaises(CostBlocked):
                cg.Gate.set_project_cap(g, "pta", "2026-12", usd)
            with self.assertRaises(CostBlocked):
                cg.Gate.set_project_cap(g, "pta", "2026-12", usd, signature="forged")

    def test_B7_a_signature_is_bound_to_one_ledger(self):
        a = self.gate()
        sig = _sig(a, "grant", "apX", "pta", cg.to_micro(1.0), 2, self.t + DAY)
        other = _G(os.path.join(self.dir.name, "other.sqlite"), create=True, clock=self.clock, grant_verifier=_verify)
        self.addCleanup(other.close)
        self.assertNotEqual(a.ledger_id, other.ledger_id)
        with self.assertRaises(CostBlocked):
            other.grant("apX", "pta", 1.0, 2, self.t + DAY, actor="user", evidence="card", signature=sig)
        a.grant("apX", "pta", 1.0, 2, self.t + DAY, actor="user", evidence="card", signature=sig)

    def test_carry_unresolved_earlier_month_pending_counts_against_the_new_months_cap(self):
        self.t = calendar.timegm((2026, 12, 31, 23, 59, 0)) * 1000
        g = self.gate(max_inflight=3, cap_micro=1_500_000); self.grant(g, usd=10, ttl=20 * DAY)
        self.pending(g, "dec", 1.0)
        self.t += 2 * 60_000                                      # January
        self.assertEqual(g.report("2027-01")["carry_pending_micro"], 1_000_000)
        with self.assertRaises(CostBlocked):
            g.reserve("jan", "pta", "claude-sonnet-5-5", 0.6, "ap")
        g.reserve("jan", "pta", "claude-sonnet-5-5", 0.5, "ap")

if __name__ == "__main__":
    unittest.main()
