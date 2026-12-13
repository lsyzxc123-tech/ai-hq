"""Codex Phase 2 findings F1/F2/F4 (project-files plan/codex-phase2, main 5c4fd2d) as tests of the SAFE behavior.
F1: a signed correction applies once; a retried (lost-response) call changes nothing; a legitimate second correction needs its own signature.
F2: a frozen project cannot send a call that was reserved before the freeze.
F4: a finished run with no conclusion is never recorded as FAILED (that would reopen a claim); only a stated failure is.
Synthetic: temp ledgers and fake probes, no network, no cost."""
import sys
import unittest
from datetime import datetime, timedelta, timezone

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


# ---------------------------------------------------------------------------------------------------------------------
# GPT 12-11 19:50 review of #239: re-verification, real Ed25519, CLI path, shared classification, rerun policy
# ---------------------------------------------------------------------------------------------------------------------
import base64
import contextlib
import hashlib
import io
import os
import sqlite3
import tempfile
import threading

from tests.costgate_helpers import TGate, VERIFY


def _real_key():
    from cryptography.hazmat.primitives import serialization as ser
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    key = Ed25519PrivateKey.generate()
    raw = key.public_key().public_bytes(ser.Encoding.Raw, ser.PublicFormat.Raw)
    return key, raw


class F1b_ReverifyAndRealSignatures(unittest.TestCase):
    EV = "Console row 12-11 shows less"

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.key, self.raw = _real_key()
        self.fp = hashlib.sha256(self.raw).hexdigest()[:16]
        self.ver = cg.ed25519_verifier(self.raw, self.fp)
        self.path = os.path.join(self.dir.name, "c.sqlite")
        self.g = self.gate(self.path, create=True)
        self.g.require_approval = False
        self.g.set_project_cap("pta", "2026-12", 5, signature=self.sign("project_cap", *self.g.cap_fields("pta", "2026-12", 5)))
        self.commit_call(self.g, "k1")

    def gate(self, path, create=False, verifier="real"):
        v = self.ver if verifier == "real" else verifier
        g = TGate(path, create=create, auto_caps=False, grant_verifier=v, require_approval=False, max_inflight=4)
        self.addCleanup(g.close)
        return g

    def sign(self, kind, *fields, g=None, key=None):
        g = g or self.g
        return base64.b64encode((key or self.key).sign(cg.approval_message(kind, g.ledger_id, *fields))).decode()

    def commit_call(self, g, cid):
        g.reserve(cid, "pta", "haiku", 0.5); g.mark_sent(cid); g.commit(cid, 0.4)

    def correct(self, g, call, usd, nth, key=None, ev=None, **kw):
        delta = (-1 if usd < 0 else 1) * cg.to_micro(abs(usd))
        return g.correct(call, usd, actor="user", evidence=ev or self.EV, signature=self.sign("correct", call, delta, nth, g=g, key=key), **kw)

    def n(self, g=None):
        return (g or self.g).db.execute("SELECT COUNT(*), COALESCE(SUM(delta_micro),0) FROM corrections").fetchone()[:]

    def test_real_ed25519_retry_applies_once_and_returns_the_same_value(self):
        sig = self.sign("correct", "k1", -1000, 1)
        first = self.g.correct("k1", -0.001, actor="user", evidence=self.EV, signature=sig)
        again = self.g.correct("k1", -0.001, actor="user", evidence=self.EV, signature=sig)
        self.assertEqual((first, again, self.n()), (-1000, -1000, (1, -1000)))

    def test_concurrent_identical_retries_all_return_the_applied_value_and_apply_once(self):
        sig = self.sign("correct", "k1", -1000, 1)
        out, errs = [], []

        def w():
            h = TGate(self.path, auto_caps=False, grant_verifier=self.ver, require_approval=False)
            try:
                out.append(h.correct("k1", -0.001, actor="user", evidence=self.EV, signature=sig))
            except Exception as e:
                errs.append(repr(e))
            finally:
                h.close()
        ts = [threading.Thread(target=w) for _ in range(6)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual((out, errs), ([-1000] * 6, []))
        self.assertEqual(self.n(), (1, -1000))

    def test_the_signature_cannot_be_reused_for_another_call_or_delta(self):
        self.commit_call(self.g, "k2")
        sig = self.sign("correct", "k1", -1000, 1)
        self.g.correct("k1", -0.001, actor="user", evidence=self.EV, signature=sig)
        for call, usd in (("k2", -0.001), ("k1", -0.002)):
            with self.assertRaises(CostBlocked):
                self.g.correct(call, usd, actor="user", evidence=self.EV, signature=sig)
        self.assertEqual(self.n(), (1, -1000))

    def test_a_signature_of_another_ledger_is_refused(self):
        other = self.gate(os.path.join(self.dir.name, "o.sqlite"), create=True)
        sig_other = self.sign("correct", "k1", -1000, 1, g=other)
        with self.assertRaises(CostBlocked):
            self.g.correct("k1", -0.001, actor="user", evidence=self.EV, signature=sig_other)
        self.assertEqual(self.n(), (0, 0))

    def test_a_signature_by_another_approver_key_is_refused(self):
        other_key, _ = _real_key()
        with self.assertRaises(CostBlocked):
            self.correct(self.g, "k1", -0.001, 1, key=other_key)
        self.assertEqual(self.n(), (0, 0))

    def test_a_retry_is_refused_when_the_verifier_is_missing_or_changed(self):
        sig = self.sign("correct", "k1", -1000, 1)
        self.g.correct("k1", -0.001, actor="user", evidence=self.EV, signature=sig)
        _, raw2 = _real_key()
        for v in (None, cg.ed25519_verifier(raw2, hashlib.sha256(raw2).hexdigest()[:16]), lambda m, s: False):
            h = TGate(self.path, auto_caps=False, grant_verifier=v, require_approval=False)
            self.addCleanup(h.close)
            if v is None:
                h.grant_verifier = None
            with self.assertRaises(CostBlocked):                     # the stored row alone is not enough: the signature must verify again
                h.correct("k1", -0.001, actor="user", evidence=self.EV, signature=sig)
        self.assertEqual(self.n(), (1, -1000))

    def test_after_a_restore_an_old_signature_does_nothing(self):
        sig = self.sign("correct", "k1", -1000, 1)
        self.g.correct("k1", -0.001, actor="user", evidence=self.EV, signature=sig)
        bak, dst = os.path.join(self.dir.name, "b.sqlite"), os.path.join(self.dir.name, "r.sqlite")
        cg.backup_ledger(self.path, bak)
        cg.restore_ledger(bak, dst, expect_sha256=cg._sha256_file(bak))
        r = self.gate(dst)
        with self.assertRaises(CostBlocked):
            r.correct("k1", -0.001, actor="user", evidence=self.EV, signature=sig)
        self.assertEqual(self.n(r), (1, -1000))

    def test_a_number_cannot_be_reused_or_skipped(self):
        self.correct(self.g, "k1", -0.0003, 1)
        for nth in (1, 3):                                          # reuse and skip, with a different delta so the sig is new
            with self.assertRaises(CostBlocked):
                self.correct(self.g, "k1", -0.0002, nth, ev="Console row B shows less")
        self.correct(self.g, "k1", -0.0002, 2, ev="Console row B shows less")
        self.assertEqual(self.n(), (2, -500))

    @unittest.expectedFailure
    def test_KNOWN_GAP_deleting_a_correction_row_is_not_detected_locally(self):
        """Correction rows are protected only by the external anchor (design plan/외부앵커 §protected set 2)."""
        sig = self.sign("correct", "k1", -1000, 1)
        self.g.correct("k1", -0.001, actor="user", evidence=self.EV, signature=sig)
        c = sqlite3.connect(self.path, isolation_level=None); c.execute("DELETE FROM corrections"); c.close()
        self.assertEqual(self.n(), (1, -1000))                       # a detected deletion would still show the correction or refuse

    def test_the_cli_path_message_sign_correct_and_retry(self):
        pub = os.path.join(self.dir.name, "approver.pub")
        with open(pub, "w", encoding="ascii") as f:
            f.write(base64.b64encode(self.raw).decode() + " ref cmsg_TEST\n")
        os.environ["HQ_APPROVER_FP"] = self.fp
        self.addCleanup(os.environ.pop, "HQ_APPROVER_FP", None)

        def cli(*argv):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                cg._main(list(argv))
            return out.getvalue().strip()
        msg = cli("message", "--db", self.path, "correct", "k1", "-0.001")
        sig = base64.b64encode(self.key.sign(msg.encode())).decode()
        args = ("correct", self.path, "k1", "-0.001", "--actor", "u", "--evidence", self.EV, "--sig", sig, "--pub", pub)
        self.assertEqual(cli(*args), "-1000")
        self.assertEqual(cli(*args), "-1000")                       # retry after a lost response
        self.assertEqual(self.n(), (1, -1000))
        msg2 = cli("message", "--db", self.path, "correct", "k1", "-0.001")      # the next message carries correction number 2
        self.assertNotEqual(msg, msg2)
        with self.assertRaises(CostBlocked):                         # the old signature cannot authorise a second -0.001 under number 2
            self.correct(self.g, "k1", -0.002, 1, ev="Console row C shows less") if False else self.g.correct(
                "k1", -0.002, actor="user", evidence=self.EV, signature=sig)

    def test_author_and_evidence_are_recorded_with_the_correction(self):
        self.correct(self.g, "k1", -0.001, 1)
        row = self.g.db.execute("SELECT actor, evidence FROM corrections").fetchone()
        self.assertEqual((row["actor"], row["evidence"]), ("user", self.EV))


class F2b_FreezeKeepsEarlierRules(B):
    def test_reserve_still_refuses_new_calls_of_a_frozen_project(self):
        g = self.g(max_inflight=4)
        g._reserve("r1", "pta", M, 0.01, "ap")
        g.mark_sent("r1"); g.commit("r1", 0.02)                         # overrun -> freeze
        with self.assertRaises(CostBlocked):
            g._reserve("r2", "pta", M, 0.01, "ap")

    def test_an_unknown_result_stays_pending_through_a_freeze_and_is_never_released_automatically(self):
        g = self.g(max_inflight=4)
        g._reserve("r1", "pta", M, 0.01, "ap")
        g._reserve("r2", "pta", M, 0.01, "ap")
        g.mark_sent("r2"); g.hold("r2", "timeout")                       # sent, result unknown
        g.mark_sent("r1"); g.commit("r1", 0.02)                          # freeze
        g.sweep()
        self.assertEqual(g.db.execute("SELECT state FROM calls WHERE call_id='r2'").fetchone()[0], "PENDING")
        with self.assertRaises(CostBlocked):
            g.release_unsent("r2")


class F45_OneClassification(LF.Base):
    def test_the_shared_function_over_every_status_and_conclusion(self):
        from dashboard import ledger as L
        table = {("completed", "success"): "SUCCESS", ("completed", "failure"): "FAILURE", ("completed", "timed_out"): "FAILURE",
                 ("completed", "startup_failure"): "FAILURE", ("completed", "cancelled"): "FAILURE",
                 ("completed", None): "UNVERIFIED", ("completed", ""): "UNVERIFIED", ("completed", "neutral"): "UNVERIFIED",
                 ("completed", "skipped"): "UNVERIFIED", ("completed", "action_required"): "UNVERIFIED", ("completed", "stale"): "UNVERIFIED",
                 ("completed", "brand_new"): "UNVERIFIED", ("in_progress", "failure"): "UNVERIFIED", ("in_progress", "success"): "UNVERIFIED",
                 ("queued", None): "UNVERIFIED", (None, "success"): "UNVERIFIED"}
        for (st, c), want in table.items():
            self.assertEqual(L.classify_run({"status": st, "conclusion": c}), want, msg=(st, c))
        self.assertEqual(L.classify_run(None), "UNVERIFIED")
        for (st, c), want in table.items():                          # the attempt outcome of the merged-PR path uses the same function
            self.assertEqual(L._outcome_of({"status": st, "conclusion": c}, "run-url")["attempt_outcome"], want, msg=(st, c))

    def test_a_merged_pr_with_an_unclear_conclusion_records_the_goal_but_not_a_failed_attempt(self):
        LF.ledger.record(LF.appr(), self.path)
        self.assertTrue(self.claim("x1", run=LF.RUN)[0])
        later = LF.NOW + timedelta(hours=1)
        merged = {"head": LF.SHA, "state": "closed", "merged": True, "url": "https://github.com/lsyzxc123-tech/ai-hq/pull/152"}
        for concl in (None, "neutral", "something_new"):
            p = LF.Probe(pr=merged, run={"status": "completed", "conclusion": concl})
            its = LF.ledger.ended(self.path, now=later, probe=p)
            self.assertEqual((its[0]["goal"], its[0]["attempt_outcome"]), ("DONE", "UNVERIFIED"), msg=concl)
        p = LF.Probe(pr=merged, run={"status": "in_progress", "conclusion": "failure"})
        its = LF.ledger.ended(self.path, now=later, probe=p)
        self.assertNotEqual(its[0].get("attempt_outcome"), "FAILURE")        # not completed: nothing is decided

    def test_a_merged_pr_with_a_stated_failure_still_records_failed_for_that_attempt(self):
        LF.ledger.record(LF.appr(), self.path)
        self.assertTrue(self.claim("x1", run=LF.RUN)[0])
        later = LF.NOW + timedelta(hours=1)
        merged = {"head": LF.SHA, "state": "closed", "merged": True, "url": "https://github.com/lsyzxc123-tech/ai-hq/pull/152"}
        p = LF.Probe(pr=merged, run={"status": "completed", "conclusion": "failure"})
        its = LF.ledger.ended(self.path, now=later, probe=p)
        self.assertEqual((its[0]["goal"], its[0]["attempt_outcome"]), ("DONE", "FAILURE"))   # the goal and the attempt are separate facts


class F6_FailureRecordIsNotAPermissionToRerun(LF.Base):
    def _failed(self, concl):
        LF.ledger.record(LF.appr(), self.path)
        self.assertTrue(self.claim("x1", run=LF.RUN)[0])
        later = LF.NOW + timedelta(hours=1)
        p = LF.Probe(run={"status": "completed", "conclusion": concl})
        self.assertEqual(len(LF.ledger.reap(self.path, now=later, probe=p)), 1)
        return later

    def test_every_recorded_failure_needs_a_new_human_approval_before_a_rerun(self):
        for concl in ("cancelled", "timed_out", "failure", "startup_failure"):
            self.setUp()
            later = self._failed(concl)
            ok, why = self.claim("x2", now=later)
            self.assertFalse(ok, concl)
            self.assertIn("새 사람 승인", why)
            LF.ledger.record(LF.appr(msg=LF.MSG2, req="cmsg_card0000002"), self.path)
            self.assertTrue(self.claim("x2", now=later)[0], concl)
            self.tearDown()

    def test_the_attempt_cap_and_the_money_cap_still_apply_after_a_new_approval(self):
        later = self._failed("cancelled")
        LF.ledger.record(LF.appr(msg=LF.MSG2, req="cmsg_card0000002"), self.path)
        self.assertTrue(self.claim("x2", now=later, cost=0.5)[0])
        self.assertFalse(self.claim("x3", now=later, cost=0.5)[0])                 # x2 is running: no parallel duplicate

    def test_a_failure_written_by_a_human_after_checking_keeps_the_old_rule(self):
        LF.ledger.record(LF.appr(), self.path)
        self.assertTrue(self.claim("x1")[0])
        LF.ledger.finish("t1", "x1", "FAILED", LF.TARGET, LF.SHA, result="checked by human", evidence="https://github.com/lsyzxc123-tech/ai-hq/actions/runs/1/attempts/1", path=self.path, at=(LF.NOW + timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ"))
        ok, why = self.claim("x2", now=LF.NOW + timedelta(minutes=5))
        self.assertTrue(ok, why)


if __name__ == "__main__":
    unittest.main()
