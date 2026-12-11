"""V4 (GPT 12-11 18:37): a clock stepped back inside the 5-minute tolerance across a month boundary must not hide the newer month's spend.
Synthetic, temp ledgers. (The per-project variant belongs after #235: caps carry across months only there.)"""
import calendar
import os
import tempfile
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


if __name__ == "__main__":
    unittest.main()
