"""Acceptance proof (synthetic, no network, no paid call) for the three properties asked on 2026-12-11:
  A. unresolved reservations survive a month change
  B. amount / count / expiry of an approval cannot be bypassed
  C. an unconnected or failing gate blocks (fail closed) and nothing is sent
Every 'API' is a fake function; `sent` lists prove whether a request would have left the machine."""
import calendar
import os
import sqlite3
import threading
import unittest

from hq_cost import costgate as cg
from hq_cost.costgate import Busy, CostBlocked, approval_message, open_gate, to_micro
from tests.costgate_helpers import TGate as Gate, guarded_call, run_with_retries
from tests.test_costgate import DAY, Base, Clock

DEC31 = calendar.timegm((2026, 12, 31, 23, 59, 0)) * 1000


class A_MonthRollover(Base):
    def setUp(self):
        super().setUp()
        self.clock.t = DEC31
        self.g = self.gate(require_approval=True)
        self.g.grant("ap", "pta", 2.0, 20, DEC31 + 20 * DAY, actor="user", evidence="card 12-31")

    def test_unknown_outcome_is_not_released_when_the_month_changes(self):
        g = self.g
        g.reserve("dec", "pta", "opus", 0.5, "ap"); g.mark_sent("dec"); g.hold("dec", "stream cut")
        self.clock.t = DEC31 + 2 * 60_000                       # 2027-01-01
        self.assertEqual(cg.period_of(self.clock()), "2027-01")
        g.sweep()
        r = g.report("2027-01")
        self.assertEqual(r["unresolved_from_earlier_months"], ["dec"])
        self.assertEqual(self.row(g, "dec")["state"], "PENDING")
        self.assertEqual(self.row(g, "dec")["period"], "2026-12")          # stays on the month it was reserved in
        self.assertEqual(g.report("2026-12")["by_state"]["PENDING"]["micro"], 500_000)

    def test_orphan_reservation_across_the_boundary_becomes_pending_never_released(self):
        g = self.g
        g.reserve("dec", "pta", "opus", 0.5, "ap"); g.mark_sent("dec")
        self.clock.t = DEC31 + 3 * DAY                          # no heartbeat for days, new month
        g.sweep()
        self.assertEqual(self.row(g, "dec")["state"], "PENDING")
        self.assertEqual(self.row(g, "dec")["period"], "2026-12")

    def test_new_month_gets_a_fresh_cap_but_the_approval_still_remembers_the_old_hold(self):
        g = self.g
        g.reserve("dec", "pta", "opus", 1.0, "ap"); g.mark_sent("dec"); g.hold("dec", "x")
        self.clock.t = DEC31 + 2 * 60_000
        g.reserve("jan1", "pta", "opus", 0.9, "ap"); g.mark_sent("jan1"); g.commit("jan1", 0.9)
        with self.assertRaises(CostBlocked):                    # 1.0 pending + 0.9 used = 1.9 of 2.0; 0.2 more does not fit
            g.reserve("jan2", "pta", "opus", 0.2, "ap")
        self.assertEqual(g.report("2027-01")["held_micro"], 900_000)

    def test_survives_reopening_the_ledger(self):
        g = self.g
        g.reserve("dec", "pta", "opus", 0.5, "ap"); g.mark_sent("dec"); g.hold("dec", "x")
        g.close()
        self.clock.t = DEC31 + 40 * DAY
        g2 = self.gate(require_approval=True)
        self.assertEqual(self.row(g2, "dec")["state"], "PENDING")
        self.assertEqual(g2.report()["unresolved_from_earlier_months"], ["dec"])

    def test_only_a_named_human_settles_it_and_it_keeps_its_month(self):
        g = self.g
        g.reserve("dec", "pta", "opus", 0.5, "ap"); g.mark_sent("dec"); g.hold("dec", "x")
        self.clock.t = DEC31 + 2 * 60_000
        with self.assertRaises(CostBlocked):
            g.reconcile("dec", 0.1, actor="", evidence="x")
        g.reconcile("dec", 0.1, actor="user", evidence="Console 12-31 row $0.10")
        self.assertEqual(self.row(g, "dec")["period"], "2026-12")
        self.assertEqual(g.report("2026-12")["held_micro"], 100_000)
        self.assertEqual(g.report("2027-01")["unresolved_from_earlier_months"], [])


class B_ApprovalBypass(Base):
    def setUp(self):
        super().setUp()
        self.g = self.gate(require_approval=True, max_inflight=8)
        self.g.grant("ap", "pta", 0.5, 3, self.clock() + DAY, actor="user", evidence="card")

    def test_overrun_is_booked_and_blocks_the_next_call(self):
        g = self.g
        g.reserve("a", "pta", "opus", 0.2, "ap"); g.mark_sent("a"); g.commit("a", 0.6)     # real cost above the approval
        with self.assertRaises(CostBlocked):
            g.reserve("b", "pta", "opus", 0.01, "ap")
        self.assertEqual(g.report()["approvals"][0]["used_micro"], 600_000)

    def test_cannot_reuse_a_call_id_to_dodge_the_count(self):
        g = self.g
        g.reserve("a", "pta", "opus", 0.1, "ap"); g.mark_sent("a"); g.commit("a", 0.1)
        with self.assertRaises(CostBlocked):
            g.reserve("a", "pta", "opus", 0.1, "ap")

    def test_cannot_release_a_sent_call_to_get_the_count_back(self):
        g = self.g
        g.reserve("a", "pta", "opus", 0.1, "ap"); g.mark_sent("a")
        with self.assertRaises(CostBlocked):
            g.release_unsent("a")

    def test_other_ids_and_forms_do_not_match(self):
        for bad in ("AP", "ap ", " ap", "ap\n", "a", "ap/../x", "", "../ap", None):
            with self.assertRaises(CostBlocked, msg=repr(bad)):
                self.g.reserve("x" + str(abs(hash(bad))), "pta", "opus", 0.1, bad)

    def test_other_project_names_do_not_match(self):
        for proj in ("PTA", "pta ", "pta2", "chart"):
            with self.assertRaises(CostBlocked, msg=proj):
                self.g.reserve("x" + proj.strip(), proj, "opus", 0.1, "ap")

    def test_parallel_callers_cannot_exceed_count_or_amount(self):
        g = self.g
        g.grant("ap2", "pta", 0.5, 2, self.clock() + DAY, actor="user", evidence="card")
        ok, lock = [], threading.Lock()
        def worker(i):
            try:
                gg = Gate(self.path, clock=self.clock, max_inflight=8, require_approval=True)
                try:
                    gg.reserve(f"p{i}", "pta", "opus", 0.2, "ap2")
                    with lock:
                        ok.append(i)
                finally:
                    gg.close()
            except CostBlocked:
                pass
        ts = [threading.Thread(target=worker, args=(i,)) for i in range(10)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(len(ok), 2)                            # count 2 and amount 0.5/0.2 -> 2

    def test_expired_mid_flight_still_commits_but_nothing_new_starts(self):
        g = self.g
        g.reserve("a", "pta", "opus", 0.1, "ap"); g.mark_sent("a")
        self.clock.t += DAY + 1
        g.heartbeat("a")
        g.commit("a", 0.1)                                      # the money is already spent: it must be booked
        with self.assertRaises(CostBlocked):
            g.reserve("b", "pta", "opus", 0.1, "ap")

    def test_revoke_does_not_release_what_is_already_held(self):
        g = self.g
        g.reserve("a", "pta", "opus", 0.3, "ap"); g.mark_sent("a")
        g.revoke("ap", actor="user", evidence="card")
        self.assertEqual(g.report()["held_micro"], 300_000)
        g.commit("a", 0.25)

    def test_expiry_cannot_be_extended_by_regrant_of_the_same_id(self):
        with self.assertRaises(CostBlocked):
            self.g.grant("ap", "pta", 50, 100, self.clock() + 2 * DAY, actor="user", evidence="card")

    def test_a_retry_storm_is_capped_by_the_approval_count(self):
        g, sent = self.g, []
        def send():
            sent.append(1); raise TimeoutError
        with self.assertRaises(Exception):
            run_with_retries(g, base_id="r", project="pta", model="opus", est_usd=0.1, send=send, cost_of=lambda r: 0.1,
                             max_attempts=6, retryable=lambda e: True, sleep=lambda s: None, approval="ap")
        self.assertEqual(len(sent), 3)                          # approval allows 3 calls, never 6

    def test_no_default_approval_exists(self):
        g = Gate(os.path.join(self.dir.name, "fresh.sqlite"), create=True, clock=self.clock)
        self.addCleanup(g.close)
        with self.assertRaises(CostBlocked):
            g.reserve("a", "pta", "opus", 0.1)
        with self.assertRaises(CostBlocked):
            g.reserve("a", "pta", "opus", 0.1, "default")


class C_FailClosed(Base):
    def setUp(self):
        super().setUp()
        self.sent = []

    def send(self):
        self.sent.append(1)
        return {"usage": 0.01}

    def _call(self, gate, **kw):
        return guarded_call(gate, call_id="c1", project="pta", model="opus", est_usd=0.1, send=self.send,
                            cost_of=lambda r: r["usage"], **kw)

    def test_not_connected_none(self):
        with self.assertRaises(CostBlocked):
            self._call(None)
        self.assertEqual(self.sent, [])

    def test_not_connected_wrong_object(self):
        class Fake:
            def reserve(self, *a, **k): return "ok"
        with self.assertRaises(CostBlocked):
            self._call(Fake())
        self.assertEqual(self.sent, [])

    def test_env_not_set_or_empty_or_relative_or_missing(self):
        for env in ({}, {"HQ_COST_DB": ""}, {"HQ_COST_DB": "  "}, {"HQ_COST_DB": "cost.sqlite"},
                    {"HQ_COST_DB": os.path.join(self.dir.name, "nope.sqlite")}):
            with self.assertRaises(CostBlocked, msg=env):
                open_gate(env)
        self.assertFalse(os.path.exists(os.path.join(self.dir.name, "nope.sqlite")))   # it never creates a ledger

    def test_relative_path_is_refused_even_if_a_ledger_exists_in_the_working_directory(self):
        self.gate().close()
        old = os.getcwd()
        os.chdir(self.dir.name)
        self.addCleanup(os.chdir, old)
        with self.assertRaises(CostBlocked):
            open_gate({"HQ_COST_DB": "cost.sqlite"})

    def _connected_env(self):
        import base64
        import hashlib
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives import serialization as ser
        key = Ed25519PrivateKey.generate()
        raw = key.public_key().public_bytes(ser.Encoding.Raw, ser.PublicFormat.Raw)
        pub = os.path.join(self.dir.name, "approver.pub")
        with open(pub, "w", encoding="ascii") as f:
            f.write(base64.b64encode(raw).decode() + "\nref cmsg_TEST\n")
        self.gate().close()
        return key, {"HQ_COST_DB": self.path, "HQ_APPROVER_PUB": pub, "HQ_APPROVER_FP": hashlib.sha256(raw).hexdigest()[:16]}

    @unittest.skipIf(os.name == "posix", "Windows/non-POSIX refusal (POSIX side: the connected test below)")
    def test_open_gate_refuses_on_a_non_posix_host(self):
        """C-20 policy: operations connection is blocked on Windows (the permission boundary cannot be checked there)."""
        _, env = self._connected_env()
        with self.assertRaises(CostBlocked) as cm:
            open_gate(env, clock=self.clock)
        self.assertIn("POSIX", str(cm.exception))

    @unittest.skipUnless(os.name == "posix", "POSIX permission bits (non-POSIX side: the refusal test above)")
    def test_open_gate_works_when_connected_and_still_needs_an_approval(self):
        import base64
        key, env = self._connected_env()
        g = open_gate(env, clock=self.clock)
        self.addCleanup(g.close)
        exp = self.clock() + DAY
        sig = base64.b64encode(key.sign(approval_message("grant", g.ledger_id, "ap", "pta", to_micro(1.0), 2, exp))).decode()
        with self.assertRaises(CostBlocked):
            self._call(g)                                   # real Gate: no approval id, no call
        g.grant("ap", "pta", 1.0, 2, exp, actor="user", evidence="card", signature=sig)
        with self.assertRaises(CostBlocked):
            self._call(g, approval="ap")                    # a valid approval alone is not enough: the project needs a signed cap (K4)
        cap_sig = base64.b64encode(key.sign(approval_message("project_cap", g.ledger_id, *g.cap_fields("pta", "2026-12", 5)))).decode()
        g.set_project_cap("pta", "2026-12", 5, signature=cap_sig)
        self._call(g, approval="ap")
        self.assertEqual(self.sent, [1])
        with self.assertRaises(CostBlocked):                # no pinned key file at all: not connected
            open_gate({"HQ_COST_DB": self.path})

    def test_gate_without_approval_blocks_and_sends_nothing(self):
        g = self.gate(require_approval=True)
        with self.assertRaises(CostBlocked):
            self._call(g)
        self.assertEqual(self.sent, [])

    def test_ledger_failures_block_before_send(self):
        g = self.gate(require_approval=False)
        g.db.close()                                            # connection dies under the caller
        with self.assertRaises((CostBlocked, sqlite3.Error)):
            self._call(g)
        self.assertEqual(self.sent, [])

    def test_ledger_locked_by_another_process_blocks(self):
        self.gate().close()
        other = sqlite3.connect(self.path, isolation_level=None)
        self.addCleanup(other.close)
        other.execute("BEGIN IMMEDIATE")
        g = Gate(self.path, clock=self.clock, busy_ms=50, require_approval=False)
        self.addCleanup(g.close)
        with self.assertRaises(CostBlocked):
            self._call(g)
        self.assertEqual(self.sent, [])
        other.execute("ROLLBACK")

    def test_busy_at_default_concurrency_blocks_and_sends_nothing(self):
        g = self.gate(max_inflight=1)
        g.reserve("hold", "pta", "opus", 0.1)
        with self.assertRaises(Busy):
            self._call(g)
        self.assertEqual(self.sent, [])

    def test_failure_after_reserve_but_before_send_never_sends(self):
        g = self.gate()
        def boom(call_id):
            raise sqlite3.OperationalError("disk I/O error")
        g.mark_sent = boom
        with self.assertRaises(sqlite3.OperationalError):
            self._call(g)
        self.assertEqual(self.sent, [])
        self.assertEqual(g.report()["by_state"]["PENDING"]["n"] + g.report()["by_state"]["RESERVED"]["n"]
                         + g.report()["by_state"]["RELEASED"]["n"], 1)         # accounted for, not lost


if __name__ == "__main__":
    unittest.main()
