"""V4 (GPT 12-11 18:37): a clock stepped back inside the 5-minute tolerance across a month boundary must not hide the newer month's spend.
Synthetic, temp ledgers. (The per-project variant belongs after #235: caps carry across months only there.)"""
import calendar
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest

from hq_cost import costgate as cg
from hq_cost.costgate import CostBlocked
from tests.costgate_helpers import TGate

JAN1 = calendar.timegm((2027, 1, 1, 0, 0, 0)) * 1000


class V4(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.t = JAN1 + 120_000
        self.g = TGate(os.path.join(self.dir.name, "c.sqlite"), create=True, clock=lambda: self.t, require_approval=False, max_inflight=8)
        self.addCleanup(self.g.close)

    def spend_in_january(self):
        self.g.reserve("a", "x", "haiku", 0.9); self.g.mark_sent("a"); self.g.commit("a", 0.9)

    def test_global_month_cap_also_holds_across_the_step_back(self):
        g = TGate(os.path.join(self.dir.name, "g.sqlite"), create=True, clock=lambda: self.t, require_approval=False, cap_micro=1_000_000)
        self.addCleanup(g.close)
        g.reserve("a", "x", "haiku", 0.9); g.mark_sent("a"); g.commit("a", 0.9)
        self.t = JAN1 - 120_000
        with self.assertRaises(CostBlocked):
            g.reserve("b", "y", "haiku", 0.9)

    def test_beyond_tolerance_is_still_refused_by_the_clock_rule(self):
        self.spend_in_january()
        self.t = JAN1 + 120_000 - 6 * 60_000
        with self.assertRaises(CostBlocked):
            self.g.reserve("b", "x", "haiku", 0.1)

    def test_normal_forward_time_and_a_small_step_back_inside_one_month_are_not_blocked(self):
        self.t = JAN1 + 10 * 24 * 3600 * 1000
        self.g.reserve("a", "x", "haiku", 0.4)
        self.t -= 60_000                                           # one minute back, same month
        self.g.reserve("b", "x", "haiku", 0.4)
        self.assertEqual(cg.period_of(self.t), "2027-01")

    def test_the_month_of_a_reservation_is_the_floors_month(self):
        self.spend_in_january()
        self.t = JAN1 - 60_000
        self.assertEqual(self.g._period(self.t), "2027-01")


class V4_Invariants(unittest.TestCase):
    """GPT 18:54: one effective accounting period for every cost path (reserve, mark_sent, report), checked as invariants."""
    MIN = 60_000

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, "c.sqlite")
        self.t = JAN1 + 2 * self.MIN
        self.g = self.open()

    def open(self, **kw):
        g = TGate(self.path, create=not os.path.exists(self.path), clock=lambda: self.t, require_approval=False, max_inflight=8, **kw)
        self.addCleanup(g.close)
        return g

    def jan_spend(self, g=None, cid="a", usd=0.9):
        g = g or self.g
        g.reserve(cid, "x", "haiku", usd); g.mark_sent(cid); g.commit(cid, usd)

    def test_reserve_mark_sent_and_report_use_the_same_period_after_a_step_back(self):
        self.g.set_project_cap("x", "2026-12", 5)
        self.jan_spend()
        self.t = JAN1 - 2 * self.MIN
        self.g.reserve("b", "x", "haiku", 0.1)
        self.g.mark_sent("b")
        self.assertEqual(self.g.db.execute("SELECT period FROM calls WHERE call_id='b'").fetchone()[0], "2027-01")
        self.assertEqual(self.g.report()["period"], "2027-01")

    def test_december_january_december_and_repeated_rewinds_never_reopen_december(self):
        self.g.set_project_cap("x", "2026-12", 1)
        self.jan_spend()
        for _ in range(5):                                          # 5 rounds of: forward over the boundary, back inside the tolerance
            self.t = JAN1 + self.MIN
            self.t = JAN1 - 3 * self.MIN
            with self.assertRaises(CostBlocked):
                self.g.reserve(f"r{_}", "x", "haiku", 0.5)

    def test_tolerance_edge_exactly_5_minutes_is_allowed_and_one_ms_more_is_refused(self):
        floor = self.t
        self.t = floor - cg.CLOCK_TOLERANCE_MS
        self.g.set_project_cap("x", "2026-12", 5)
        self.g.reserve("a", "x", "haiku", 0.1)
        self.t = floor - cg.CLOCK_TOLERANCE_MS - 1
        with self.assertRaises(CostBlocked):
            self.g.reserve("b", "x", "haiku", 0.1)

    def test_future_applying_cap_and_a_step_back_combine_safely(self):
        self.g.set_project_cap("x", "2026-12", 5)
        self.g.set_project_cap("x", "2027-01", 1)                  # lowers from January on
        self.jan_spend()
        self.t = JAN1 - 2 * self.MIN                                # clock says December, floor says January
        with self.assertRaises(CostBlocked):
            self.g.reserve("b", "x", "haiku", 0.5)                  # the January cap (1) applies, not December's 5

    def test_unresolved_december_reservations_still_carry_into_the_effective_january(self):
        self.t = JAN1 - 20 * self.MIN
        g = TGate(os.path.join(self.dir.name, "dec.sqlite"), create=True, clock=lambda: self.t, require_approval=False, max_inflight=8)
        self.addCleanup(g.close)
        g.set_project_cap("x", "2026-12", 1)
        g.reserve("old", "x", "haiku", 0.8)                         # RESERVED in December, never settled
        self.t = JAN1 + 2 * self.MIN
        with self.assertRaises(CostBlocked):
            g.reserve("b", "x", "haiku", 0.4)
        self.t = JAN1 - 2 * self.MIN
        with self.assertRaises(CostBlocked):
            g.reserve("c", "x", "haiku", 0.4)

    def test_a_process_restart_keeps_the_clock_floor(self):
        self.g.set_project_cap("x", "2026-12", 1)
        self.jan_spend()
        self.g.close()
        g2 = self.open()                                            # new connection, same file
        self.t = JAN1 - 2 * self.MIN
        with self.assertRaises(CostBlocked):
            g2.reserve("b", "x", "haiku", 0.5)

    def test_a_restore_keeps_the_clock_floor(self):
        self.g.set_project_cap("x", "2026-12", 1)
        self.jan_spend()
        bak = os.path.join(self.dir.name, "b.sqlite"); dst = os.path.join(self.dir.name, "r.sqlite")
        cg.backup_ledger(self.path, bak)
        cg.restore_ledger(bak, dst, expect_sha256=cg._sha256_file(bak), clock=lambda: self.t)
        r = TGate(dst, clock=lambda: self.t, require_approval=False, auto_caps=False)
        self.addCleanup(r.close)
        r.set_project_cap("x", "2026-12", 1)
        self.t = JAN1 - 2 * self.MIN
        self.assertEqual(r._period(self.t), "2027-01")
        with self.assertRaises(CostBlocked):
            r.reserve("b", "x", "haiku", 0.5)                       # January's committed spend came with the backup

    def test_an_explicit_report_period_is_the_one_asked_for(self):
        self.g.set_project_cap("x", "2026-12", 5)
        self.jan_spend()
        self.t = JAN1 - 2 * self.MIN
        self.assertEqual(self.g.report("2026-12")["period"], "2026-12")        # reporting a past month stays possible
        self.assertEqual(self.g.report()["held_micro"], 900_000)             # the default view is the month being charged


class V4b_RefusedCallsKeepTheObservedTime(unittest.TestCase):
    """GPT 19:01: the clock floor was updated inside the reservation transaction, so a REFUSED call rolled it back and a later
    step back to the older month looked fine. The observed time must survive every refusal path."""
    MIN = 60_000

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, "c.sqlite")
        self.t = JAN1 - 2 * self.MIN                                  # 12-31 23:58
        self.g = self.open(max_inflight=8)
        self.g.set_project_cap("x", "2026-12", 5)
        self.g.set_project_cap("x", "2027-01", 0)                    # January: nothing allowed

    def open(self, clock=None, **kw):
        kw.setdefault("require_approval", False)
        g = TGate(self.path, create=not os.path.exists(self.path), clock=clock or (lambda: self.t), **kw)
        self.addCleanup(g.close)
        return g

    def floor(self, g=None):
        return int((g or self.g).db.execute("SELECT value FROM meta WHERE key='clock_floor'").fetchone()[0])

    def assert_back_is_blocked(self, g=None, cid="back"):
        self.t = JAN1 - 2 * self.MIN
        with self.assertRaises(CostBlocked):
            (g or self.g).reserve(cid, "x", "haiku", 0.5)

    def test_cap_refusal_keeps_the_floor_and_a_step_back_stays_blocked(self):
        self.g.reserve("dec", "x", "haiku", 0.5)
        self.t = JAN1 + 2 * self.MIN
        with self.assertRaises(CostBlocked):
            self.g.reserve("jan", "x", "haiku", 0.5)
        self.assertEqual(self.floor(), JAN1 + 2 * self.MIN)                # the stored value itself, not just the outcome
        self.assert_back_is_blocked()

    def test_approval_refusal_then_step_back(self):
        g = self.open(require_approval=True)
        self.t = JAN1 + 2 * self.MIN
        with self.assertRaises(CostBlocked):
            g._reserve("jan", "x", "haiku", 0.1, "no-such-approval")
        self.assertEqual(self.floor(g), JAN1 + 2 * self.MIN)
        self.assert_back_is_blocked(g)

    def test_concurrency_limit_refusal_then_step_back(self):
        g = self.open(max_inflight=1)
        g.reserve("open", "x", "haiku", 0.1)                               # occupies the only slot (RESERVED)
        self.t = JAN1 + 2 * self.MIN
        with self.assertRaises(CostBlocked):
            g.reserve("jan", "x", "haiku", 0.1)
        self.assertEqual(self.floor(g), JAN1 + 2 * self.MIN)
        self.assert_back_is_blocked(g)

    def test_mark_sent_refusal_then_step_back(self):
        self.g.reserve("dec", "x", "haiku", 0.5)
        self.t = JAN1 + 2 * self.MIN
        with self.assertRaises(CostBlocked):
            self.g.mark_sent("dec")                                        # January cap 0 refuses the send
        self.assertEqual(self.floor(), JAN1 + 2 * self.MIN)
        self.t = JAN1 - 2 * self.MIN
        with self.assertRaises(CostBlocked):
            self.g.mark_sent("dec")

    def test_restart_right_after_a_refusal_keeps_the_floor(self):
        self.t = JAN1 + 2 * self.MIN
        with self.assertRaises(CostBlocked):
            self.g.reserve("jan", "x", "haiku", 0.5)
        self.g.close()
        g2 = self.open()
        self.assertEqual(self.floor(g2), JAN1 + 2 * self.MIN)
        self.assert_back_is_blocked(g2)

    def test_two_connections_across_the_boundary_in_parallel(self):
        for round_ in range(10):
            path = os.path.join(self.dir.name, f"p{round_}.sqlite")
            ta, tb = [JAN1 + 2 * self.MIN], [JAN1 - 2 * self.MIN]
            first = TGate(path, create=True, clock=lambda: tb[0], require_approval=False, auto_caps=False, max_inflight=8)
            first.set_project_cap("x", "2026-12", 5); first.set_project_cap("x", "2027-01", 0)
            first.close()

            def jan():
                h = TGate(path, clock=lambda: ta[0], require_approval=False, auto_caps=False, max_inflight=8)
                try:
                    h.reserve("j", "x", "haiku", 0.5)
                except CostBlocked:
                    pass
                finally:
                    h.close()

            def dec():
                h = TGate(path, clock=lambda: tb[0], require_approval=False, auto_caps=False, max_inflight=8)
                try:
                    h.reserve("d", "x", "haiku", 0.5)
                except CostBlocked:
                    pass
                finally:
                    h.close()
            ts = [threading.Thread(target=jan), threading.Thread(target=dec)]
            [t.start() for t in ts]; [t.join() for t in ts]
            h = TGate(path, clock=lambda: tb[0], require_approval=False, auto_caps=False, max_inflight=8)
            try:
                with self.assertRaises(CostBlocked, msg=f"round {round_}"):
                    h.reserve("late", "x", "haiku", 0.5)                    # whoever won the race, December is closed afterwards
            finally:
                h.close()

    def test_an_absurd_future_clock_is_remembered_and_fails_closed(self):
        """Recorded behavior, not a fix: a clock far in the future raises the floor for good. The gate then refuses (fail closed)
        until real time catches up or a human acts. Availability cost; a signed floor-reset action is an open design item."""
        self.t = JAN1 + 400 * 24 * 3600 * 1000
        with self.assertRaises(CostBlocked):
            self.g.reserve("future", "x", "haiku", 0.1)
        self.assertEqual(self.floor(), self.t)
        self.t = JAN1 + 2 * self.MIN
        with self.assertRaisesRegex(CostBlocked, "clock moved backwards"):
            self.g.reserve("normal", "y", "haiku", 0.1)

    def test_a_refusal_never_moves_the_floor_backwards(self):
        self.t = JAN1 + 2 * self.MIN
        with self.assertRaises(CostBlocked):
            self.g.reserve("jan", "x", "haiku", 0.5)
        self.t = JAN1 - 20 * self.MIN                                      # far back: refused by the clock rule
        with self.assertRaises(CostBlocked):
            self.g.reserve("old", "x", "haiku", 0.5)
        self.assertEqual(self.floor(), JAN1 + 2 * self.MIN)


class V4cd_ObserveBeforeDecide(unittest.TestCase):
    """GPT 19:13: no window between 'time seen' and 'time stored' (V4c), and no swallowed save errors (V4d).
    The floor is stored in its own committed transaction BEFORE anything is decided, and any failure there refuses the call."""
    MIN = 60_000

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, "c.sqlite")
        self.t = JAN1 - 2 * self.MIN
        self.g = self.open()
        self.g.set_project_cap("x", "2026-12", 5)
        self.g.set_project_cap("x", "2027-01", 0)

    def open(self, clock=None, **kw):
        g = TGate(self.path, create=not os.path.exists(self.path), clock=clock or (lambda: self.t), require_approval=False,
                  auto_caps=False, max_inflight=8, **kw)
        self.addCleanup(g.close)
        return g

    def floor(self):
        c = sqlite3.connect(self.path)
        try:
            return c.execute("SELECT value FROM meta WHERE key='clock_floor'").fetchone()
        finally:
            c.close()

    def child(self, body):
        code = ("import os, sys\nsys.path.insert(0, %r)\nfrom hq_cost import costgate as cg\nfrom tests.costgate_helpers import TGate\n"
                "g = TGate(%r, clock=lambda: %d, require_approval=False, auto_caps=False)\n" % (os.getcwd(), self.path, JAN1 + 2 * self.MIN)) + body
        return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)

    # ---- V4c: kill points ----
    def test_kill_right_after_the_floor_is_stored_before_the_decision(self):
        r = self.child("real = g._observe\ndef k(now):\n    real(now); os._exit(9)\ng._observe = k\ng.reserve('jan', 'x', 'haiku', 0.5)\n")
        self.assertEqual(r.returncode, 9)
        self.assertEqual(int(self.floor()[0]), JAN1 + 2 * self.MIN)         # durable although nothing was decided
        self.t = JAN1 - 2 * self.MIN
        with self.assertRaises(CostBlocked):
            self.open().reserve("back", "x", "haiku", 0.5)

    def test_kill_before_the_floor_commit_leaves_no_decision_behind(self):
        r = self.child("db = g.db\nclass W:\n    def __getattr__(s, n): return getattr(db, n)\n"
                       "    def execute(s, sql, *a):\n        if sql == 'COMMIT': os._exit(9)\n        return db.execute(sql, *a)\n"
                       "g.db = W()\ng.reserve('jan', 'x', 'haiku', 0.5)\n")
        self.assertEqual(r.returncode, 9)
        c = sqlite3.connect(self.path)
        n = c.execute("SELECT COUNT(*) FROM calls").fetchone()[0]
        c.close()
        self.assertEqual(n, 0)                                              # nothing was reserved on the unstored time
        self.assertLess(int(self.floor()[0]), JAN1)                         # and the floor is simply still December: consistent

    def test_kill_after_a_refusal_still_keeps_the_floor(self):
        r = self.child("db = g.db\nclass W:\n    def __getattr__(s, n): return getattr(db, n)\n"
                       "    def execute(s, sql, *a):\n        r = db.execute(sql, *a)\n        if sql == 'ROLLBACK': os._exit(9)\n        return r\n"
                       "g.db = W()\ng.reserve('jan', 'x', 'haiku', 0.5)\n")
        self.assertEqual(r.returncode, 9)                                   # killed exactly at the old gap (right after ROLLBACK)
        self.assertEqual(int(self.floor()[0]), JAN1 + 2 * self.MIN)
        self.t = JAN1 - 2 * self.MIN
        with self.assertRaises(CostBlocked):
            self.open().reserve("back", "x", "haiku", 0.5)

    # ---- V4d: failures of the floor save are refusals ----
    def _break(self, g, trigger, exc):
        db = g.db

        class W:
            armed = True

            def __getattr__(s, n):
                return getattr(db, n)

            def execute(s, sql, *a):
                if s.armed and trigger(sql):
                    raise exc
                return db.execute(sql, *a)
        w = W()
        g.db = w
        return w

    def test_write_failure_on_the_floor_refuses_the_call_and_nothing_is_reserved(self):
        self.t = JAN1 + 2 * self.MIN
        w = self._break(self.g, lambda q: "UPDATE meta SET value=? WHERE key='clock_floor'" in q, sqlite3.OperationalError("database or disk is full"))
        for i in range(2):                                                  # the fault persists: every new call is refused, not passed
            with self.assertRaises(CostBlocked):
                self.g.reserve(f"a{i}", "y", "haiku", 0.1)
        w.armed = False
        self.assertEqual(self.g.db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 0)

    def test_commit_failure_of_the_floor_refuses_the_call(self):
        self.t = JAN1 + 2 * self.MIN
        n = []
        self._break(self.g, lambda q: q == "COMMIT" and not n.append(1) and len(n) == 1, sqlite3.OperationalError("disk I/O error"))
        with self.assertRaises(CostBlocked):
            self.g.reserve("a", "y", "haiku", 0.1)
        self.assertEqual(self.g.db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 0)

    def test_busy_database_refuses_and_recovers_when_the_lock_is_released(self):
        self.t = JAN1 - 60_000
        g = self.open(busy_ms=50)
        other = sqlite3.connect(self.path, isolation_level=None)
        self.addCleanup(other.close)
        other.execute("BEGIN IMMEDIATE")
        with self.assertRaises(CostBlocked):
            g.reserve("a", "x", "haiku", 0.1)
        other.execute("ROLLBACK")
        g.reserve("a", "x", "haiku", 0.1)

    def test_read_only_connection_refuses_when_the_time_has_to_be_stored(self):
        self.t = JAN1 + 2 * self.MIN
        self.g.db.execute("PRAGMA query_only=ON")
        with self.assertRaises(CostBlocked):
            self.g.reserve("a", "y", "haiku", 0.1)
        self.g.db.execute("PRAGMA query_only=OFF")

    def test_missing_or_garbled_floor_row_refuses_instead_of_crashing_or_passing(self):
        c = sqlite3.connect(self.path, isolation_level=None)
        c.execute("DELETE FROM meta WHERE key='clock_floor'")
        with self.assertRaises(CostBlocked):
            self.g.reserve("a", "x", "haiku", 0.1)
        c.execute("INSERT INTO meta VALUES('clock_floor','not-a-number')")
        with self.assertRaises(CostBlocked):
            self.g.reserve("b", "x", "haiku", 0.1)
        c.close()

    def test_a_refusal_for_other_reasons_leaves_the_stored_floor_in_place_and_exact(self):
        self.t = JAN1 + 2 * self.MIN
        with self.assertRaises(CostBlocked):
            self.g.reserve("a", "x", "haiku", 0.1)
        self.assertEqual(int(self.floor()[0]), self.t)


if __name__ == "__main__":
    unittest.main()
