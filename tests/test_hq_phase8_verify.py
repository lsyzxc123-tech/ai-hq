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

FP = "f" * 64
SYN = dict(level="synthetic", result="PASS", commit="HEAD", env="ci", method="tests/test_hq_phase8.py:V3Integrity",
           basis="x", verifier="claude", recheck=["hq_core/*.py"], covers=[], replaces=None)
REAL = dict(SYN, level="real", commit="a" * 40, env="oci-host@" + FP, method="tools/c2_host.py",
            basis="ai-hq-inbox:c2/r.json#" + "e" * 64)
ENVS = {"oci-host": {"fingerprint": FP}}


OK_APPROVAL = {"by": "user", "at": "2026-12-07", "ref": "cmsg_0123456789abc"}


def doc(gate_evidence, c2_approval=OK_APPROVAL, required_for=("C2.entry/real",), kind="blocker"):
    return {"gates": [{"id": "G", "kind": kind, "status": "closed", "required_for": list(required_for), "checks": [],
                       "evidence": gate_evidence}],
            "checks": [], "activations": [], "environments": ENVS,
            "cutover": [{"id": "C1", "name": "a", "state": "done", "approval": OK_APPROVAL},
                        {"id": "C2", "name": "b", "state": "todo", "approval": c2_approval}]}


def setUpModule():
    # real result files are not on CI: count them present here; UNVERIFIED handling is tested in test_hq_c2_gates
    global _saved
    _saved = gates.ARTIFACT_CHECK
    gates.ARTIFACT_CHECK = lambda path, digest: True


def tearDownModule():
    gates.ARTIFACT_CHECK = _saved


class GatesRepro(unittest.TestCase):
    def test_malformed_real_record_still_opens_cutover(self):
        # real PASS with commit "HEAD" and env "ci": errors() flags it, readiness() still counts it as closing G
        d = doc([dict(REAL, commit="HEAD", env="ci")])
        self.assertTrue(gates.errors(d))
        c2 = gates.readiness(d)["cutover"][1]
        self.assertFalse(c2["may_start"], c2)

    def test_malformed_approval_record_closes_approval_gate(self):
        d = doc([dict(SYN, level="approval", verifier="claude")], kind="approval")
        self.assertTrue(gates.errors(d, NEVER))
        self.assertFalse(gates.readiness(d, NEVER)["cutover"][1]["may_start"])

    def test_unknown_required_by_step_ignored_by_readiness(self):
        d = doc([], required_for=["C9.entry/real"])
        d["gates"][0]["status"] = "open"
        self.assertTrue(gates.errors(d, NEVER))
        self.assertFalse(gates.readiness(d, NEVER)["cutover"][1]["may_start"])

    def test_step_approval_false_counts_as_approved(self):
        d = doc([REAL], c2_approval=False)
        self.assertFalse(gates.readiness(d, NEVER)["cutover"][1]["may_start"])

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



# --- 독립 검증 2차 재현 → 회귀 ---
import copy  # noqa: E402,F401
import json  # noqa: E402
import subprocess  # noqa: E402
from unittest import mock  # noqa: E402

from hq_core import memory  # noqa: E402
from hq_core.memory import PlanRegistry, register_plan as _rp  # noqa: E402,F401

ROOT2 = Path(__file__).resolve().parents[1]
class GatesRound2(unittest.TestCase):
    def test_recheck_pattern_matching_no_file_never_goes_stale(self):
        # recheck ["hq_core"] (a directory, a typo, a moved path) never matches a changed file: the real PASS
        # stays PASS forever no matter what changes. record_errors accepts it.
        rec = dict(REAL, recheck=["hq_core"])
        changed = lambda c: ["hq_core/queue.py", "hq_core/connect.py"]
        self.assertTrue(gates.record_errors(rec) or gates.stale(rec, changed),
                        "recheck pattern that matches no tracked file is accepted and never stales")

    def test_renamed_recheck_file_not_detected(self):
        # git diff --name-only reports only the NEW path of a rename; recheck on the verified (old) path misses it.
        d = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, d, True)
        run = lambda *a: subprocess.run(["git", "-C", str(d), *a], check=True, capture_output=True, text=True).stdout
        run("init", "-q")
        run("config", "user.email", "t@example.invalid"); run("config", "user.name", "t")
        (d / "a.py").write_text("x = 1\n" * 20)
        run("add", "."); run("commit", "-qm", "c1")
        c1 = run("rev-parse", "HEAD").strip()
        run("mv", "a.py", "b.py"); run("commit", "-qm", "c2")
        with mock.patch.object(gates, "ROOT", d):
            rec = dict(REAL, commit=c1, recheck=["a.py"])
            self.assertTrue(gates.stale(rec), "verified file a.py was renamed away after the real check; not stale")

    def test_synthetic_method_may_be_a_non_test_helper(self):
        # V8MemoryIntegrity.outcomes is a helper, not a test: CI never runs it as a test, yet it is accepted as
        # 'an existing test' for synthetic PASS.
        rec = dict(SYN, method="tests/test_hq_phase8.py:V8MemoryIntegrity.outcomes")
        self.assertTrue(gates.record_errors(rec), "non-test helper accepted as synthetic evidence")

    def test_check_counted_covered_by_unrelated_test_on_shared_gate(self):
        # G-P2-KEYS carries V1 and V2 but its only synthetic record is V2KeyRotation. Drop the V1 tests from
        # G-P3-PRECALL and G-P4-SINGLE: synthetic_gaps still says V1 has synthetic PASS (C1 exit beyond evidence).
        d = gates.load()
        for g in d["gates"]:
            if g["id"] in ("G-P3-PRECALL", "G-P4-SINGLE"):
                g["evidence"] = [r for r in g["evidence"] if "V1ExecutionPaths" not in r["method"]]
        gaps = gates.synthetic_gaps(d, NEVER)
        self.assertTrue(any("V1" in x for x in gaps), "V1 counted covered by the V2 key-rotation test: %s" % gaps)

    def test_odd_structures_do_not_crash(self):
        base = {"gates": [], "checks": [], "cutover": [{"id": "C1", "name": "a", "state": "todo", "approval": None}]}
        cases = {
            "gate id not str": dict(base, gates=[{"id": 5, "kind": "blocker", "status": "open", "evidence": []}]),
            "gate not dict": dict(base, gates=["G"]),
            "check not dict": dict(base, checks=["V1"]),
            "cutover not dict": dict(base, cutover=["C1"]),
            "gate without kind": dict(base, gates=[{"id": "G", "status": "open", "evidence": []}]),
        }
        crashed = []
        for name, d in cases.items():
            try:
                gates.errors(d, NEVER)
                gates.readiness(d, NEVER)
            except Exception as e:  # noqa: BLE001
                crashed.append("%s: %s" % (name, type(e).__name__))
        self.assertEqual(crashed, [])

    def test_publish_hides_closed_without_evidence(self):
        # A gate marked closed without evidence: gates.errors() flags it, but publish.stage_rows passes the raw
        # status 'closed' (page draws a check mark) and no error/closable field reaches the dashboard.
        import publish
        d = json.loads((ROOT2 / "registry" / "stages.json").read_text(encoding="utf-8"))
        for g in d["gates"]:
            if g["id"] == "G-P2-MIGRATE":
                g["status"] = "closed"
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, tmp, True)
        (tmp / "registry").mkdir()
        (tmp / "dashboard").mkdir()
        (tmp / "registry" / "stages.json").write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        self.assertTrue(gates.errors(d))
        with mock.patch.object(publish, "HERE", tmp / "dashboard"):
            out = publish.stage_rows()
        row = next(r for r in out["gates"] if r["id"] == "G-P2-MIGRATE")
        flagged = "closable" in row or "errors" in out or row["status"] != "closed"
        self.assertTrue(flagged, "closed-without-evidence gate published as closed with no warning: %s" % row)


def lesson2(**kw):
    base = {"contract": "hq.lesson.v1", "lesson_id": "l1", "unit": "media", "scope": "unit", "at": 0,
            "claim": "요약 작업은 짧은 입력으로 나누면 실패가 줄었다", "evidence": ["ai-hq#1"],
            "source": "verified_test", "expires_at": 10_000, "supersedes": None, "retracts": None,
            "approved_by": None}
    base.update(kw)
    return base


class MemoryRound2(unittest.TestCase):
    def test_same_claim_added_before_dispute_still_served(self):
        m = Memory({"owner", "rev"}, lambda r: True)
        self.assertEqual(m.add(lesson2(), HQ), "stored")
        self.assertEqual(m.add(lesson2(lesson_id="l2", evidence=["ai-hq#2"]), HQ), "stored")
        m.review_claim("l1", REV, "disputed")
        served = [l["lesson_id"] for l in m.guidance(HQ, 1)["lessons"]]
        self.assertEqual(served, [], "the disputed claim is still served via its twin l2 (unreviewed)")

    def test_dispute_bypass_with_invisible_hangul_filler(self):
        m = Memory({"owner", "rev"}, lambda r: True)
        m.add(lesson2(), HQ)
        m.review_claim("l1", REV, "disputed")
        twin = lesson2(lesson_id="l3", claim=lesson2()["claim"] + "ㅤ")   # HANGUL FILLER: printable, invisible
        self.assertEqual(m.add(twin, HQ), "refused", "invisible-variant of disputed claim accepted")

    def test_plan_registry_bypass_by_new_proposal_id(self):
        # One plan per proposal is bypassed by naming the same change p1, p1b, ...: several overlapping
        # pre-registered windows for the same unit, then only the 'improved' one is cited.
        reg = PlanRegistry()
        reg.register(register_plan("p1", "media", [100, 200], [200, 300], registered_at=0))
        with self.assertRaises(ValueError):
            reg.register(register_plan("p1b", "media", [150, 250], [250, 350], registered_at=0))

    def test_floor_per_mille_hides_risk_increase(self):
        # run_registered compares floored per-mille rates; evaluate() compared exactly. Trial protected/risk rate
        # 3/59 (50.8 per mille) > baseline 2/40 (50.0) but both floor to 50 -> 'improved'.
        def runs(n_ok, n_unit, n_task):
            r = [{"ok": True, "blame": None}] * n_ok + [{"ok": False, "blame": "UNIT"}] * n_unit + \
                [{"ok": False, "blame": "TASK"}] * n_task
            return {"runs": [dict(x, run_id="outcome:%d" % i) for i, x in enumerate(r, 1)], "cost": 0, "cost_unknown": 0}
        sides = iter([runs(30, 2, 8), runs(56, 3, 0)])
        plan = register_plan("p9", "media", [100, 200], [200, 300], registered_at=0)
        with mock.patch.object(memory, "_side", lambda q, u, w: next(sides)):
            r = memory.run_registered(None, plan, 300)
        self.assertNotEqual(r["verdict"], "improved", r["stats"])



if __name__ == "__main__":
    unittest.main()
