"""성숙도·종결 판정 초안(dashboard/maturity.py) 시험 — 합성 자료만, 네트워크·비용 0."""
import copy
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "dashboard"))
import maturity as M  # noqa: E402

TODAY = date(2026, 12, 15)
BASE = {
    "points": {"none": 0.0, "design": 0.15, "code": 0.35, "synthetic": 0.6, "real": 1.0, "stable": 1.0},
    "thresholds": {"stale_days": 14, "roi_floor": 0.08, "unknown_share_max": 0.34, "churn_days": 30,
                   "churn_file_commits": 3, "churn_subject_commits": 3, "stable_min_days": 30},
    "dimension_weights": {"dev": 0.25, "stability": 0.25, "security": 0.2, "performance": 0.1, "automation": 0.2},
}
STAGES = {"stages": [{"id": "S1", "completion": "SYNTHETIC_PASS", "flags": []}], "gates": []}


def doc(path="a.md", level="code", repo="r", **k):
    return dict(kind="doc", repo=repo, path=path, level=level, **k)


def crit(id, dim="dev", axis="implementation", target="code", ev=(), effort="S", **k):
    return dict(id=id, dim=dim, axis=axis, target=target, text=id, effort=effort, evidence=list(ev), **k)


def cfg_of(*criteria, kind="demand", repos=("r",)):
    c = copy.deepcopy(BASE)
    c["projects"] = {"p": {"goal": "g", "performance_kind": kind, "repos": list(repos), "criteria": list(criteria)}}
    return c


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "r").mkdir()
        (self.root / "r" / "a.md").write_text("PASS 근거 문구", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cfg(self, cfg, status="active", today=TODAY):
        return M.evaluate(cfg, self.root, today, churn_on=False, stages=STAGES, units={"p": {"name": "P", "status": status}})["projects"][0]


class Validate(Fixture):
    def test_rejects_revenue_and_bad_fields(self):
        c = cfg_of(crit("x", ev=[dict(kind="revenue", amount=1)]))
        self.assertTrue(any("수익" in e for e in M.validate(c, {"p": {}})))
        c = cfg_of(crit("x", dim="profit"))
        self.assertTrue(any("dim" in e for e in M.validate(c, {"p": {}})))
        c = cfg_of(crit("x", ev=[doc(level="real")]))
        self.assertTrue(any("관측" in e for e in M.validate(c, {"p": {}})))

    def test_performance_evidence_rules(self):
        c = cfg_of(crit("x", dim="performance", ev=[doc(level="design")]), kind="simulated")
        self.assertTrue(any("simulated" in e for e in M.validate(c, {"p": {}})))
        c = cfg_of(crit("x", dim="performance", ev=[doc(level="design")]), kind="demand")
        self.assertTrue(any("non_revenue" in e for e in M.validate(c, {"p": {}})))
        c = cfg_of(crit("x", dim="performance", ev=[doc(level="design", non_revenue=True)]), kind="demand")
        self.assertEqual(M.validate(c, {"p": {}}), [])

    def test_unknown_unit_rejected(self):
        self.assertTrue(M.validate(cfg_of(crit("x")), {"other": {}}))


class Evidence(Fixture):
    def test_no_evidence_is_unknown_zero_points(self):
        r = self.run_cfg(cfg_of(crit("x", ev=[])))
        self.assertEqual(r["criteria"][0]["state"], "UNKNOWN")
        self.assertEqual(r["scores"]["dev"], 0.0)

    def test_unreadable_repo_or_missing_phrase_is_unknown(self):
        r = self.run_cfg(cfg_of(crit("x", ev=[doc(repo="nope")]), crit("y", ev=[doc(contains="없는 문구")])))
        self.assertEqual([s["state"] for s in r["criteria"]], ["UNKNOWN", "UNKNOWN"])

    def test_stale_real_is_downgraded_at_boundary(self):
        ev = lambda at: doc(level="real", at=at, basis_note="범위")
        fresh = self.run_cfg(cfg_of(crit("x", dim="stability", axis="ops", target="real", ev=[ev("2026-12-02")])))
        old = self.run_cfg(cfg_of(crit("x", dim="stability", axis="ops", target="real", ev=[ev("2026-12-01")])))
        self.assertEqual(fresh["criteria"][0]["state"], "MET")
        self.assertEqual(old["criteria"][0]["state"], "PARTIAL")  # 14일 이상이면 낡음 → 코드 수준
        self.assertFalse(old["ops_ready"])

    def test_simulated_capped_at_synthetic(self):
        e = doc(level="real", at="2026-12-15", basis_note="n", simulated=True)
        r = self.run_cfg(cfg_of(crit("x", dim="performance", axis="ops", target="real", ev=[e]), kind="simulated"))
        self.assertEqual(r["criteria"][0]["level"], "synthetic")
        self.assertEqual(r["criteria"][0]["state"], "PARTIAL")
        self.assertFalse(r["ops_ready"])

    def test_fail_evidence_scores_zero(self):
        r = self.run_cfg(cfg_of(crit("x", ev=[doc(result="FAIL")])))
        self.assertEqual(r["criteria"][0]["state"], "FAIL")
        self.assertEqual(r["scores"]["dev"], 0.0)


class ReviewFixes(Fixture):
    """GPT 12-15 #318 검토: 성과 근거 정책 채점 시점 적용 · 미래 관측일 · stable 유효기간."""

    def ops(self, ev):
        return self.run_cfg(cfg_of(crit("x", dim="stability", axis="ops", target="real", ev=[ev])))["criteria"][0]

    def test_future_observation_date_is_unknown(self):
        r = self.ops(doc(level="real", at="2027-01-01", basis_note="n"))
        self.assertEqual(r["state"], "UNKNOWN")

    def test_bad_date_is_unknown(self):
        self.assertEqual(self.ops(doc(level="real", at="어제", basis_note="n"))["state"], "UNKNOWN")

    def test_stable_needs_span_and_fresh_last_observation(self):
        ev = lambda since, at: doc(level="stable", since=since, at=at, basis_note="n")
        self.assertEqual(self.ops(ev("2026-11-01", "2026-12-14"))["level"], "stable")
        self.assertEqual(self.ops(ev("2026-12-10", "2026-12-14"))["level"], "real")   # 기간 짧음
        self.assertEqual(self.ops(ev("2026-10-01", "2026-11-01"))["level"], "code")   # 마지막 관측이 낡음
        self.assertEqual(self.ops(ev("2026-12-14", "2026-12-01"))["state"], "UNKNOWN")  # 시작일이 관측일보다 뒤

    def test_performance_non_doc_evidence_ignored_at_scoring(self):
        """검증을 건너뛰고 평가기에 직접 넘겨도 단계 근거로 성과 점수를 못 올린다."""
        c = cfg_of(crit("x", dim="performance", axis="ops", target="synthetic", ev=[dict(kind="stage", ids=["S1"])]), kind="simulated")
        r = M.criterion_state(c["projects"]["p"]["criteria"][0], {"cfg": c, "root": self.root, "today": TODAY, "stages": STAGES}, "simulated")
        self.assertNotEqual(r["state"], "MET")
        self.assertEqual(r["level"], "none")

    def test_performance_requires_flag_at_scoring(self):
        c = cfg_of(crit("x", dim="performance", axis="ops", target="synthetic", ev=[doc(level="synthetic")]), kind="simulated")
        r = M.criterion_state(c["projects"]["p"]["criteria"][0], {"cfg": c, "root": self.root, "today": TODAY, "stages": STAGES}, "simulated")
        self.assertEqual(r["state"], "UNKNOWN")

    def test_validate_rejects_non_doc_performance_and_stable_without_since(self):
        c = cfg_of(crit("x", dim="performance", ev=[dict(kind="stage", ids=["S1"])]))
        self.assertTrue(any("doc 근거만" in e for e in M.validate(c, {"p": {}})))
        c = cfg_of(crit("x", ev=[doc(level="stable", at="2026-12-01", basis_note="n")]))
        self.assertTrue(any("since" in e for e in M.validate(c, {"p": {}})))


class Verdicts(Fixture):
    ops_ok = lambda self: crit("o", dim="stability", axis="ops", target="real",
                               ev=[doc(level="real", at="2026-12-14", basis_note="n")])

    def test_close_candidate_needs_ops_real_and_low_roi(self):
        r = self.run_cfg(cfg_of(crit("i", ev=[doc()]), self.ops_ok()))
        self.assertEqual(r["verdict"], "CLOSE_CANDIDATE")
        self.assertTrue(r["draft"] and r["decider"] == "user" and r["effect"] == "none")

    def test_optional_gain_keeps_hardening(self):
        opt = crit("n", target="synthetic", ev=[doc()], effort="S", required=False)
        r = self.run_cfg(cfg_of(crit("i", ev=[doc()]), self.ops_ok(), opt))
        self.assertEqual(r["verdict"], "HARDEN_OPTIONAL")

    def test_code_done_without_ops_stops_dev(self):
        r = self.run_cfg(cfg_of(crit("i", ev=[doc()]), crit("o", dim="stability", axis="ops", target="real", ev=[doc(level="synthetic")], blocked_by=None)))
        self.assertEqual(r["verdict"], "CONTINUE")  # 운영 조건이 개발로 풀 수 있으면 계속
        r = self.run_cfg(cfg_of(crit("i", ev=[doc()])))
        self.assertEqual(r["verdict"], "STOP_DEV_VERIFY_OPS")

    def test_blocked_wait_and_fail_blocked(self):
        b = {"kind": "freeze", "note": "x"}
        r = self.run_cfg(cfg_of(crit("i", ev=[doc()]), crit("o", dim="stability", axis="ops", target="real", ev=[doc(level="code")], blocked_by=b)))
        self.assertEqual(r["verdict"], "BLOCKED_WAIT")
        r = self.run_cfg(cfg_of(crit("i", ev=[doc()]), crit("f", ev=[doc(result="FAIL")], blocked_by=b)))
        self.assertEqual(r["verdict"], "BLOCKED_WAIT")
        r = self.run_cfg(cfg_of(crit("i", ev=[doc()]), crit("f", ev=[doc(result="FAIL")])))
        self.assertEqual(r["verdict"], "FIX_FAILURE")

    def test_insufficient_and_archived(self):
        r = self.run_cfg(cfg_of(crit("a", ev=[]), crit("b", ev=[]), crit("c", ev=[doc()])))
        self.assertEqual(r["verdict"], "INSUFFICIENT_EVIDENCE")
        self.assertEqual(self.run_cfg(cfg_of(crit("a", ev=[])), status="archived")["verdict"], "ARCHIVED")

    def test_no_verdict_closes_anything(self):
        """판정은 초안: 어떤 결과에도 effect 가 none, 결정자는 사용자."""
        for ev in ([], [doc()], [doc(result="FAIL")]):
            r = self.run_cfg(cfg_of(crit("a", ev=ev)))
            self.assertEqual((r["draft"], r["decider"], r["effect"]), (True, "user", "none"))


class FaultInjection(Fixture):
    """판정 기준이 실제로 걸러내는지: 근거를 망가뜨리면 판정이 나빠져야 한다."""

    def good(self):
        return cfg_of(crit("i", ev=[doc(contains="PASS")]),
                      crit("o", dim="stability", axis="ops", target="real", ev=[doc(level="real", at="2026-12-14", basis_note="n", contains="PASS")]))

    def test_baseline_is_close_candidate(self):
        self.assertEqual(self.run_cfg(self.good())["verdict"], "CLOSE_CANDIDATE")

    def test_deleting_evidence_file_downgrades(self):
        (self.root / "r" / "a.md").unlink()
        self.assertNotEqual(self.run_cfg(self.good())["verdict"], "CLOSE_CANDIDATE")

    def test_changing_phrase_downgrades(self):
        (self.root / "r" / "a.md").write_text("다른 내용", encoding="utf-8")
        self.assertNotEqual(self.run_cfg(self.good())["verdict"], "CLOSE_CANDIDATE")

    def test_advancing_clock_makes_real_evidence_stale(self):
        self.assertNotEqual(self.run_cfg(self.good(), today=date(2027, 1, 20))["verdict"], "CLOSE_CANDIDATE")

    def test_injected_fail_blocks_close(self):
        c = self.good()
        c["projects"]["p"]["criteria"][0]["evidence"].append(doc(result="FAIL"))
        self.assertEqual(self.run_cfg(c)["verdict"], "FIX_FAILURE")

    def test_injected_revenue_evidence_is_rejected(self):
        c = self.good()
        c["projects"]["p"]["criteria"][0]["evidence"].append(dict(kind="revenue", amount=100))
        with self.assertRaises(ValueError):
            self.run_cfg(c)


class Claims(Fixture):
    def test_overclaim_rejected(self):
        res = M.evaluate(cfg_of(crit("i", ev=[doc()])), self.root, TODAY, churn_on=False, stages=STAGES, units={"p": {"status": "active"}})
        self.assertTrue(M.claim_check(res, "p", "IMPLEMENTED")[0])
        self.assertFalse(M.claim_check(res, "p", "SYNTHETIC_PASS")[0])
        self.assertFalse(M.claim_check(res, "p", "OPERATIONAL_PASS")[0])
        self.assertFalse(M.claim_check(res, "p", "완료")[0])
        self.assertFalse(M.claim_check(res, "nope", "PLANNED")[0])


class Churn(Fixture):
    def git(self, *a):
        subprocess.run(["git", "-C", str(self.root / "r"), *a], check=True, capture_output=True)

    def test_repeated_same_file_and_subject_is_suspect(self):
        self.git("init", "-q")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "t")
        for i in range(4):
            (self.root / "r" / "hot.py").write_text(str(i), encoding="utf-8")
            self.git("add", "-A")
            self.git("commit", "-q", "-m", f"fix hot path {i}")
        (self.root / "r" / "data").mkdir()
        (self.root / "r" / "data" / "x.csv").write_text("1", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "auto")
        out = M.churn("r", self.root, 30, date.today(), BASE | {"thresholds": BASE["thresholds"]})
        self.assertTrue(out["ok"])
        self.assertIn("hot.py", out["hot_files"])
        self.assertNotIn("data/x.csv", out["hot_files"])
        self.assertTrue(out["suspect"])

    def test_no_git_is_unreadable_not_clean(self):
        out = M.churn("r", self.root, 30, TODAY, BASE)
        self.assertFalse(out["ok"])


class RealRegistry(unittest.TestCase):
    def test_goal_file_is_valid_against_registry(self):
        import registry
        errs = M.validate(M.load(), registry.by_id(registry.load()))
        self.assertEqual(errs, [])

    def test_without_siblings_nothing_is_closeable(self):
        with tempfile.TemporaryDirectory() as t:
            res = M.evaluate(root=t, today=TODAY, churn_on=False)
        for p in res["projects"]:
            self.assertNotEqual(p["verdict"], "CLOSE_CANDIDATE", p["id"])
            self.assertFalse(p["ops_ready"], p["id"])

    def test_module_is_read_only_and_offline(self):
        src = (ROOT / "dashboard" / "maturity.py").read_text(encoding="utf-8")
        for bad in ("urllib", "requests", "socket", ".write_text(", "open(", "anthropic", "os.remove"):
            self.assertNotIn(bad, src.replace("capture_output", ""), bad)


if __name__ == "__main__":
    unittest.main()
