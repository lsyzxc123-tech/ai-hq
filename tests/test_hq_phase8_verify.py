"""Phase 8 독립 검증 1차 재현 → 회귀 시험 (고치기 전엔 실패, 지금은 다시 나오면 실패)."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dashboard"))

import gates  # noqa: E402
from hq_core.memory import Memory, hub_verifier, register_plan, run_registered  # noqa: E402
from test_hq_connect import HubBase, MEDIA  # noqa: E402
from test_hq_router import AI  # noqa: E402

HQ = {"id": "owner", "kind": "human", "unit": "hq"}
REV = {"id": "rev", "kind": "human", "unit": "hq"}
NEVER = lambda c: []  # noqa: E731

SYN = dict(level="synthetic", result="PASS", commit="HEAD", env="ci", method="tests/test_hq_phase8.py:V3Integrity",
           basis="x", verifier="claude", recheck=["hq_core/*.py"])
REAL = dict(SYN, level="real", commit="a" * 40, env="oci-host")


def doc(gate_evidence, c2_approval="user ok", required_by="C2", kind="blocker"):
    return {"gates": [{"id": "G", "kind": kind, "status": "closed", "required_by": required_by, "checks": [],
                       "evidence": gate_evidence}],
            "checks": [],
            "cutover": [{"id": "C1", "name": "a", "state": "done", "approval": "x"},
                        {"id": "C2", "name": "b", "state": "todo", "approval": c2_approval}]}


class GatesRepro(unittest.TestCase):
    def test_malformed_real_record_still_opens_cutover(self):
        # real PASS with commit "HEAD" and env "ci": errors() flags it, readiness() still counts it as closing G
        d = doc([dict(REAL, commit="HEAD", env="ci")])
        self.assertTrue(gates.errors(d))
        c2 = gates.readiness(d)[1]
        self.assertFalse(c2["may_start"], c2)

    def test_malformed_approval_record_closes_approval_gate(self):
        d = doc([dict(SYN, level="approval", verifier="claude")], kind="approval")
        self.assertTrue(gates.errors(d, NEVER))
        self.assertFalse(gates.readiness(d, NEVER)[1]["may_start"])

    def test_unknown_required_by_step_ignored_by_readiness(self):
        d = doc([], required_by="C9")
        d["gates"][0]["status"] = "open"
        self.assertTrue(gates.errors(d, NEVER))
        self.assertFalse(gates.readiness(d, NEVER)[1]["may_start"])

    def test_step_approval_false_counts_as_approved(self):
        d = doc([REAL], c2_approval=False)
        self.assertFalse(gates.readiness(d, NEVER)[1]["may_start"])

    def test_synthetic_method_may_be_a_doc(self):
        # PHASE_8_VERIFY: "method 는 실제로 있는 시험 파일·클래스·메서드여야 함"
        self.assertTrue(gates.record_errors(dict(SYN, method="docs/PHASE_8_VERIFY.md")))

    def test_non_string_method_crashes(self):
        d = doc([dict(SYN, method=1)])
        try:
            gates.errors(d, NEVER)
        except TypeError as e:
            self.fail("crash: %r" % e)

    def test_missing_field_crashes_readiness(self):
        d = doc([{"level": "real"}])
        try:
            gates.readiness(d, NEVER)
        except KeyError as e:
            self.fail("crash: %r" % e)

    def test_real_record_with_empty_recheck_never_goes_stale(self):
        self.assertTrue(gates.record_errors(dict(REAL, recheck=[])))
        g = {"id": "G", "kind": "blocker", "status": "open", "evidence": [dict(REAL, recheck=[])]}
        self.assertNotEqual(gates.gate_view(g, lambda c: ["hq_core/queue.py"])["real"], "PASS")

    def test_unvalidated_commit_reaches_git_as_option(self):
        d = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, d)
        out = Path(d) / "pwned"
        g = {"id": "G", "kind": "blocker", "status": "open",
             "evidence": [dict(REAL, commit="--output=%s" % out)]}
        gates.gate_view(g)  # default changed_since -> git diff --name-only --output=... HEAD
        self.assertFalse(out.exists(), "git wrote a file chosen by the commit field")


class MemoryRepro(HubBase):
    def outcomes(self, unit, who, n_ok, n_fail):
        for i in range(n_ok + n_fail):
            self.req_unit(unit, f"{unit}{self.c.wall}{i}", who)
            c = self.q.claim(self.w)
            if i < n_ok:
                self.q.act(c, "complete", 1, cost=0, calls=2)
            else:
                self.q.act(c, "retry", cost=0)
            self.c.tick(10)
            self.q.heartbeat(self.w)

    def test_baseline_window_picked_after_seeing_it(self):
        """A past (already seen) bad period cannot be made the baseline: the plan must be registered before its
        baseline starts, with the trial right after and as long."""
        t1 = self.c.wall
        self.outcomes("media", MEDIA, 2, 0)
        t2 = self.c.wall + 1
        with self.assertRaises(ValueError):
            register_plan("noop", "media", [t1, t2], [t2, t2 + 10_000], registered_at=t2)
        with self.assertRaises(ValueError):
            register_plan("noop", "media", [t1, t2], [t2, t2 + t2 - t1], registered_at=t2)

    def test_unit_lesson_cites_other_units_audit_row(self):
        job, _ = self.req_unit("securities", "s1", AI)
        aid = self.q.db.execute("SELECT max(id) FROM audit WHERE job=?", (job,)).fetchone()[0]
        self.assertIsNotNone(aid)
        verify = hub_verifier(self.q)
        m = Memory({"owner", "rev"}, verify)
        t = self.c.wall
        lesson = {"contract": "hq.lesson.v1", "lesson_id": "l1", "unit": "media", "scope": "unit", "at": t,
                  "claim": "요약 작업은 짧은 입력으로 나누면 실패가 줄었다", "evidence": ["audit:%d" % aid],
                  "source": "verified_test", "expires_at": t + 86_400_000, "supersedes": None, "retracts": None,
                  "approved_by": None}
        self.assertEqual(m.add(lesson, HQ), "refused")


class DisputeRepro(unittest.TestCase):
    def test_disputed_claim_served_again_via_supersede(self):
        m = Memory({"owner", "rev"}, lambda r: True)
        base = {"contract": "hq.lesson.v1", "lesson_id": "l1", "unit": "media", "scope": "unit", "at": 0,
                "claim": "요약 작업은 짧은 입력으로 나누면 실패가 줄었다", "evidence": ["ai-hq#1"],
                "source": "verified_test", "expires_at": 10_000, "supersedes": None, "retracts": None,
                "approved_by": None}
        self.assertEqual(m.add(base, HQ), "stored")
        m.review_claim("l1", REV, "disputed")
        self.assertEqual(m.add(dict(base, lesson_id="l2", supersedes="l1"), HQ), "refused")
        self.assertEqual(m.add(dict(base, lesson_id="l3", claim=" 요약 작업은  짧은 입력으로 나누면 실패가 줄었다"), HQ), "refused")
        served = [l["claim"] for l in m.guidance(HQ, 1)["lessons"]]
        self.assertNotIn(base["claim"], served, "disputed claim served again under a new id, marked unreviewed")


if __name__ == "__main__":
    unittest.main()
