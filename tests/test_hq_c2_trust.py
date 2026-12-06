"""#123 검토(12-07): 실제 증거 신뢰성(생성 도구·검증 범위·필수 결과 종류), first_run 순환 없음, suite ≠ 운영 통제,
사용자 서명 승인(Ed25519, AI 는 개인 키 없음)."""
import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "dashboard"))
sys.path.insert(0, str(ROOT / "tools"))
import approve  # noqa: E402
import c2_host  # noqa: E402
import gates  # noqa: E402
from test_hq_c2_gates import FP, NEVER, REAL, gate  # noqa: E402

ENVS = {"host": {"fingerprint": FP}}


class Evidence(unittest.TestCase):
    def setUp(self):
        self.inbox = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.inbox, True)
        for p in (mock.patch.object(gates, "INBOX", self.inbox), mock.patch.object(gates, "TOOL_SHA_AT", lambda c: "t" * 64),
                  mock.patch.object(gates, "ATTEST_CHECK", lambda *a, **k: True)):
            p.start()
            self.addCleanup(p.stop)

    def result(self, name, kind, **kw):
        body = {"tool": "c2_host", "kind": kind, "result": "PASS", "commit": REAL["commit"], "fingerprint": FP,
                "tool_sha": "t" * 64, "checks": [{"id": c, "result": "PASS"} for c in gates.RESULT_SCOPE[kind]]}
        body.update(kw)
        f = self.inbox / name
        f.write_text(json.dumps(body))
        return dict(REAL, basis="ai-hq-inbox:%s#%s" % (name, hashlib.sha256(f.read_bytes()).hexdigest()), covers=["V5"])

    def restore_gate(self, *recs):
        return gate(checks=["V5"], ev=list(recs), accepts={"drill": ["V5"], "restore": ["V5"]},
                    req=["C2.exit/real"]) | {"require": ["drill", "restore"]}

    def test_every_required_kind_must_be_present(self):
        drill = self.result("d.json", "drill")
        self.assertFalse(gates.gate_view(self.restore_gate(drill), NEVER, ENVS)["met"]["real"])   # 스냅샷만으론 부족
        both = self.restore_gate(drill, self.result("r.json", "restore"))
        self.assertTrue(gates.gate_view(both, NEVER, ENVS)["met"]["real"])

    def test_failed_scope_item_or_other_generator_never_counts(self):
        bad = self.result("r.json", "restore", checks=[{"id": c, "result": "PASS" if c != "approval_revoked" else "FAIL"}
                                                        for c in gates.RESULT_SCOPE["restore"]])
        g = self.restore_gate(self.result("d.json", "drill"), bad)
        self.assertFalse(gates.gate_view(g, NEVER, ENVS)["met"]["real"])
        g = self.restore_gate(self.result("d.json", "drill"), self.result("r2.json", "restore", tool_sha="0" * 64))
        self.assertFalse(gates.gate_view(g, NEVER, ENVS)["met"]["real"])

    def test_unsigned_result_file_is_not_real_evidence(self):
        """검증 1차 #3: 보관함에 손으로 쓴 결과 파일은 사용자 서명(evidence:<sha>) 없으면 PASS 아님."""
        both = self.restore_gate(self.result("d.json", "drill"), self.result("r.json", "restore"))
        with mock.patch.object(gates, "ATTEST_CHECK", None):
            self.assertFalse(gates.gate_view(both, NEVER, ENVS)["met"]["real"])
        with mock.patch.object(gates, "ATTEST_CHECK", lambda *a, **k: False):
            self.assertEqual(gates.gate_view(both, NEVER, ENVS)["real"], "UNVERIFIED")

    def test_reboot_must_follow_a_soak_of_this_gate(self):
        soak = self.result("s.json", "soak")
        sd = soak["basis"].rsplit("#", 1)[1]
        acc = {"soak": ["V4"], "reboot": ["V4"]}

        def host(*recs):
            return gate(checks=["V4"], ev=[dict(r, covers=["V4"]) for r in recs], accepts=acc,
                        req=["C2.exit/real"]) | {"require": ["soak", "reboot"]}
        lone = self.result("rb.json", "reboot", previous_sha256="0" * 64)
        self.assertFalse(gates.gate_view(host(soak, lone), NEVER, ENVS)["met"]["real"])
        linked = self.result("rb2.json", "reboot", previous_sha256=sd)
        self.assertTrue(gates.gate_view(host(soak, linked), NEVER, ENVS)["met"]["real"])

    def test_malformed_require_never_met_and_never_crashes(self):
        drill = self.result("d.json", "drill")
        for bad in (5, None, "drill", [["x"]]):
            g = self.restore_gate(drill) | {"require": bad}
            self.assertFalse(gates.gate_view(g, NEVER, ENVS)["met"]["real"], bad)


class Placement(unittest.TestCase):
    def setUp(self):
        self.d = gates.load()
        self.g = {g["id"]: g for g in self.d["gates"]}

    def test_first_run_needs_only_static_checks(self):
        # suite·drill·restore·soak 는 그 자체가 실행이라 최초 실행 조건이 될 수 없음 (순환 없음)
        for g in self.g.values():
            if "C2.first_run/real" in g["required_for"]:
                self.assertTrue(set(g.get("require", [])) <= {"preflight", "keys"}, g["id"])
                self.assertTrue(g.get("require"), g["id"])

    def test_host_regression_suite_is_never_control_evidence(self):
        users = [g["id"] for g in self.g.values() if "suite" in g.get("accepts", {})]
        self.assertEqual(users, ["G-C2-SUITE"])
        self.assertEqual(self.g["G-C2-SUITE"]["checks"], [])

    def test_review_mapping(self):
        self.assertEqual(self.g["G-P2-KEYS"]["require"], ["keys"])
        self.assertEqual(set(self.g["G-1B-RESTORE"]["require"]), {"drill", "restore"})
        self.assertEqual(set(self.g["G-HOST"]["require"]), {"soak", "reboot"})
        self.assertEqual(self.g["G-P3-PRECALL"]["require"], ["precall"])
        self.assertIn("REAL/real", self.g["G-P3-PRECALL-LIVE"]["required_for"])        # 실제 모델 전 별도 검증
        self.assertNotIn("accepts", self.g["G-P3-PRECALL-LIVE"])

    def test_metadata_endpoint_must_be_blocked(self):
        self.assertIn(("169.254.169.254", 80), c2_host.PROBES)


class SignedApprovals(unittest.TestCase):
    V, ENV, TODAY = "a" * 16, "c2-host", "2026-12-21"

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.priv = self.dir / "approver.key"
        self.pub = self.dir / "approver.pub"
        self.pub.write_text(approve.keygen(self.priv) + "\nref cmsg_0123456789pub\n")
        self.ledger = self.dir / "signed.jsonl"
        p = mock.patch.dict(os.environ, {"HQ_APPROVER_FP": gates.approver_fingerprint(self.pub)[0]})
        p.start()
        self.addCleanup(p.stop)

    def sign(self, seq, what, key=None, scope=None, version=None, until="2026-12-31", at="2026-12-20",
             ref="cmsg_0123456789abc"):
        return approve.sign(key or self.priv, seq, what, at, ref, scope or self.ENV, version or self.V, until)

    def add(self, line):
        with self.ledger.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    def check(self, n, what, **kw):
        kw = dict({"scope": self.ENV, "version": self.V, "today": self.TODAY, "key_path": self.pub,
                   "ledger": self.ledger}, **kw)
        return gates.ledger_check(n, what, **kw)

    def test_signed_line_approves_exactly_one_decision(self):
        self.add(self.sign(1, "C3"))
        self.assertTrue(self.check(1, "C3"))
        self.assertFalse(self.check(1, "C4"))                     # 다른 결정에 못 씀
        self.assertFalse(self.check(2, "C3"))

    def test_bound_to_environment_version_and_expiry(self):
        """#124 검토: 서명 승인 = 실제 대상·범위(환경)·버전·만료."""
        self.add(self.sign(1, "C3"))
        self.assertFalse(self.check(1, "C3", scope="c2-other"))          # 다른 호스트
        self.assertFalse(self.check(1, "C3", version="b" * 16))          # 승인 뒤 대상 정의가 바뀜
        self.assertFalse(self.check(1, "C3", today="2027-01-01"))        # 만료
        with self.assertRaises(SystemExit):
            self.sign(2, "C4", until="2027-06-01")                         # 90일 넘는 유효 기간은 도구가 거부
        line = json.loads(self.sign(2, "C4"))
        self.add(json.dumps(dict(line, until="2027-06-01")))              # 고쳐 써도 서명이 안 맞음
        self.assertFalse(self.check(2, "C4"))
        self.add(self.sign(4, "C4", at="2027-01-10", until="2027-02-01"))  # 미래 날짜 승인은 아직 효력 없음
        self.assertFalse(self.check(4, "C4", today="2026-12-21"))
        self.assertTrue(self.check(4, "C4", today="2027-01-10"))
        with self.assertRaises(SystemExit):
            approve.sign(self.priv, 3, "C3", "2026-12-20", "cmsg_0123456789abc", "c2-host", "a" * 16, "2026-12-19")

    def test_unpinned_key_blocks_everything(self):
        """#124 검토: 공개 키 지문 미등록(고정값 없음)이면 승인 차단."""
        self.add(self.sign(1, "C3"))
        with mock.patch.dict(os.environ, {"HQ_APPROVER_FP": ""}):
            self.assertFalse(self.check(1, "C3"))
        with mock.patch.dict(os.environ, {"HQ_APPROVER_FP": "0" * 16}):
            self.assertFalse(self.check(1, "C3"))
        self.assertTrue(self.check(1, "C3"))

    def test_forged_or_tampered_or_duplicate_lines_fail(self):
        line = json.loads(self.sign(1, "C3"))
        self.add(json.dumps(dict(line, what="C4")))               # 내용 바꿈
        self.assertFalse(self.check(1, "C4"))
        self.add(json.dumps(dict(line, scope="c2-other")))
        self.assertFalse(self.check(1, "C3", scope="c2-other"))
        self.ledger.unlink()
        other = self.dir / "other.key"
        approve.keygen(other)
        self.add(self.sign(1, "C3", key=other))                   # 다른 키
        self.assertFalse(self.check(1, "C3"))
        self.ledger.unlink()
        self.add(self.sign(1, "C3"))
        self.add(self.sign(1, "G-A3"))                            # 같은 번호 두 번
        self.assertFalse(self.check(1, "C3"))

    def test_signed_line_must_match_step_date_and_message(self):
        """검증 1차 #4: 다른 채팅 메시지를 근거로 한 서명 줄로 이 단계 승인을 대신 못 함."""
        self.add(self.sign(1, "C3", ref="cmsg_AAAAAAAAAAAA"))
        self.assertTrue(self.check(1, "C3", at="2026-12-20", ref="cmsg_AAAAAAAAAAAA"))
        self.assertFalse(self.check(1, "C3", at="2026-12-20", ref="cmsg_BBBBBBBBBBBB"))
        self.assertFalse(self.check(1, "C3", at="2026-12-21", ref="cmsg_AAAAAAAAAAAA"))

    def test_public_key_needs_user_message_and_malformed_ledger_fails_closed(self):
        self.add(self.sign(1, "C3"))
        bare = self.dir / "bare.pub"
        bare.write_text(self.pub.read_text().split()[0])
        self.assertFalse(self.check(1, "C3", key_path=bare))       # 사용자 등록 메시지 없는 키
        self.add("[1, 2]")                                                     # 객체 아닌 줄: 죽지 않음
        self.add('{"seq": 1, "what": "x"}')                                    # 서명 없는 같은 번호: 취소 못 함
        self.add("not json")
        self.assertTrue(self.check(1, "C3"))                                   # 검증 2차 #2: 남이 쓴 줄로 승인 무효화 불가
        self.assertEqual(gates.ledger_problems(self.pub, self.ledger), {"unverified_lines": 3, "reused_numbers": []})

    def test_signing_tool_refuses_used_number(self):
        self.add(self.sign(3, "C3"))
        f = self.dir / "a.json"
        f.write_text('{"commit": "%s"}' % ("c" * 40))
        args = ["--private", str(self.priv), "--seq", "2", "--env", self.ENV, "--until", "2026-12-31",
                "--at", "2026-12-20", "--ref", "cmsg_0123456789abc", "--ledger", str(self.ledger), str(f), str(f)]
        with self.assertRaises(SystemExit):
            approve.main(["attest", *args])                                  # 2·3 중 3 이미 씀
        self.assertTrue(self.check(3, "C3"))

    def test_attestation_binds_one_result_file_env_and_commit(self):
        f = self.dir / "keys.json"
        commit = "c" * 40
        f.write_text('{"kind": "keys", "commit": "%s"}' % commit)
        digest = __import__("hashlib").sha256(f.read_bytes()).hexdigest()
        kw = {"today": self.TODAY, "key_path": self.pub}
        self.assertFalse(gates.attest_check(digest, self.ENV, commit, ledger=self.dir / "none.jsonl", **kw))
        self.add(approve.attest(self.priv, 5, [str(f)], "2026-12-20", "cmsg_0123456789abc", self.ENV, "2026-12-31"))
        self.assertTrue(gates.attest_check(digest, self.ENV, commit, ledger=self.ledger, **kw))
        self.assertFalse(gates.attest_check(digest, "c2-other", commit, ledger=self.ledger, **kw))   # 다른 환경
        self.assertFalse(gates.attest_check(digest, self.ENV, "d" * 40, ledger=self.ledger, **kw))   # 다른 커밋
        self.assertFalse(gates.attest_check("0" * 64, self.ENV, commit, ledger=self.ledger, **kw))
        self.assertFalse(gates.attest_check(digest, self.ENV, commit, ledger=self.ledger, today="2027-01-01",
                                            key_path=self.pub))                                     # 만료
        late = {"today": "2027-01-05", "key_path": self.pub}
        self.assertFalse(gates.attest_check(digest, self.ENV, commit, ledger=self.ledger, **late))   # 만료
        self.add(self.sign(6, "evidence:" + digest, version=commit, at="2027-01-04", until="2027-02-01"))
        self.assertTrue(gates.attest_check(digest, self.ENV, commit, ledger=self.ledger, **late))    # 다시 서명해 갱신
        self.add(self.sign(7, "evidence:" + digest, scope="c2-other", version=commit))
        self.assertFalse(gates.attest_check(digest, "c2-other", "d" * 40, ledger=self.ledger, **kw))
        with self.assertRaises(SystemExit):
            g = self.dir / "bad.json"
            g.write_text("[1]")
            approve.attest(self.priv, 9, [str(g)], "2026-12-20", "cmsg_0123456789abc", self.ENV, "2026-12-31")

    def test_version_changes_with_definition_and_plan(self):
        d = gates.load()
        c3 = next(x for x in d["cutover"] if x["id"] == "C3")
        v = gates.definition_version(c3)
        self.assertEqual(v, approve.version_of("C3", d))
        self.assertNotEqual(v, gates.definition_version(dict(c3, name="x")))
        self.assertEqual(v, gates.definition_version(dict(c3, state="active")))   # 진행 상태는 버전 아님
        c2 = next(x for x in d["cutover"] if x["id"] == "C2")
        with mock.patch.object(gates, "ROOT", self.dir):                   # 절차서 내용이 바뀌면 버전도 바뀜
            (self.dir / "docs").mkdir()
            (self.dir / "docs" / "C2_HOST_RUNBOOK.md").write_text("a")
            a = gates.definition_version(c2, c2["plan"])
            (self.dir / "docs" / "C2_HOST_RUNBOOK.md").write_text("b")
            self.assertNotEqual(a, gates.definition_version(c2, c2["plan"]))
            (self.dir / "tests").mkdir()
            (self.dir / "tests" / "test_x.py").write_text("a")
            b = gates.definition_version(c2, "tests/test_x.py:Case")       # 시험 메서드 계획도 그 파일 내용으로
            (self.dir / "tests" / "test_x.py").write_text("b")
            self.assertNotEqual(b, gates.definition_version(c2, "tests/test_x.py:Case"))
        g = {"id": "G", "doc": "docs/PHASE_8_VERIFY.md", "evidence": []}
        self.assertEqual(gates.definition_version(g), gates.definition_version(dict(g, evidence=[1], status="x")))

    def test_no_public_key_means_unverifiable(self):
        self.assertFalse(self.check(1, "C3", key_path=self.dir / "none.pub"))
        if not (ROOT / "registry" / "approver.pub").exists():
            self.assertIsNone(gates.SIGNED_CHECK)

    def test_private_key_file_is_owner_only_not_overwritten_and_never_in_a_repo(self):
        with self.assertRaises(SystemExit):
            approve.keygen(self.priv)
        if hasattr(__import__("os"), "getuid"):
            self.assertEqual(self.priv.stat().st_mode & 0o077, 0)
        with self.assertRaises(SystemExit):
            approve.keygen(ROOT / "registry" / "never.key")          # 저장소 안
        self.assertFalse((ROOT / "registry" / "never.key").exists())
        inbox = self.dir / "ai-hq-inbox"
        inbox.mkdir()
        with self.assertRaises(SystemExit):
            approve.keygen(inbox / "k.key")


if __name__ == "__main__":
    unittest.main()
