"""An orphaned reservation must become PENDING even when the next reserve is refused, and a signed reconcile must be
able to settle it without a separate sweep step. Before the fix the refusal rolled the sweep back with its transaction:
the orphan stayed RESERVED for ever, was not listed as PENDING, and reconcile refused it (every paid call stayed Busy)."""
import unittest

from hq_cost import costgate as cg
from hq_cost.costgate import Busy
from tests.test_costgate_review import Base, _sig


class OrphanSweepSurvivesARefusal(Base):
    def _orphan(self):
        g = self.gate(max_inflight=1); self.grant(g)
        g.reserve("dead", "pta", "opus", 0.1, "ap")            # reserved, then the process died before sending
        self.t += cg.DEFAULT_LEASE_MS + 1
        return g

    def _state(self, g, call_id="dead"):
        return g.db.execute("SELECT state FROM calls WHERE call_id=?", (call_id,)).fetchone()[0]

    def test_refused_reserve_still_turns_the_orphan_pending(self):
        g = self._orphan()
        with self.assertRaises(Busy):
            g.reserve("b", "pta", "opus", 0.1, "ap")           # still refused: the slot is not freed by time alone
        self.assertEqual(self._state(g), cg.PENDING)           # but the orphan is now visible to the person who settles it

    def test_signed_reconcile_settles_the_orphan_without_a_separate_sweep(self):
        g = self._orphan()
        with self.assertRaises(Busy):
            g.reserve("b", "pta", "opus", 0.1, "ap")
        g.reconcile("dead", 0, actor="user", evidence="Console", signature=_sig(g, "reconcile", "dead", cg.to_micro(0, allow_zero=True)))
        g.reserve("c", "pta", "opus", 0.1, "ap")               # the slot is free again only after the signed settlement

    def test_reconcile_alone_sweeps_first(self):
        g = self._orphan()                                     # nobody tried to reserve in between
        g.reconcile("dead", 0, actor="user", evidence="Console", signature=_sig(g, "reconcile", "dead", cg.to_micro(0, allow_zero=True)))
        self.assertNotEqual(self._state(g), cg.RESERVED)

    def test_a_live_reservation_is_not_swept(self):
        g = self.gate(max_inflight=1); self.grant(g)
        g.reserve("live", "pta", "opus", 0.1, "ap")
        with self.assertRaises(Busy):
            g.reserve("b", "pta", "opus", 0.1, "ap")
        self.assertEqual(self._state(g, "live"), cg.RESERVED)


if __name__ == "__main__":
    unittest.main()
