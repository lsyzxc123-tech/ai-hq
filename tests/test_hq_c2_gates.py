"""관문 판정 시점·수준 분리 (Phase 8 검토 12-07): 진입(합성+승인) / 최초 실행(실제) / 종료(실제), 기능 활성화는 각자
서명 승인 관문, 실제 PASS 는 결과 파일·환경 지문·검증 항목 전체, FAIL 은 대체 이력으로만 해소, 형식만 맞는 승인은 증명 아님."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dashboard"))
import gates  # noqa: E402

NEVER = lambda c: []  # noqa: E731
FP = "f" * 64
SYN = dict(level="synthetic", result="PASS", commit="HEAD", env="ci", method="tests/test_hq_phase8.py:V3Integrity",
           basis="x", verifier="claude", recheck=["hq_core/*.py"], covers=[], replaces=None)
REAL = dict(SYN, level="real", commit="a" * 40, env="host@" + FP, method="tools/c2_host.py",
            basis="ai-hq-inbox:c2/r.json#" + "e" * 64)
APPR = dict(SYN, level="approval", verifier="user", method="chat:cmsg_0123456789abc")
OK = {"by": "user", "at": "2026-12-07", "ref": "cmsg_0123456789abc"}


def gate(gid="G", kind="blocker", req=("C2.first_run/real",), ev=(), checks=(), status="open", accepts=None):
    return {"id": gid, "kind": kind, "status": status, "required_for": list(req), "checks": list(checks),
            "evidence": list(ev), "accepts": {"suite": list(checks)} if accepts is None else accepts}


def reg(gs, steps=None, acts=None, envs=None, checks=()):
    steps = steps or [{"id": "C1", "name": "a", "state": "done", "approval": OK},
                      {"id": "C2", "name": "b", "state": "todo", "approval": dict(OK, env="host")},
                      {"id": "C3", "name": "c", "state": "todo", "approval": dict(OK, env="host")}]
    return {"gates": gs, "checks": [{"id": c} for c in checks], "cutover": steps, "activations": acts or [],
            "environments": {"host": {"fingerprint": FP}} if envs is None else envs}


class Files(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(gates, "ARTIFACT_CHECK", lambda *a: True)
        p.start()
        self.addCleanup(p.stop)


class Points(Files):
    def test_entry_needs_no_real_evidence_but_first_run_does(self):
        d = reg([gate(req=["C2.entry/synthetic", "C2.first_run/real"], ev=[SYN])])
        c2 = gates.readiness(d, NEVER)["cutover"][1]
        self.assertEqual((c2["may_start"], c2["may_run"]), (True, False))      # 순환 없음: 실제 증거는 그 호스트에서
        d["gates"][0]["evidence"].append(REAL)
        c2 = gates.readiness(d, NEVER)["cutover"][1]
        self.assertEqual((c2["may_start"], c2["may_run"]), (True, True))

    def test_exit_gaps_block_next_step(self):
        d = reg([gate(req=["C2.exit/real"])])
        r = gates.readiness(d, NEVER)["cutover"]
        self.assertEqual(r[1]["exit_gaps"], ["G"])
        self.assertIn("C2 미완료", r[2]["blocking"])
        d["cutover"][1]["state"] = "done"
        self.assertTrue(any("done with gaps" in e for e in gates.errors(d, NEVER)))

    def test_plan_doc_must_exist(self):
        d = reg([])
        d["cutover"][1]["plan"] = "docs/NOPE.md"
        self.assertIn("C2 시험 계획 없음", gates.readiness(d, NEVER)["cutover"][1]["blocking"])
        d["cutover"][1]["plan"] = "docs/C2_HOST_RUNBOOK.md"
        self.assertTrue(gates.readiness(d, NEVER, check=False)["cutover"][1]["may_start"])

    def test_c3_step_needs_signed_approval(self):
        d = reg([])
        d["cutover"][1]["state"] = "done"
        self.assertIn("C3 서명 승인 없음", gates.readiness(d, NEVER)["cutover"][2]["blocking"])
        d["cutover"][2]["approval"] = dict(OK, audit=7, env="host")
        self.assertIn("C3 서명 승인 없음", gates.readiness(d, NEVER)["cutover"][2]["blocking"])  # 확인 못 함
        with mock.patch.object(gates, "SIGNED_CHECK", lambda n, w=None, **k: n == 7):
            self.assertTrue(gates.readiness(d, NEVER)["cutover"][2]["may_start"])

    def test_step_approval_ref_must_be_a_chat_message(self):
        d = reg([])
        d["cutover"][1]["approval"] = dict(OK, ref="사용자 채팅")
        self.assertTrue(gates.errors(d, NEVER))
        self.assertFalse(gates.readiness(d, NEVER)["cutover"][1]["may_start"])


class RealEvidence(Files):
    def test_real_pass_must_cover_every_check(self):
        g = gate(checks=["V1", "V2"], ev=[dict(REAL, covers=["V1"])])
        envs = {"host": {"fingerprint": FP}}
        self.assertFalse(gates.gate_view(g, NEVER, envs)["met"]["real"])
        g["evidence"].append(dict(REAL, covers=["V2"]))
        self.assertTrue(gates.gate_view(g, NEVER, envs)["met"]["real"])

    def test_environment_change_outside_code_needs_recheck(self):
        g = gate(ev=[REAL])
        self.assertEqual(gates.gate_view(g, NEVER, {"host": {"fingerprint": "0" * 64}})["real"], "RECHECK")
        self.assertEqual(gates.gate_view(g, NEVER, {})["real"], "RECHECK")

    def test_missing_result_file_is_unverified(self):
        with mock.patch.object(gates, "ARTIFACT_CHECK", gates.verify_artifact):
            v = gates.gate_view(gate(ev=[REAL]), NEVER, {"host": {"fingerprint": FP}})
        self.assertEqual(v["real"], "UNVERIFIED")
        self.assertFalse(gates.verify_artifact("../etc/passwd", "0" * 64))

    def test_fail_is_kept_and_only_a_later_pass_replaces_it(self):
        envs = {"host": {"fingerprint": FP}}
        g = gate(ev=[dict(REAL, result="FAIL"), REAL])
        self.assertEqual(gates.gate_view(g, NEVER, envs)["real"], "FAIL")      # 그냥 PASS 를 더해도 FAIL
        g["evidence"][1] = dict(REAL, replaces=0)
        v = gates.gate_view(g, NEVER, envs)
        self.assertEqual((v["real"], v["history"]), ("PASS", 1))                # 이력은 남음
        bad = reg([gate(ev=[REAL, dict(REAL, replaces=0)])])
        self.assertTrue(any("earlier FAIL" in e for e in gates.errors(bad, NEVER)))
        cross = gate(ev=[dict(SYN, result="FAIL"), dict(REAL, replaces=0)])     # 다른 수준은 대체 못 함
        self.assertEqual(gates.gate_view(cross, NEVER, envs)["synthetic"], "FAIL")


class EnvironmentBinding(Files):
    """#124 검토: 서로 다른 환경의 PASS 증거를 섞지 않음, 단계 승인은 한 환경에 묶임."""
    FP2 = "9" * 64

    def envs(self):
        return {"host": {"fingerprint": FP}, "pc": {"fingerprint": self.FP2}}

    def test_one_gate_never_mixes_environments(self):
        a = dict(REAL, covers=["V1"])
        b = dict(REAL, env="pc@" + self.FP2, covers=["V2"])
        g = gate(checks=["V1", "V2"], ev=[a, b], accepts={"suite": ["V1", "V2"]})
        v = gates.gate_view(g, NEVER, self.envs())
        self.assertFalse(v["met"]["real"])                       # V1 은 host, V2 는 pc — 합쳐서 PASS 아님
        g["evidence"].append(dict(a, covers=["V1", "V2"]))
        v = gates.gate_view(g, NEVER, self.envs())
        self.assertEqual((v["met"]["real"], v["real_envs"]), (True, ["host"]))

    def test_step_counts_only_evidence_from_its_approved_host(self):
        d = reg([gate(req=["C2.first_run/real"], ev=[dict(REAL, env="pc@" + self.FP2)])], envs=self.envs())
        c2 = gates.readiness(d, NEVER)["cutover"][1]
        self.assertEqual(c2["first_run_blocking"], ["G"])        # 승인은 host, 증거는 pc
        d["cutover"][1]["approval"]["env"] = "pc"
        self.assertTrue(gates.readiness(d, NEVER)["cutover"][1]["may_run"])
        d["cutover"][1]["approval"]["env"] = "nowhere"
        self.assertIn("C2 승인 환경 미지정·미등록", gates.readiness(d, NEVER)["cutover"][1]["blocking"])
        del d["cutover"][1]["approval"]["env"]
        self.assertIn("C2 승인 환경 미지정·미등록", gates.readiness(d, NEVER)["cutover"][1]["blocking"])

    def test_entry_gates_also_use_the_approved_host(self):
        """검증: C3 진입 실제 관문도 승인 환경 증거만."""
        d = reg([gate(req=["C3.entry/real"], ev=[dict(REAL, env="pc@" + self.FP2)])], envs=self.envs())
        d["cutover"][1]["state"] = "done"
        with mock.patch.object(gates, "SIGNED_CHECK", lambda n, w=None, **k: True):
            d["cutover"][2]["approval"] = dict(OK, audit=1, env="host")
            self.assertIn("G", gates.readiness(d, NEVER, check=False)["cutover"][2]["blocking"])

    def test_fail_on_one_host_not_cleared_by_pass_on_another(self):
        fail = dict(REAL, result="FAIL")
        other = dict(REAL, env="pc@" + self.FP2, replaces=1)
        g = gate(ev=[REAL, fail, other])
        v = gates.gate_view(g, NEVER, self.envs())
        self.assertEqual(v["real"], "FAIL")                       # host 의 FAIL 이 그대로 남음
        self.assertFalse(v["met"]["real"])

    def test_activation_blocked_when_its_gates_passed_on_different_hosts(self):
        acts = [{"id": "REAL", "name": "r", "state": "off", "after": []}]
        sig = dict(APPR, method="audit:3")
        d = reg([gate("X", req=["REAL/real"], ev=[REAL]),
                 gate("Y", req=["REAL/real"], ev=[dict(REAL, env="pc@" + self.FP2)]),
                 gate("G-R", "approval", ["REAL/signed"], [sig])], acts=acts, envs=self.envs())
        with mock.patch.object(gates, "SIGNED_CHECK", lambda n, w=None, **k: True):
            r = gates.readiness(d, NEVER)["activations"][0]
            self.assertIn("REAL 실제 증거 환경이 서로 다름", r["blocking"])

    def test_signed_step_approval_bound_to_host_and_version(self):
        d = reg([])
        d["cutover"][1]["state"] = "done"
        d["cutover"][2]["approval"] = dict(OK, audit=7, env="host")
        seen = []
        with mock.patch.object(gates, "SIGNED_CHECK", lambda n, w=None, **k: seen.append(k) or True):
            gates.readiness(d, NEVER)
        self.assertEqual(seen[0]["scope"], "host")
        self.assertEqual(seen[0]["version"], gates.definition_version(d["cutover"][2]))
        self.assertEqual((seen[0]["at"], seen[0]["ref"]), (OK["at"], OK["ref"]))


class Approvals(Files):
    def test_chat_approval_is_real_level_but_not_signed(self):
        g = gate(kind="approval", req=["A3/signed"], ev=[APPR])
        v = gates.gate_view(g, NEVER)
        self.assertEqual((v["met"]["real"], v["met"]["signed"]), (True, False))
        self.assertTrue(gates.record_errors(dict(APPR, method="chat:사용자")))
        self.assertTrue(gates.record_errors(dict(APPR, verifier="claude")))

    def test_audit_approval_signed_only_when_checked(self):
        g = gate(kind="approval", req=["A3/signed"], ev=[dict(APPR, method="audit:12")])
        self.assertEqual(gates.gate_view(g, NEVER)["approval"], "UNVERIFIED")
        with mock.patch.object(gates, "SIGNED_CHECK", lambda n, w=None, **k: n == 12):
            self.assertTrue(gates.gate_view(g, NEVER)["met"]["signed"])
        with mock.patch.object(gates, "SIGNED_CHECK", lambda n, w=None, **k: False):
            self.assertFalse(gates.gate_view(g, NEVER)["met"]["real"])


class Activations(Files):
    def acts(self):
        return [{"id": "A3", "name": "a", "state": "off", "after": []},
                {"id": "A4", "name": "b", "state": "off", "after": ["A3"]}]

    def test_each_activation_needs_its_own_signed_approval_gate(self):
        d = reg([gate("T", req=["A3/real", "C3.entry/real"], ev=[REAL])], acts=self.acts())
        errs = gates.errors(d, NEVER)
        self.assertTrue(any("A3 has no approval gate" in e for e in errs))
        self.assertTrue(any("A4 has no approval gate" in e for e in errs))
        d["activations"][0]["approval"] = OK
        self.assertTrue(any("not inline" in e for e in gates.errors(d, NEVER)))

    def test_activation_order_and_signed_approval(self):
        sig = dict(APPR, method="audit:3")
        d = reg([gate("T", req=["A3/real", "A4/real", "C3.entry/real"], ev=[REAL]),
                 gate("G-A3", "approval", ["A3/signed"], [sig]),
                 gate("G-A4", "approval", ["A4/signed"], [dict(sig, method="audit:4")])],
                acts=self.acts())
        r = {a["id"]: a for a in gates.readiness(d, NEVER)["activations"]}
        self.assertFalse(r["A3"]["may_activate"])                              # 서명 확인 안 됨
        with mock.patch.object(gates, "SIGNED_CHECK", lambda n, w=None, **k: True):
            r = {a["id"]: a for a in gates.readiness(d, NEVER)["activations"]}
            self.assertTrue(r["A3"]["may_activate"])
            self.assertIn("A3 먼저", r["A4"]["blocking"])                       # 순서
            d["activations"][1]["state"] = "on"
            self.assertTrue(any("A4 is on" in e for e in gates.errors(d, NEVER)))

    def test_c4_approval_does_not_switch_on_activations(self):
        d = reg([gate("G-P8", "approval", ["C4.entry/signed"], [dict(APPR, method="audit:1")])], acts=self.acts())
        with mock.patch.object(gates, "SIGNED_CHECK", lambda n, w=None, **k: True):
            self.assertTrue(all(not a["may_activate"] for a in gates.readiness(d, NEVER)["activations"]))


class Register(unittest.TestCase):
    """registry/stages.json 배치가 사용자 검토(12-07) 요구대로인지."""

    def setUp(self):
        self.d = gates.load()
        self.req = {g["id"]: set(g["required_for"]) for g in self.d["gates"]}

    def test_no_real_evidence_required_to_enter_c2(self):
        self.assertFalse([g for g, r in self.req.items() if {"C2.entry/real", "C2.entry/signed"} & r])
        for g, r in self.req.items():
            if "C2.first_run/real" in r:
                self.assertIn("C2.entry/synthetic", r, g)                   # 들어가기 전에 합성으로 준비됨

    def test_feature_gates_before_their_activation(self):
        self.assertTrue({"A3/real", "C4.entry/real"} <= self.req["G-A3-TOCTOU"])
        self.assertTrue({"A4/real", "C4.entry/real"} <= self.req["G-A4-SIGN"])
        self.assertIn("ISOLATION/real", self.req["G-P5-EVIDENCE"])
        self.assertIn("LESSON/signed", self.req["G-P7-APPLY"])
        for g in ("G-P3-MODEL", "G-P5-REAL", "G-P6-REAL"):
            self.assertIn("REAL/signed", self.req[g])
        self.assertEqual(self.req["G-P8"], {"C4.entry/signed"})

    def test_isolation_scope_matches_its_activation(self):
        from hq_core.connect import Hub
        on = next(a for a in self.d["activations"] if a["id"] == "ISOLATION")["state"] == "on"
        self.assertEqual(Hub.ISOLATION, "full" if on else "limited")

    def test_everything_off_and_c2_waits_only_for_user(self):
        # 이 시험은 "C2 승인 직전" 구조를 본다. 실제 등록부는 12-26 서명 뒤 C2 가 done 이고 그 증거는 비공개 보관함에서만
        # 검증되므로(CI 에는 보관함·서명 키가 없다), 같은 등록부에서 C2 승인·상태만 승인 전으로 되돌린 사본으로 본다.
        import copy
        d = copy.deepcopy(self.d)
        c2s = next(c for c in d["cutover"] if c["id"] == "C2")
        c2s["state"], c2s["approval"] = "todo", None
        r = gates.readiness(d)
        self.assertEqual(r["broken"], [])
        self.assertTrue(all(a["state"] == "off" and not a["may_activate"] for a in r["activations"]))
        c2 = r["cutover"][1]
        self.assertEqual(c2["blocking"], ["C2 사용자 승인 없음"])
        self.assertFalse(c2["may_run"])


if __name__ == "__main__":
    unittest.main()
