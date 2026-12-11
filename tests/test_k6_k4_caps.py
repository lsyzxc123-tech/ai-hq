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
        db.close()
        r = cg.migrate(self.path, os.path.join(self.dir.name, "bak.sqlite"), clock=self.clock)
        self.assertEqual((r["from"], r["to"]), (5, 6))
        g = self.gate()
        with self.assertRaises(CostBlocked):
            g.reserve("a", "x", "haiku", 0.01)


if __name__ == "__main__":
    unittest.main()
