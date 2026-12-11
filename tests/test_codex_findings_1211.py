"""Codex Phase 2 findings F1/F2/F4 (project-files plan/codex-phase2, main 5c4fd2d) as tests of the SAFE behavior.
F1: a signed correction applies once; a retried (lost-response) call changes nothing; a legitimate second correction needs its own signature.
F2: a frozen project cannot send a call that was reserved before the freeze.
F4: a finished run with no conclusion is never recorded as FAILED (that would reopen a claim); only a stated failure is.
Synthetic: temp ledgers and fake probes, no network, no cost."""
import sys
import unittest
from datetime import timedelta

from hq_cost import costgate as cg
from hq_cost.costgate import CostBlocked
from tests.costgate_helpers import fake_sig
from tests.test_costgate_c09_c15 import B, M, reply
from tests import test_ledger_faults as LF


class F1_CorrectionReplay(B):
    def committed(self, g):
        self.call(g, cid="k1", send=lambda c: reply(1000, 100, "k-msg"))
        return g.db.execute("SELECT actual_micro FROM calls WHERE call_id='k1'").fetchone()[0]

    def sign(self, g, call_id, delta, seq):
        return fake_sig(g.ledger_id, "correct", call_id, delta, seq)

    def corr(self, g):
        return g.db.execute("SELECT COUNT(*), COALESCE(SUM(delta_micro),0) FROM corrections").fetchone()[:]

    def test_the_same_signed_correction_sent_twice_applies_once(self):
        g = self.g()
        self.committed(g)
        sig = self.sign(g, "k1", -1000, 1)
        first = g.correct("k1", -0.001, actor="user", evidence="Console row 12-11 shows less", signature=sig)
        held = g.report()["held_micro"]
        again = g.correct("k1", -0.001, actor="user", evidence="Console row 12-11 shows less", signature=sig)   # lost-response retry
        self.assertEqual((first, again), (-1000, -1000))               # the retry is told what was already applied
        self.assertEqual(self.corr(g), (1, -1000))
        self.assertEqual(g.report()["held_micro"], held)

    def test_a_replayed_signature_for_another_delta_or_call_is_refused(self):
        g = self.g()
        self.committed(g)
        sig = self.sign(g, "k1", -1000, 1)
        g.correct("k1", -0.001, actor="user", evidence="Console row 12-11 shows less", signature=sig)
        with self.assertRaises(CostBlocked):
            g.correct("k1", -0.0005, actor="user", evidence="Console row 12-11 shows less", signature=sig)
        self.assertEqual(self.corr(g), (1, -1000))

    def test_a_second_identical_correction_needs_its_own_signature_number(self):
        g = self.g()
        self.committed(g)
        g.correct("k1", -0.0003, actor="user", evidence="Console row A shows less", signature=self.sign(g, "k1", -300, 1))
        again = g.correct("k1", -0.0003, actor="user", evidence="Console row B shows less", signature=self.sign(g, "k1", -300, 1))
        self.assertEqual(again, -300)                                   # same signature = same request: answered, not applied again
        self.assertEqual(self.corr(g), (1, -300))
        g.correct("k1", -0.0003, actor="user", evidence="Console row B shows less", signature=self.sign(g, "k1", -300, 2))
        self.assertEqual(self.corr(g), (2, -600))

    def test_concurrent_retries_apply_once(self):
        import threading
        g = self.g()
        self.committed(g)
        sig = self.sign(g, "k1", -1000, 1)
        out = []

        def w():
            h = self.g()
            try:
                out.append(h.correct("k1", -0.001, actor="user", evidence="Console row 12-11 shows less", signature=sig))
            except CostBlocked:
                out.append(None)
            finally:
                h.close()
        ts = [threading.Thread(target=w) for _ in range(4)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(self.corr(g), (1, -1000))


class F2_FrozenProjectCannotSend(B):
    def test_a_call_reserved_before_the_freeze_is_refused_at_send(self):
        g = self.g(max_inflight=4)
        g._reserve("r1", "pta", M, 0.01, "ap")
        g._reserve("r2", "pta", M, 0.01, "ap")
        g.mark_sent("r1"); g.commit("r1", 0.02)                         # overrun -> freeze
        self.assertEqual(g.db.execute("SELECT COUNT(*) FROM freezes WHERE project='pta'").fetchone()[0], 1)
        with self.assertRaises(CostBlocked):
            g.mark_sent("r2")
        self.assertEqual(g.db.execute("SELECT state, sent FROM calls WHERE call_id='r2'").fetchone()[:], ("RESERVED", 0))
        g.release_unsent("r2")                                          # the caller gives it back; never silently sent

    def test_other_projects_are_not_stopped_by_it(self):
        g = self.g(max_inflight=4)
        g._reserve("r1", "pta", M, 0.01, "ap")
        g.mark_sent("r1"); g.commit("r1", 0.02)
        g.grant("ap3", "other", 1.0, 2, g.clock() + 3600_000, actor="u", evidence="card")
        g._reserve("o1", "other", M, 0.01, "ap3")
        g.mark_sent("o1")

    def test_an_already_sent_call_is_still_tracked_after_the_freeze(self):
        g = self.g(max_inflight=4)
        g._reserve("r1", "pta", M, 0.01, "ap")
        g._reserve("r2", "pta", M, 0.01, "ap")
        g.mark_sent("r2")                                               # r2 left BEFORE the freeze
        g.mark_sent("r1"); g.commit("r1", 0.02)                         # freeze
        g.commit("r2", 0.005)                                           # its result still books
        self.assertEqual(g.db.execute("SELECT state FROM calls WHERE call_id='r2'").fetchone()[0], "COMMITTED")


class F4_EmptyConclusionIsNotAFailure(LF.Base):
    def _setup(self):
        LF.ledger.record(LF.appr(), self.path)
        self.assertTrue(self.claim("x1", run=LF.RUN)[0])
        return LF.NOW + timedelta(hours=1)

    def test_completed_without_a_conclusion_stays_unverified_and_writes_nothing(self):
        later = self._setup()
        for concl in (None, "", "neutral", "skipped", "action_required", "stale", "something_new"):
            p = LF.Probe(run={"status": "completed", "conclusion": concl})
            self.assertEqual(self.verdicts(later, p), [("x1", "ENDED_UNVERIFIED")], msg=repr(concl))
            self.assertEqual(LF.ledger.reap(self.path, now=later, probe=p), [], msg=repr(concl))
            self.assertEqual(self.states(), [("x1", "RUNNING")], msg=repr(concl))
            self.assertFalse(self.claim("x2", now=later)[0], msg=repr(concl))        # the claim stays closed

    def test_stated_failures_still_record_failed(self):
        for concl in ("failure", "timed_out", "startup_failure", "cancelled"):
            self.setUp()
            later = self._setup()
            p = LF.Probe(run={"status": "completed", "conclusion": concl})
            self.assertEqual(self.verdicts(later, p), [("x1", "ENDED_NOT_DONE")], msg=concl)
            self.assertEqual(len(LF.ledger.reap(self.path, now=later, probe=p)), 1, msg=concl)
            self.assertEqual(self.states(), [("x1", "RUNNING"), ("x1", "FAILED")], msg=concl)
            self.tearDown()

    def test_success_with_unmerged_target_is_still_unverified(self):
        later = self._setup()
        p = LF.Probe(run={"status": "completed", "conclusion": "success"})
        self.assertEqual(self.verdicts(later, p), [("x1", "ENDED_UNVERIFIED")])


if __name__ == "__main__":
    unittest.main()
