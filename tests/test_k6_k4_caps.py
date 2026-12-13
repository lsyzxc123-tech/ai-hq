"""K6 / K4 (GPT 12-11 17:17): project caps are a signed, append-only chain per project.
K6: a cap survives a month change. K4: no valid signed cap = DENY (unregistered, missing, deleted, edited, foreign).
No unsigned increase, unresolved reservations carry across months, concurrent writers cannot fork the chain.
Synthetic only: temp ledgers, fake approver key, no network."""
import calendar
import os
import sqlite3
import tempfile
import threading
import unittest

from hq_cost import costgate as cg
from hq_cost.costgate import CostBlocked
from tests.costgate_helpers import TGate, VERIFY, fake_sig

DEC1 = calendar.timegm((2026, 12, 1, 0, 0, 0)) * 1000
JAN1 = calendar.timegm((2027, 1, 1, 0, 0, 0)) * 1000
DAY = 24 * 3600 * 1000


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, "c.sqlite")
        self.clock = Clock(DEC1 + 10 * DAY)

    def gate(self, **kw):
        kw.setdefault("clock", self.clock)
        kw.setdefault("max_inflight", 8)
        kw.setdefault("require_approval", False)
        kw.setdefault("auto_caps", False)               # these tests are about the caps themselves
        g = TGate(self.path, create=not os.path.exists(self.path), **kw)
        self.addCleanup(g.close)
        return g

    def thread_gate(self, **kw):
        """A connection for ONE worker thread: opened and closed inside that thread (SQLite objects are thread-bound, and Windows
        cannot delete a ledger that is still open)."""
        kw.setdefault("clock", self.clock); kw.setdefault("max_inflight", 8)
        return TGate(self.path, require_approval=False, auto_caps=False, **kw)

    def raw(self, sql, *a):
        c = sqlite3.connect(self.path, isolation_level=None)
        try:
            return c.execute(sql, a).fetchall()
        finally:
            c.close()


class K4_DefaultDeny(Base):
    def test_unregistered_project_is_denied(self):
        g = self.gate()
        with self.assertRaises(CostBlocked):
            g.reserve("a", "newdept", "haiku", 0.01)

    def test_cap_zero_denies(self):
        g = self.gate()
        g.set_project_cap("x", "2026-12", 0)
        with self.assertRaises(CostBlocked):
            g.reserve("a", "x", "haiku", 0.01)

    def test_deleting_every_cap_row_denies(self):
        g = self.gate()
        g.set_project_cap("x", "2026-12", 5)
        g.reserve("a", "x", "haiku", 0.01)
        self.raw("DELETE FROM project_caps")
        with self.assertRaises(CostBlocked):
            g.reserve("b", "x", "haiku", 0.01)

    def test_deleting_the_latest_row_denies_instead_of_falling_back_to_a_higher_cap(self):
        g = self.gate()
        g.set_project_cap("x", "2026-12", 5)
        g.set_project_cap("x", "2026-12", 1)             # lowered later
        self.raw("DELETE FROM project_caps WHERE seq=2")
        with self.assertRaises(CostBlocked):
            g.reserve("a", "x", "haiku", 0.01)

    def test_deleting_a_middle_row_or_editing_a_cap_denies(self):
        g = self.gate()
        for v in (5, 4, 3):
            g.set_project_cap("x", "2026-12", v)
        self.raw("DELETE FROM project_caps WHERE seq=2")
        with self.assertRaises(CostBlocked):
            g.reserve("a", "x", "haiku", 0.01)
        h = self.gate()                                   # same file, new connection
        self.raw("UPDATE project_caps SET cap_micro=40000000 WHERE seq=3")
        with self.assertRaises(CostBlocked):
            h.reserve("b", "x", "haiku", 0.01)

    def test_a_cap_row_copied_from_another_ledger_does_not_count(self):
        other_path = os.path.join(self.dir.name, "o.sqlite")
        o = TGate(other_path, create=True, clock=self.clock, require_approval=False, auto_caps=False)
        self.addCleanup(o.close)
        o.set_project_cap("x", "2026-12", 5)
        src = sqlite3.connect(other_path); r = src.execute("SELECT project,seq,period,cap_micro,prev,sig FROM project_caps").fetchone(); src.close()
        g = self.gate()
        self.raw("INSERT INTO project_caps VALUES(?,?,?,?,?,?)", *r)
        self.raw("INSERT INTO meta VALUES(?,?)", "cap_head:x", "1:" + cg.Gate._cap_row_hash(
            "x", {"seq": r[1], "period": r[2], "cap_micro": r[3], "prev": r[4], "sig": r[5]}))
        with self.assertRaises(CostBlocked):
            g.reserve("a", "x", "haiku", 0.01)

    @unittest.expectedFailure
    def test_KNOWN_GAP_coordinated_edit_of_rows_and_head_by_someone_with_file_write_access(self):
        """Not closed locally: rows + head both rolled back together look like an older, valid state. Needs the trusted external
        head (design plan/K4K6_방지설계 §3); until then the file must stay root/owner-only (C3/C4 checks)."""
        g = self.gate()
        g.set_project_cap("x", "2026-12", 5)
        g.set_project_cap("x", "2026-12", 1)
        self.raw("DELETE FROM project_caps WHERE seq=2")
        first = self.raw("SELECT project,seq,period,cap_micro,prev,sig FROM project_caps")[0]
        self.raw("UPDATE meta SET value=? WHERE key='cap_head:x'", "1:" + cg.Gate._cap_row_hash(
            "x", {"seq": first[1], "period": first[2], "cap_micro": first[3], "prev": first[4], "sig": first[5]}))
        g.reserve("a", "x", "haiku", 0.9)
        with self.assertRaises(CostBlocked):              # the lowered cap of 1 must still apply
            g.reserve("b", "x", "haiku", 0.9)


class K6_CapSurvivesMonthChange(Base):
    def test_cap_holds_in_the_next_month_and_after_a_year(self):
        g = self.gate()
        g.set_project_cap("x", "2026-12", 1)
        g.reserve("a", "x", "haiku", 0.9); g.mark_sent("a"); g.commit("a", 0.9)
        self.clock.t = JAN1 + DAY
        g.reserve("b", "x", "haiku", 0.9)
        with self.assertRaises(CostBlocked):
            g.reserve("c", "x", "haiku", 0.2)              # the 1.0 cap still applies in January
        self.clock.t = JAN1 + 300 * DAY
        with self.assertRaises(CostBlocked):
            g.reserve("d", "x", "haiku", 0.99)

    def test_inheritance_never_raises_a_cap(self):
        g = self.gate()
        g.set_project_cap("x", "2026-12", 1)
        self.clock.t = JAN1 + DAY
        with self.assertRaises(CostBlocked):
            cg.Gate.set_project_cap(g, "x", "2027-01", 9)              # no signature
        with self.assertRaises(CostBlocked):
            cg.Gate.set_project_cap(g, "x", "2027-01", 9, signature="sig:forged")
        g.reserve("a", "x", "haiku", 0.9)
        with self.assertRaises(CostBlocked):
            g.reserve("b", "x", "haiku", 0.9)
        g.set_project_cap("x", "2027-01", 3)                            # a signed row raises it, from that month only
        g.reserve("c", "x", "haiku", 0.9)

    def test_a_future_dated_row_does_not_apply_yet_and_an_old_cap_does(self):
        g = self.gate()
        g.set_project_cap("x", "2026-12", 1)
        g.set_project_cap("x", "2027-03", 9)
        g.reserve("a", "x", "haiku", 0.9)
        with self.assertRaises(CostBlocked):
            g.reserve("b", "x", "haiku", 0.9)

    def test_the_global_ceiling_and_project_cap_both_hold(self):
        g = self.gate()
        with self.assertRaises(CostBlocked):
            g.set_project_cap("x", "2026-12", 51)           # above the code ceiling, even if signed
        g.set_project_cap("x", "2026-12", 50)
        g.set_project_cap("y", "2026-12", 50)
        g.reserve("a", "x", "opus", 0.9)
        g2 = self.gate(cap_micro=1_000_000)
        with self.assertRaises(CostBlocked):
            g2.reserve("b", "y", "opus", 0.2)               # the lower global cap still wins

    def test_unresolved_reservations_of_last_month_still_count_for_the_project(self):
        g = self.gate()
        g.set_project_cap("x", "2026-12", 1)
        self.clock.t = JAN1 - DAY
        g.reserve("a", "x", "haiku", 0.8)                   # RESERVED, never settled
        self.clock.t = JAN1 + 3600_000
        with self.assertRaises(CostBlocked):
            g.reserve("b", "x", "haiku", 0.3)
        g.set_project_cap("y", "2026-12", 1)
        g.reserve("c", "y", "haiku", 0.3)                   # other projects are unaffected

    def test_boundary_ms_between_december_and_january(self):
        g = self.gate()
        g.set_project_cap("x", "2026-12", 1)
        self.clock.t = JAN1 - 1
        g.reserve("a", "x", "haiku", 0.6)
        self.clock.t = JAN1
        with self.assertRaises(CostBlocked):
            g.reserve("b", "x", "haiku", 0.6)


class K6_Concurrency(Base):
    def test_two_writers_cannot_fork_the_chain(self):
        g = self.gate()
        g.set_project_cap("x", "2026-12", 5)
        sigs = {v: fake_sig(g.ledger_id, "project_cap", *g.cap_fields("x", "2026-12", v)) for v in (3, 2)}   # both signed for seq 2
        out = []

        def w(v):
            h = self.thread_gate()
            try:
                cg.Gate.set_project_cap(h, "x", "2026-12", v, signature=sigs[v]); out.append(("ok", v))
            except CostBlocked:
                out.append(("blocked", v))
            finally:
                h.close()
        ts = [threading.Thread(target=w, args=(v,)) for v in (3, 2)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(sorted(o[0] for o in out), ["blocked", "ok"])
        self.assertEqual(len(g._cap_chain("x")), 2)         # one winner, chain intact

    def test_parallel_reserves_at_the_cap_let_exactly_the_allowed_number_through(self):
        g = self.gate(max_inflight=8)
        g.set_project_cap("x", "2026-12", 0.5)
        res = []

        def r(i):
            h = self.thread_gate()
            try:
                h.reserve(f"c{i}", "x", "haiku", 0.1); res.append(True)
            except CostBlocked:
                res.append(False)
            finally:
                h.close()
        ts = [threading.Thread(target=r, args=(i,)) for i in range(8)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(sum(res), 5)

    def test_reserving_while_a_cap_is_being_lowered_never_exceeds_either_cap(self):
        g = self.gate(max_inflight=8)
        g.set_project_cap("x", "2026-12", 1)
        g.reserve("a", "x", "haiku", 0.6)
        g.set_project_cap("x", "2026-12", 0.5)              # now below what is already held
        with self.assertRaises(CostBlocked):
            g.reserve("b", "x", "haiku", 0.01)


class K6_ValidExistingStateIsNotBlocked(Base):
    def test_signed_cap_with_calls_commits_and_reports_normally(self):
        g = self.gate()
        g.set_project_cap("x", "2026-12", 2)
        g.reserve("a", "x", "haiku", 0.5)
        g.mark_sent("a")
        g.commit("a", 0.4)
        g.reserve("b", "x", "haiku", 0.9)
        g.reserve("b2", "x", "haiku", 0.6)
        self.assertEqual(g.report()["projects"]["x"]["COMMITTED"], 400_000)

    def test_two_connections_and_a_reopen_see_the_same_valid_chain(self):
        g = self.gate()
        g.set_project_cap("x", "2026-12", 2)
        g.set_project_cap("x", "2027-01", 3)
        h = self.gate()
        self.assertEqual([r["cap_micro"] for r in h._cap_chain("x")], [2_000_000, 3_000_000])


class K6_RestoreAndMigrate(Base):
    def test_restore_voids_caps_and_denies_until_resigned(self):
        g = self.gate()
        g.set_project_cap("x", "2026-12", 2)
        bak = os.path.join(self.dir.name, "b.sqlite"); dst = os.path.join(self.dir.name, "r.sqlite")
        cg.backup_ledger(self.path, bak)
        cg.restore_ledger(bak, dst, expect_sha256=cg._sha256_file(bak), clock=self.clock)
        r = TGate(dst, clock=self.clock, require_approval=False, auto_caps=False)
        self.addCleanup(r.close)
        with self.assertRaises(CostBlocked):
            r.reserve("a", "x", "haiku", 0.01)
        r.set_project_cap("x", "2026-12", 2)
        r.reserve("a", "x", "haiku", 0.01)

    def test_v5_unsigned_caps_are_dropped_by_migrate_and_the_project_is_denied(self):
        db = sqlite3.connect(self.path, isolation_level=None)
        for s in cg._SCHEMA:
            if "project_caps" in s:
                s = "CREATE TABLE project_caps (project TEXT NOT NULL, period TEXT NOT NULL, cap_micro INTEGER NOT NULL, PRIMARY KEY(project, period))"
            db.execute(s)
        for k, v in (("schema_version", "5"), ("cap_micro", "50000000"), ("clock_floor", str(self.clock())), ("ledger_id", "abc"),
                     ("max_inflight", "1"), ("lease_ms", "1800000"), ("stale_ms", "604800000")):
            db.execute("INSERT INTO meta VALUES(?,?)", (k, v))
        db.execute("INSERT INTO project_caps VALUES('x','2026-12',9000000)")
        M = "claude-haiku-5-5"
        for cid, st, est, act, sent in (("a", "COMMITTED", 2000, 1500, 1), ("b", "PENDING", 4000, None, 1), ("c", "RESERVED", 3000, None, 0)):
            db.execute("INSERT INTO calls(call_id,project,model,period,est_micro,actual_micro,state,sent,reserved_ms,beat_ms) VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (cid, "x", M, cg.period_of(self.clock()), est, act, st, sent, self.clock(), self.clock()))
        db.close()
        r = cg.migrate(self.path, os.path.join(self.dir.name, "bak.sqlite"), clock=self.clock)
        self.assertEqual((r["from"], r["to"]), (5, 6))
        self.assertEqual((r["calls"], r["pending"], r["reserved"]), (3, 1, 1))        # costs, reservations and PENDING survive
        bak = sqlite3.connect(os.path.join(self.dir.name, "bak.sqlite"))
        self.assertEqual(bak.execute("SELECT cap_micro FROM project_caps").fetchone()[0], 9_000_000)   # the backup still shows the old cap
        bak.close()
        g = self.gate()
        self.assertIn("9000000", g.db.execute("SELECT detail FROM audit WHERE op='migrate_caps_dropped'").fetchone()[0])   # and so does the audit log
        self.assertEqual(g.report()["by_state"]["PENDING"]["micro"], 4000)
        with self.assertRaises(CostBlocked):
            g.reserve("a", "x", "haiku", 0.01)


class F2_SendTimeCapRecheck(Base):
    def test_cap_lowered_to_zero_after_reserve_blocks_the_send_and_the_call_can_be_released(self):
        g = self.gate()
        g.set_project_cap("x", "2026-12", 5)
        g.reserve("a", "x", "haiku", 0.5)
        g.set_project_cap("x", "2026-12", 0)
        with self.assertRaises(CostBlocked):
            g.mark_sent("a")
        self.assertEqual(g.db.execute("SELECT state, sent FROM calls WHERE call_id='a'").fetchone()[:], ("RESERVED", 0))
        g.release_unsent("a")                              # an unsent reservation is given back by the caller, never silently
        self.assertEqual(g.db.execute("SELECT state FROM calls WHERE call_id='a'").fetchone()[0], "RELEASED")

    def test_a_lowered_cap_that_still_covers_the_reservation_lets_it_go(self):
        g = self.gate()
        g.set_project_cap("x", "2026-12", 5)
        g.reserve("a", "x", "haiku", 0.5)
        g.set_project_cap("x", "2026-12", 0.5)
        g.mark_sent("a")

    def test_an_already_sent_call_keeps_being_tracked_and_is_not_released_by_a_new_cap(self):
        g = self.gate()
        g.set_project_cap("x", "2026-12", 5)
        g.reserve("a", "x", "haiku", 0.5)
        g.mark_sent("a")
        g.set_project_cap("x", "2026-12", 0)
        g.commit("a", 0.4)                                 # the result still lands and is counted
        self.assertEqual(g.report()["projects"]["x"]["COMMITTED"], 400_000)
        with self.assertRaises(CostBlocked):
            g.reserve("b", "x", "haiku", 0.1)              # and the new cap now blocks anything new

    def test_sent_call_with_unknown_result_stays_pending_after_the_cap_drops(self):
        g = self.gate()
        g.set_project_cap("x", "2026-12", 5)
        g.reserve("a", "x", "haiku", 0.5)
        g.mark_sent("a")
        g.hold("a", "timeout")
        g.set_project_cap("x", "2026-12", 0)
        self.assertEqual(g.db.execute("SELECT state FROM calls WHERE call_id='a'").fetchone()[0], "PENDING")
        with self.assertRaises(CostBlocked):
            g.release_unsent("a")                          # no automatic release of an unknown result

    def test_deleting_the_cap_chain_after_reserve_blocks_the_send(self):
        g = self.gate()
        g.set_project_cap("x", "2026-12", 5)
        g.reserve("a", "x", "haiku", 0.5)
        self.raw("DELETE FROM project_caps")
        with self.assertRaises(CostBlocked):
            g.mark_sent("a")

    def test_lowering_the_cap_while_a_send_is_in_flight_never_sends_after_the_lowering(self):
        for _ in range(15):
            self.setUp()
            g = self.gate()
            g.set_project_cap("x", "2026-12", 5)
            g.reserve("a", "x", "haiku", 0.5)
            sig = fake_sig(g.ledger_id, "project_cap", *g.cap_fields("x", "2026-12", 0))
            res = {}

            def send():
                h = self.thread_gate()
                try:
                    h.mark_sent("a"); res["send"] = True
                except CostBlocked:
                    res["send"] = False
                finally:
                    h.close()

            def lower():
                h = self.thread_gate()
                try:
                    cg.Gate.set_project_cap(h, "x", "2026-12", 0, signature=sig)
                finally:
                    h.close()
            ts = [threading.Thread(target=send), threading.Thread(target=lower)]
            [t.start() for t in ts]; [t.join() for t in ts]
            row = g.db.execute("SELECT state, sent FROM calls WHERE call_id='a'").fetchone()
            self.assertEqual(row["sent"], 1 if res["send"] else 0)      # no half state
            self.assertEqual(len(g._cap_chain("x")), 2)                  # the lowering always landed
            if not res["send"]:
                self.assertEqual(row["state"], "RESERVED")
            g.close()


class F3_TamperEachWayOnAValidChain(Base):
    def _g(self):
        g = self.gate()
        g.set_project_cap("x", "2026-12", 5)
        return g

    def test_single_amount_change_on_a_one_row_chain_is_detected(self):
        g = self._g()
        self.raw("UPDATE project_caps SET cap_micro=cap_micro+1 WHERE seq=1")
        with self.assertRaises(CostBlocked):
            g.reserve("a", "x", "haiku", 0.01)

    def test_period_change_is_detected(self):
        g = self._g()
        self.raw("UPDATE project_caps SET period='2000-01' WHERE seq=1")
        with self.assertRaises(CostBlocked):
            g.reserve("a", "x", "haiku", 0.01)

    def test_signature_swap_between_rows_is_detected(self):
        g = self._g()
        g.set_project_cap("x", "2026-12", 4)
        a, b = [r[0] for r in self.raw("SELECT sig FROM project_caps ORDER BY seq")]
        self.raw("UPDATE project_caps SET sig=? WHERE seq=1", b)
        self.raw("UPDATE project_caps SET sig=? WHERE seq=2", a)
        with self.assertRaises(CostBlocked):
            g.reserve("a", "x", "haiku", 0.01)

    def test_a_valid_chain_is_not_blocked_by_any_of_these_checks(self):
        g = self._g()
        g.set_project_cap("x", "2026-12", 4)
        g.reserve("a", "x", "haiku", 0.5)

    def test_cap_lowering_races_real_parallel_reservations(self):
        g = self.gate(max_inflight=8)
        g.set_project_cap("x", "2026-12", 1)
        sig = fake_sig(g.ledger_id, "project_cap", *g.cap_fields("x", "2026-12", 0.3))
        ok = []

        def r(i):
            h = self.thread_gate()
            try:
                h.reserve(f"c{i}", "x", "haiku", 0.1); ok.append(i)
            except CostBlocked:
                pass
            finally:
                h.close()

        def lower():
            h = self.thread_gate()
            try:
                cg.Gate.set_project_cap(h, "x", "2026-12", 0.3, signature=sig)
            finally:
                h.close()
        ts = [threading.Thread(target=r, args=(i,)) for i in range(8)] + [threading.Thread(target=lower)]
        [t.start() for t in ts]; [t.join() for t in ts]
        rows = g.db.execute("SELECT id, op FROM audit WHERE op IN ('reserve','project_cap') ORDER BY id").fetchall()
        lowered_at = [r["id"] for r in rows if r["op"] == "project_cap"][-1]
        before = sum(1 for r in rows if r["op"] == "reserve" and r["id"] < lowered_at)
        after = sum(1 for r in rows if r["op"] == "reserve" and r["id"] > lowered_at)
        self.assertLessEqual(after, max(0, 3 - before))      # nothing beyond the lowered cap was reserved after the lowering


class F3_DefaultDenyIsNotHiddenByTheTestHelper(Base):
    def test_the_production_gate_has_no_auto_cap_and_denies(self):
        import inspect
        self.assertNotIn("auto_caps", inspect.getsource(cg))
        class Real(cg.Gate):
            require_approval = False
        g = Real(self.path, create=True, clock=self.clock, grant_verifier=VERIFY)
        self.addCleanup(g.close)
        with self.assertRaises(CostBlocked):
            g._reserve("a", "anything", "haiku", 0.01)


class F1_CliWithARealKey(Base):
    """The CLI path with real Ed25519: first cap, lower, raise, rerun; wrong key and no key refused. No unverified path."""

    def setUp(self):
        super().setUp()
        import base64, hashlib
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives import serialization as ser
        self.key = Ed25519PrivateKey.generate()
        raw = self.key.public_key().public_bytes(ser.Encoding.Raw, ser.PublicFormat.Raw)
        self.pub = os.path.join(self.dir.name, "approver.pub")
        with open(self.pub, "w", encoding="ascii") as f:
            f.write(base64.b64encode(raw).decode() + " ref cmsg_TEST\n")
        self.fp = hashlib.sha256(raw).hexdigest()[:16]
        self.b64 = base64.b64encode
        g = cg.Gate(self.path, create=True)                # real clock, real layout; no verifier: it only creates the file
        g.close()
        self.period = cg.period_of(int(__import__("time").time() * 1000))
        old = os.environ.get("HQ_APPROVER_FP")
        os.environ["HQ_APPROVER_FP"] = self.fp
        self.addCleanup(lambda: os.environ.pop("HQ_APPROVER_FP", None) if old is None else os.environ.__setitem__("HQ_APPROVER_FP", old))

    def cli(self, *argv):
        import contextlib, io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cg._main(list(argv))
        return out.getvalue().strip()

    def sign(self, text):
        return self.b64(self.key.sign(text.encode("utf-8"))).decode()

    def set_cap(self, usd, pub=None):
        msg = self.cli("message", "--db", self.path, "--pub", pub or self.pub, "project_cap", "pta", self.period, str(usd))
        self.cli("cap", self.path, "pta", self.period, str(usd), "--actor", "u", "--evidence", "card", "--sig", self.sign(msg), "--pub", pub or self.pub)

    def test_first_lower_raise_and_rerun(self):
        self.set_cap(5)
        self.set_cap(1)
        self.set_cap(3)
        g = cg.Gate(self.path, grant_verifier=cg._verifier_from_files(self.pub))
        self.addCleanup(g.close)
        self.assertEqual([r["cap_micro"] for r in g._cap_chain("pta")], [5_000_000, 1_000_000, 3_000_000])
        self.set_cap(2)                                        # rerun after the chain exists
        self.assertEqual(len(g._cap_chain("pta")), 4)

    def test_message_without_a_pub_key_is_refused(self):
        with self.assertRaises(cg.CostBlocked):
            self.cli("message", "--db", self.path, "project_cap", "pta", self.period, "1")

    def test_wrong_key_or_fingerprint_is_refused_on_message_and_cap(self):
        self.set_cap(5)
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives import serialization as ser
        other = os.path.join(self.dir.name, "other.pub")
        raw = Ed25519PrivateKey.generate().public_key().public_bytes(ser.Encoding.Raw, ser.PublicFormat.Raw)
        with open(other, "w", encoding="ascii") as f:
            f.write(__import__("base64").b64encode(raw).decode() + " ref cmsg_X\n")
        with self.assertRaises(cg.CostBlocked):                # fingerprint does not match the pin
            self.cli("message", "--db", self.path, "--pub", other, "project_cap", "pta", self.period, "1")
        os.environ["HQ_APPROVER_FP"] = "0" * 16
        with self.assertRaises(cg.CostBlocked):
            self.cli("message", "--db", self.path, "--pub", self.pub, "project_cap", "pta", self.period, "1")

    def test_a_signature_by_another_key_is_refused(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        msg = self.cli("message", "--db", self.path, "--pub", self.pub, "project_cap", "pta", self.period, "1")
        bad = self.b64(Ed25519PrivateKey.generate().sign(msg.encode())).decode()
        with self.assertRaises(cg.CostBlocked):
            self.cli("cap", self.path, "pta", self.period, "1", "--actor", "u", "--evidence", "c", "--sig", bad, "--pub", self.pub)


if __name__ == "__main__":
    unittest.main()
