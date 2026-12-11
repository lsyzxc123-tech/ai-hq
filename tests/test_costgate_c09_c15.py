"""Cost gate, GPT review C-09 .. C-15 and the idempotency / correction asks (all synthetic: no SDK, no network, $0).
Each class reproduces one finding; the 'module' tests are fixed here, the 'limit' tests name what only the placement can close."""
from __future__ import annotations

import hashlib
import inspect
import os
import sqlite3
import threading
import types
import unittest

from hq_cost import costgate as cg
from hq_cost.adapter import UnitGate
from hq_cost.costgate import CostBlocked, DuplicateCall
from tests.costgate_helpers import TEST_CLIENT, TGate, fake_sig
from tests.test_costgate import DAY, Base

M = "claude-opus-5-5"


def reply(i, o, rid="msg_1", model=M, cw=0, cr=0, **extra):
    return types.SimpleNamespace(id=rid, model=model, usage=types.SimpleNamespace(
        input_tokens=i, output_tokens=o, cache_creation_input_tokens=cw, cache_read_input_tokens=cr, **extra))


class B(Base):
    def g(self, **kw):
        kw.setdefault("require_approval", True)
        g = self.gate(**kw)
        if kw["require_approval"] and not g.db.execute("SELECT 1 FROM approvals").fetchone():
            g.grant("ap", "pta", 5.0, 50, self.clock() + DAY, actor="user", evidence="card")
        return g

    def call(self, g, cid="c1", i=1000, o=4000, send=None, **kw):
        return cg.guarded_call(g, call_id=cid, project="pta", model=M, input_tokens=i, max_output_tokens=o,
                               send=send or (lambda c: reply(i, 100, "m-" + cid)), client=TEST_CLIENT, approval="ap", **kw)


class C09_NoManualEstimate(B):
    def test_the_real_gate_has_no_public_manual_reservation(self):
        self.assertFalse(hasattr(cg.Gate, "reserve"))
        self.assertNotIn("est_usd", inspect.signature(cg.guarded_call).parameters)
        self.assertNotIn("cost_of", inspect.signature(cg.guarded_call).parameters)

    def test_reservation_is_the_computed_worst_case(self):
        g = self.g()
        self.call(g, i=1000, o=4000, send=lambda c: reply(1000, 100))
        est = g.db.execute("SELECT est_micro FROM calls").fetchone()[0]
        self.assertEqual(est, cg.worst_case_micro(M, 1000, 4000))
        self.assertEqual(est, 1000 * 4 * 2 + 4000 * 20)      # input x2 (1h cache write) + full output

    def test_unknown_model_and_bad_numbers_reserve_nothing(self):
        g = self.g()
        for kw in (dict(model="nope", i=1, o=1), dict(model=M, i=-1, o=1), dict(model=M, i=True, o=1), dict(model=M, i=1, o=1.5)):
            with self.assertRaises(CostBlocked):
                cg.guarded_call(g, call_id="x", project="pta", model=kw["model"], input_tokens=kw["i"], max_output_tokens=kw["o"],
                                send=lambda c: None, client=TEST_CLIENT, approval="ap")
        self.assertEqual(g.db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 0)

    def test_batch_reserves_the_sum_at_standard_price_with_a_long_lease(self):
        g = self.g()
        g.reserve_batch("b1", "pta", M, [(1000, 4000)] * 3, "ap")
        r = g.db.execute("SELECT est_micro, lease_ms FROM calls WHERE call_id='b1'").fetchone()
        self.assertEqual(r["est_micro"], 3 * cg.worst_case_micro(M, 1000, 4000))
        self.assertEqual(r["lease_ms"], cg.BATCH_LEASE_MS)
        self.assertGreater(cg.BATCH_LEASE_MS, 24 * 3600 * 1000)
        with self.assertRaises(CostBlocked):
            g.reserve_batch("b2", "pta", M, [], "ap")


class C10_UnitGateNoManualEstimate(B):
    def test_max_usd_only_cross_checks_and_the_old_reserve_commit_pair_is_gone(self):
        g = self.g(max_inflight=1)
        u = UnitGate(g, "ap", client=TEST_CLIENT, project="pta")
        with self.assertRaises(CostBlocked):
            u.call(unit="d", model=M, input_tokens=1000, max_output_tokens=4000, max_usd=0.0001, send=lambda c: reply(1, 1, "x"))
        for old in (u.reserve, u.commit):                      # C-18: no reservation without a transmission context
            with self.assertRaises(CostBlocked):
                old(unit="d", model=M, input_tokens=1000, max_output_tokens=4000)
        self.assertIsNone(g.db.execute("SELECT state FROM calls").fetchone())  # nothing reserved

    def test_unblessed_client_is_refused(self):
        g = self.g()
        with self.assertRaises(CostBlocked):
            UnitGate(g, "ap", client=object(), project="pta")


class FakeSdk:
    def __init__(self):
        self.calls = []
        self.messages = types.SimpleNamespace(create=lambda **k: self.calls.append(k) or reply(10, 5, "sdk-%d" % len(self.calls)),
                                              stream=lambda **k: self.calls.append(k))
        self.max_retries = 0


class C11_ClientLinkedToTheGate(B):
    def setUp(self):
        super().setUp()
        self.sdk = FakeSdk()
        self.c = cg.GatedClient(self.sdk)
        cg._BLESSED.add(self.c)

    def test_refuses_outside_a_reservation(self):
        with self.assertRaises(CostBlocked):
            self.c.messages.create(model=M, max_tokens=10, messages=[])
        self.assertEqual(self.sdk.calls, [])

    def test_inside_one_request_only_reserved_model_and_limit(self):
        g = self.g()

        def send(c):
            with self.assertRaises(CostBlocked):
                c.messages.create(model="claude-fable-5-2", max_tokens=10, messages=[])      # other model
            with self.assertRaises(CostBlocked):
                c.messages.create(model=M, max_tokens=10 ** 6, messages=[])                  # bigger than reserved
            with self.assertRaises(CostBlocked):
                c.messages.create(model=M, messages=[])                                      # no max_tokens
            r = c.messages.create(model=M, max_tokens=100, messages=[])
            with self.assertRaises(CostBlocked):
                c.messages.create(model=M, max_tokens=100, messages=[])                      # second request, same reservation
            return reply(10, 5, r.id, M)
        cg.guarded_call(g, call_id="k1", project="pta", model=M, input_tokens=10, max_output_tokens=100, send=send, client=self.c,
                        approval="ap")
        self.assertEqual(len(self.sdk.calls), 1)

    def test_other_attributes_are_not_exposed(self):
        for name in ("beta", "with_options", "_sdk_extra", "batches"):
            with self.assertRaises(CostBlocked):
                getattr(self.c, name)

    def test_a_client_of_another_gate_context_cannot_ride_along(self):
        other = cg.GatedClient(FakeSdk())
        cg._BLESSED.add(other)
        g = self.g()

        def send(c):
            with self.assertRaises(CostBlocked):
                other.messages.create(model=M, max_tokens=10, messages=[])
            return c.messages.create(model=M, max_tokens=10, messages=[])
        cg.guarded_call(g, call_id="k2", project="pta", model=M, input_tokens=10, max_output_tokens=100, send=send, client=self.c,
                        approval="ap")

    def test_plain_objects_are_not_clients(self):
        g = self.g()
        with self.assertRaises(CostBlocked):
            cg.guarded_call(g, call_id="k3", project="pta", model=M, input_tokens=1, max_output_tokens=1, send=lambda c: None,
                            client=self.sdk, approval="ap")


class C12_CostComesFromTheReply(B):
    def test_booked_cost_is_priced_by_the_gate(self):
        g = self.g()
        self.call(g, send=lambda c: reply(1000, 100, "r1", cw=200, cr=1000))
        got = g.db.execute("SELECT actual_micro FROM calls").fetchone()[0]
        self.assertEqual(got, 1000 * 4 + 200 * 4 * 2 + 1000 * 4 // 10 + 100 * 20)

    def test_unreadable_usage_leaves_the_whole_reservation_pending(self):
        for n, bad in enumerate((reply(1000, 100, "a", model="other"), reply(-1, 5, "b"), reply(True, 5, "c"),
                                 types.SimpleNamespace(id="d", model=M, usage=None),
                                 reply(10, 5, "e", server_tool_use=types.SimpleNamespace(web_search_requests=3)))):
            g = self.g(max_inflight=8)
            with self.assertRaises(CostBlocked):
                self.call(g, cid=f"u{n}", send=lambda c, b=bad: b)
            r = g.db.execute("SELECT state, est_micro, actual_micro FROM calls WHERE call_id=?", (f"u{n}",)).fetchone()
            self.assertEqual(r["state"], "PENDING", n)
            self.assertIsNone(r["actual_micro"])

    def test_the_same_provider_message_cannot_be_booked_twice(self):
        g = self.g(max_inflight=8)
        self.call(g, cid="p1", send=lambda c: reply(10, 5, "same"))
        with self.assertRaises(DuplicateCall):
            self.call(g, cid="p2", send=lambda c: reply(10, 5, "same"))
        self.assertEqual(g.db.execute("SELECT state FROM calls WHERE call_id='p2'").fetchone()[0], "PENDING")


class C13_ReconcileAboveEstimateFreezes(B):
    def test_reconcile_above_estimate_freezes_the_project_until_acknowledged(self):
        g = self.g(max_inflight=8)
        with self.assertRaises(RuntimeError):
            self.call(g, cid="r1", send=lambda c: (_ for _ in ()).throw(RuntimeError("cut")))
        est = g.db.execute("SELECT est_micro FROM calls").fetchone()[0]
        g.reconcile("r1", (est + 5000) / 1e6, actor="user", evidence="Console row 12-11 for r1")
        self.assertEqual(g.db.execute("SELECT overrun FROM calls").fetchone()[0], 1)
        self.assertIsNotNone(g.db.execute("SELECT 1 FROM freezes WHERE project='pta'").fetchone())
        with self.assertRaises(CostBlocked):
            self.call(g, cid="r2")
        g.ack_overrun("pta", actor="user", evidence="reviewed")
        self.call(g, cid="r3")

    def test_reconcile_within_estimate_does_not_freeze(self):
        g = self.g(max_inflight=8)
        with self.assertRaises(RuntimeError):
            self.call(g, cid="r1", send=lambda c: (_ for _ in ()).throw(RuntimeError("cut")))
        g.reconcile("r1", 0.001, actor="user", evidence="Console row 12-11 for r1")
        self.assertIsNone(g.db.execute("SELECT 1 FROM freezes").fetchone())


class C14_ApprovalProvenance(B):
    def test_a_row_inserted_straight_into_the_database_does_not_verify(self):
        g = self.g(require_approval=True)
        g.db.execute("INSERT INTO approvals VALUES('evil','pta',999000000,99,?,?, 'x','x',NULL,'forged')", (self.clock() + DAY, self.clock()))
        with self.assertRaises(CostBlocked):
            cg.guarded_call(g, call_id="e1", project="pta", model=M, input_tokens=1, max_output_tokens=1, send=lambda c: None,
                            client=TEST_CLIENT, approval="evil")
        self.assertEqual(g.db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 0)

    def test_editing_an_approved_amount_breaks_its_signature(self):
        g = self.g()
        g.db.execute("UPDATE approvals SET max_micro=max_micro*100 WHERE approval_id='ap'")
        with self.assertRaises(CostBlocked):
            self.call(g)

    def test_editing_expiry_or_count_or_project_breaks_it_too(self):
        for col, val in (("expires_ms", self.clock() + 400 * DAY), ("max_calls", 5000), ("project", "other")):
            g = self.g()
            g.db.execute(f"UPDATE approvals SET {col}=? WHERE approval_id='ap'", (val,))
            with self.assertRaises(CostBlocked, msg=col):
                self.call(g, cid="x" + col[:3])
            g.db.execute("DELETE FROM approvals"); g.db.execute("DELETE FROM calls")

    def test_an_approval_copied_from_another_ledger_does_not_verify(self):
        a = self.g()
        row = a.db.execute("SELECT * FROM approvals WHERE approval_id='ap'").fetchone()
        other = TGate(os.path.join(self.dir.name, "o.sqlite"), create=True, clock=self.clock, max_inflight=3)
        self.addCleanup(other.close)
        other.db.execute("INSERT INTO approvals VALUES(?,?,?,?,?,?,?,?,?,?)", tuple(row))
        with self.assertRaises(CostBlocked):
            cg.guarded_call(other, call_id="o1", project="pta", model=M, input_tokens=1, max_output_tokens=1, send=lambda c: None,
                            client=TEST_CLIENT, approval="ap")

    def test_a_gate_without_a_verifier_refuses_every_approval(self):
        a = self.g()
        a.close()
        g = cg.Gate(self.path, clock=self.clock)
        self.addCleanup(g.close)
        with self.assertRaises(CostBlocked):
            cg.guarded_call(g, call_id="n1", project="pta", model=M, input_tokens=1, max_output_tokens=1, send=lambda c: None,
                            client=TEST_CLIENT, approval="ap")

    def test_open_gate_refuses_a_caller_made_verifier(self):
        with self.assertRaises(CostBlocked):
            cg.open_gate({"HQ_COST_DB": self.path, "HQ_APPROVER_PUB": self.path}, grant_verifier=lambda m, s: True)

    def test_limit_owner_of_the_db_file_can_still_rewrite_call_rows(self):
        """Known limit (NOT closed by this module): whoever can write the ledger file can rewrite calls/freezes rows. The
        signature check blocks forged approvals, not a forged history. Closing it = the ledger lives in an account the
        executing process cannot write (placement A service or a separate OS account): an operations-connection blocker."""
        g = self.g()
        self.call(g, cid="l1", send=lambda c: reply(1000, 100, "lim"))
        g.db.execute("UPDATE calls SET actual_micro=1 WHERE call_id='l1'")
        self.assertEqual(g.db.execute("SELECT actual_micro FROM calls").fetchone()[0], 1)


LEGACY_V3 = (
    "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    """CREATE TABLE calls (call_id TEXT PRIMARY KEY, project TEXT NOT NULL, model TEXT NOT NULL, period TEXT NOT NULL,
        est_micro INTEGER NOT NULL, actual_micro INTEGER, state TEXT NOT NULL, sent INTEGER NOT NULL DEFAULT 0,
        overrun INTEGER NOT NULL DEFAULT 0, reserved_ms INTEGER NOT NULL, beat_ms INTEGER NOT NULL, closed_ms INTEGER,
        reason TEXT NOT NULL DEFAULT '', approval_id TEXT)""",
    """CREATE TABLE approvals (approval_id TEXT PRIMARY KEY, project TEXT NOT NULL, max_micro INTEGER NOT NULL, max_calls INTEGER NOT NULL,
        expires_ms INTEGER NOT NULL, granted_ms INTEGER NOT NULL, actor TEXT NOT NULL, evidence TEXT NOT NULL, revoked_ms INTEGER)""",
)


class C15_MigrationAndRestore(B):
    def legacy(self, ver="3"):
        db = sqlite3.connect(self.path, isolation_level=None)
        for s in LEGACY_V3:
            db.execute(s)
        for k, v in (("schema_version", ver), ("cap_micro", "50000000"), ("clock_floor", str(self.clock()))):
            db.execute("INSERT INTO meta VALUES(?,?)", (k, v))
        now = self.clock()
        rows = [("a", "COMMITTED", 2000, 1500, 1), ("b", "PENDING", 4000, None, 1), ("c", "RESERVED", 3000, None, 0), ("d", "RELEASED", 1000, None, 0)]
        for cid, st, est, act, sent in rows:
            db.execute("INSERT INTO calls(call_id,project,model,period,est_micro,actual_micro,state,sent,reserved_ms,beat_ms,approval_id) "
                       "VALUES(?,?,?,?,?,?,?,?,?,?,'old')", (cid, "pta", M, cg.period_of(now), est, act, st, sent, now, now))
        db.execute("INSERT INTO approvals VALUES('old','pta',5000000,5,?,?,'u','e',NULL)", (now + DAY, now))
        db.close()

    def test_migrate_keeps_every_row_and_pending_and_revokes_old_approvals(self):
        self.legacy()
        bak = os.path.join(self.dir.name, "bak.sqlite")
        r = cg.migrate(self.path, bak, clock=self.clock)
        self.assertTrue(r["migrated"])
        self.assertEqual((r["calls"], r["pending"], r["reserved"]), (4, 1, 1))
        self.assertEqual(r["backup_sha256"], cg._sha256_file(bak))
        g = TGate(self.path, clock=self.clock, max_inflight=3)
        self.addCleanup(g.close)
        st = {row[0]: row[1] for row in g.db.execute("SELECT call_id,state FROM calls")}
        self.assertEqual(st, {"a": "COMMITTED", "b": "PENDING", "c": "RESERVED", "d": "RELEASED"})
        self.assertEqual(g.db.execute("SELECT actual_micro FROM calls WHERE call_id='a'").fetchone()[0], 1500)
        self.assertEqual(g.report()["by_state"]["PENDING"]["micro"], 4000)
        with self.assertRaises(CostBlocked):                     # old approval does not carry over
            cg.guarded_call(g, call_id="n1", project="pta", model=M, input_tokens=1, max_output_tokens=1, send=lambda c: None,
                            client=TEST_CLIENT, approval="old")
        self.assertIsNotNone(g.db.execute("SELECT revoked_ms FROM approvals WHERE approval_id='old'").fetchone()[0])
        g.grant("new", "pta", 1.0, 2, self.clock() + DAY, actor="user", evidence="card")      # a signed re-grant works
        self.assertEqual(g.db.execute("SELECT value FROM meta WHERE key='max_inflight'").fetchone()[0], "1")

    def test_migrate_is_idempotent_and_never_overwrites_a_backup(self):
        self.legacy("2")
        bak = os.path.join(self.dir.name, "bak.sqlite")
        cg.migrate(self.path, bak, clock=self.clock)
        with self.assertRaises(CostBlocked):
            cg.migrate(self.path, bak, clock=self.clock)        # backup exists: refuse
        again = cg.migrate(self.path, os.path.join(self.dir.name, "bak2.sqlite"), clock=self.clock)
        self.assertFalse(again["migrated"])

    def test_migrate_refuses_unknown_versions_and_relative_paths(self):
        self.legacy("99")
        with self.assertRaises(CostBlocked):
            cg.migrate(self.path, os.path.join(self.dir.name, "b.sqlite"), clock=self.clock)
        with self.assertRaises(CostBlocked):
            cg.migrate("cost.sqlite", "b.sqlite")

    def test_a_ledger_of_an_old_layout_is_not_opened_by_the_gate(self):
        self.legacy()
        with self.assertRaises(CostBlocked):
            cg.Gate(self.path, clock=self.clock)

    def test_restore_gets_a_new_ledger_id_keeps_unknown_cost_and_voids_old_approvals(self):
        g = self.g(max_inflight=8)
        with self.assertRaises(RuntimeError):
            self.call(g, cid="r1", send=lambda c: (_ for _ in ()).throw(RuntimeError("cut")))
        old_id = g.ledger_id
        bak = os.path.join(self.dir.name, "b.sqlite")
        info = cg.backup_ledger(self.path, bak)
        dest = os.path.join(self.dir.name, "restored.sqlite")
        r = cg.restore_ledger(bak, dest, expect_sha256=info["sha256"], clock=self.clock)
        self.assertEqual(r["pending"], 1)
        n = TGate(dest, clock=self.clock, max_inflight=3)
        self.addCleanup(n.close)
        self.assertNotEqual(n.ledger_id, old_id)
        self.assertEqual(n.report()["by_state"]["PENDING"]["n"], 1)
        with self.assertRaises(CostBlocked):
            self.call(n, cid="r2")                               # the old approval no longer works here
        with self.assertRaises(CostBlocked):                     # and its old signature is bound to the old ledger id
            n.grant("ap", "pta", 5.0, 50, self.clock() + DAY, actor="u", evidence="e",
                    signature=fake_sig(old_id, "grant", "ap", "pta", cg.to_micro(5.0), 50, self.clock() + DAY))

    def test_restore_refuses_a_tampered_backup_and_never_overwrites(self):
        g = self.g()
        bak = os.path.join(self.dir.name, "b.sqlite")
        info = cg.backup_ledger(self.path, bak)
        dest = os.path.join(self.dir.name, "r.sqlite")
        with self.assertRaises(CostBlocked):
            cg.restore_ledger(bak, dest, expect_sha256="0" * 64, clock=self.clock)
        self.assertFalse(os.path.exists(dest))
        cg.restore_ledger(bak, dest, expect_sha256=info["sha256"], clock=self.clock)
        with self.assertRaises(CostBlocked):
            cg.restore_ledger(bak, dest, expect_sha256=info["sha256"], clock=self.clock)
        self.assertIsNotNone(g)

    def test_restore_does_not_lower_the_clock_floor(self):
        g = self.g()
        bak = os.path.join(self.dir.name, "b.sqlite")
        info = cg.backup_ledger(self.path, bak)
        self.clock.t += 5 * DAY
        dest = os.path.join(self.dir.name, "r.sqlite")
        cg.restore_ledger(bak, dest, expect_sha256=info["sha256"], clock=self.clock)
        n = TGate(dest, clock=self.clock, max_inflight=3)
        self.addCleanup(n.close)
        self.assertGreaterEqual(int(n.db.execute("SELECT value FROM meta WHERE key='clock_floor'").fetchone()[0]), self.clock.t)
        self.assertIsNotNone(g)


class Items(B):
    """Provider request / batch / per-result ids make booking idempotent (asks 5-6)."""
    def batch(self, g, cid="b1", n=3):
        g.reserve_batch(cid, "pta", M, [(1000, 4000)] * n, "ap")
        g.mark_sent(cid)

    def test_same_results_collected_repeatedly_are_counted_once(self):
        g = self.g(); self.batch(g)
        items = [("res-1", 0.01), ("res-2", 0.02), ("res-3", 0.03)]
        self.assertEqual(g.record_items("b1", items), (3, 60000))
        self.assertEqual(g.record_items("b1", items), (0, 60000))
        self.assertEqual(g.finalize_items("b1", 3), 60000)
        self.assertEqual(g.finalize_items("b1", 3), 60000)      # finalizing twice books once
        self.assertEqual(g.report()["held_micro"], 60000)

    def test_crash_in_the_middle_then_resume(self):
        g = self.g(); self.batch(g)
        g.record_items("b1", [("res-1", 0.01)])
        with self.assertRaises(CostBlocked):
            g.finalize_items("b1", 3)                           # not finished: nothing booked
        self.assertEqual(g.db.execute("SELECT state FROM calls").fetchone()[0], "RESERVED")
        g.record_items("b1", [("res-1", 0.01), ("res-2", 0.02), ("res-3", 0.03)])      # the restarted collector sends all again
        self.assertEqual(g.finalize_items("b1", 3), 60000)

    def test_partial_save_failure_saves_nothing_from_that_list(self):
        g = self.g(); self.batch(g)
        with self.assertRaises(CostBlocked):
            g.record_items("b1", [("res-1", 0.01), ("res-2", -1)])
        self.assertEqual(g.items_total("b1"), (0, 0))
        g.record_items("b1", [("res-1", 0.01)])
        with self.assertRaises(CostBlocked):                    # same id, different amount: refused, first value stands
            g.record_items("b1", [("res-1", 0.02)])
        self.assertEqual(g.items_total("b1"), (1, 10000))

    def test_the_same_result_id_cannot_be_booked_under_another_call(self):
        g = self.g(max_inflight=8); self.batch(g); self.batch(g, "b2")
        g.record_items("b1", [("res-1", 0.01)])
        with self.assertRaises(CostBlocked):
            g.record_items("b2", [("res-1", 0.01)])

    def test_parallel_collectors_book_each_result_once(self):
        g = self.g(); self.batch(g, n=10)
        items = [(f"res-{i}", 0.001) for i in range(10)]
        errs = []

        def work():
            h = TGate(self.path, clock=self.clock, max_inflight=3)
            try:
                for _ in range(3):
                    h.record_items("b1", items)
            except Exception as e:                              # a busy lock is allowed; a wrong total is not
                errs.append(e)
            finally:
                h.close()
        ts = [threading.Thread(target=work) for _ in range(4)]
        [t.start() for t in ts]; [t.join() for t in ts]
        for e in errs:
            self.assertIsInstance(e, cg.CostBlocked)
        g.record_items("b1", items)
        self.assertEqual(g.items_total("b1"), (10, 10000))
        self.assertEqual(g.finalize_items("b1", 10), 10000)

    def test_finalize_of_a_pending_call_needs_a_signed_reconcile(self):
        g = self.g(); self.batch(g)
        g.record_items("b1", [("a", 0.01), ("b", 0.01), ("c", 0.01)])
        g.hold("b1", "collector died")
        with self.assertRaises(CostBlocked):
            g.finalize_items("b1", 3)
        g.reconcile("b1", 0.03, actor="user", evidence="batch result total vs Console")
        self.assertEqual(g.db.execute("SELECT actual_micro FROM calls").fetchone()[0], 30000)

    def test_items_over_the_reservation_freeze_the_project(self):
        g = self.g(); self.batch(g, n=1)
        est = g.db.execute("SELECT est_micro FROM calls").fetchone()[0]
        g.record_items("b1", [("x", (est + 1) / 1e6)])
        g.finalize_items("b1", 1)
        self.assertIsNotNone(g.db.execute("SELECT 1 FROM freezes").fetchone())


class Corrections(B):
    """Ask 7-8: the booked ledger is never edited or silently reduced; only a signed, evidenced correction row changes totals."""
    def booked(self, g):
        self.call(g, cid="k1", send=lambda c: reply(1000, 100, "k-msg"))
        return g.db.execute("SELECT actual_micro FROM calls WHERE call_id='k1'").fetchone()[0]

    def sig(self, g, cid, delta_micro):
        return fake_sig(g.ledger_id, "correct", cid, delta_micro, 1)       # signed for correction number 1 of this call

    def test_correction_adds_a_row_and_leaves_the_original(self):
        g = self.g(); act = self.booked(g)
        g.correct("k1", -0.001, actor="user", evidence="Console row 12-11 shows 0.0010 less", signature=self.sig(g, "k1", -1000))
        self.assertEqual(g.db.execute("SELECT actual_micro FROM calls WHERE call_id='k1'").fetchone()[0], act)
        self.assertEqual(g.db.execute("SELECT delta_micro FROM corrections").fetchone()[0], -1000)
        self.assertEqual(g.report()["held_micro"], act - 1000)

    def test_unsigned_without_evidence_or_below_zero_is_refused(self):
        g = self.g(); act = self.booked(g)
        for kw, d in ((dict(evidence="short", signature=self.sig(g, "k1", 1000)), 0.001),
                      (dict(evidence="Console row evidence ok", signature="nope"), 0.001),
                      (dict(evidence="Console row evidence ok", signature=self.sig(g, "k1", -(act + 1) * 1)), -(act + 1) / 1e6),
                      (dict(evidence="Console row evidence ok", signature=self.sig(g, "k1", 2000)), 0.001)):   # signed for another amount
            with self.assertRaises(CostBlocked):
                g.correct("k1", d, actor="user", **kw)
        self.assertEqual(g.db.execute("SELECT COUNT(*) FROM corrections").fetchone()[0], 0)

    def test_only_committed_calls_can_be_corrected_and_no_other_edit_api_exists(self):
        g = self.g(max_inflight=8)
        with self.assertRaises(RuntimeError):
            self.call(g, cid="p1", send=lambda c: (_ for _ in ()).throw(RuntimeError("cut")))
        with self.assertRaises(CostBlocked):
            g.correct("p1", 0.001, actor="user", evidence="Console row evidence ok", signature=self.sig(g, "p1", 1000))
        public = {n for n in dir(cg.Gate) if not n.startswith("_")}
        self.assertFalse({"edit", "update", "delete", "adjust", "set_actual", "deduct", "subtract"} & public)


if __name__ == "__main__":
    unittest.main()
