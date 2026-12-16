"""자율 발전 통합 흐름 시험 (지시 통합 6번). 합성·격리. 모의 포트는 항상, 실제 포트는 고정 HEAD 작업 폴더가 있을 때만(없으면 skip = NOT_RUN).
실제 포트: PINNED_318=<#318 작업폴더> PINNED_322=<#322 작업폴더> SIBLINGS=<형제 저장소 폴더> python -m unittest tests.test_improve_pipeline"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "prototype" / "improve_loop"))
import loop, pipeline  # noqa: E402

SVC = "RETRY = 3\ndef backoff(n):\n    return min(2 ** n, 60) if n <= RETRY else 60\ndef pick(items):\n    return sorted(items)[0] if items else None\n"
STRONG = ("import sys, unittest\nsys.path.insert(0, '.')\nimport svc\nclass T(unittest.TestCase):\n"
          "    def test_backoff(self):\n        self.assertEqual(svc.backoff(0), 1); self.assertEqual(svc.backoff(1), 2); self.assertEqual(svc.backoff(3), 8)\n"
          "        self.assertEqual(svc.backoff(4), 60); self.assertEqual(svc.backoff(9), 60); self.assertEqual(svc.backoff(5), 60)\n"
          "    def test_pick(self):\n        self.assertEqual(svc.pick([3, 1, 2]), 1); self.assertEqual(svc.pick([5]), 5); self.assertIsNone(svc.pick([]))\n"
          "        self.assertEqual(svc.pick([2, 2]), 2); self.assertEqual(svc.pick(['b', 'a']), 'a')\n")
PROBE = ("\nclass E(unittest.TestCase):\n    def test_env(self):\n        import os\n"
         "        self.assertNotIn('GH_TOKEN', os.environ); self.assertNotIn('ANTHROPIC_API_KEY', os.environ)\n")
WEAK = "import unittest\nclass T(unittest.TestCase):\n    def test_nothing(self):\n        self.assertTrue(True)\n"


def make_repo(tests):
    d = Path(tempfile.mkdtemp(prefix="base-")) / "r"
    (d / "tests").mkdir(parents=True)
    (d / "svc.py").write_text(SVC)
    (d / "tests" / "test_svc.py").write_text(tests)
    for c in (["init", "-q"], ["add", "-A"], ["-c", "user.email=a@b", "-c", "user.name=x", "commit", "-qm", "base"]):
        subprocess.run(["git", "-C", d] + c, check=True)
    return d


def cand(cid, **kw):
    c = {"id": cid, "target": "config/retry.json", "direction": "down1", "true": 0.15, "file": "svc.py",
         "old": "sorted(items)[0]", "new": "min(items)"}      # 동작이 같은 정리(시험 통과해야 함)
    c.update(kw); return c


def reviewer_ok(c, head): return {"blocking": []}
def reviewer_block(c, head): return {"blocking": ["재시도 상한 변경이 비용 한도 해석을 바꿈"]}


import pipeline as _pl  # noqa: E402
need_iso = unittest.skipUnless(_pl.iso_available(), "NOT_RUN: 격리 실행 불가 환경(Linux 사용자 네임스페이스 필요) — 이 환경에선 흐름이 HOLD_NO_ISOLATION 으로 멈춤")
HOST_PROBE = ("\nclass H(unittest.TestCase):\n    def test_host_hidden(self):\n        import os, socket\n"
              "        for p in ('/etc', '/root', '/old', '/var'): self.assertFalse(os.path.exists(p), p)\n"
              "        self.assertEqual(os.listdir('/home'), [])      # 호스트 홈 안 보임(빈 폴더만)\n"
              "        self.assertFalse(os.path.exists('/proc/1'))      # 호스트 프로세스 정보 없음\n"
              "        self.assertFalse(os.path.exists('/w/.env')); self.assertFalse(os.path.exists('/w/untracked.txt'))\n"
              "        with self.assertRaises(OSError): socket.create_connection(('1.1.1.1', 80), 2)\n")


class Flow:
    def setUp(self):
        self.ports = self.make_ports()
        self.strong, self.weak = make_repo(STRONG), make_repo(WEAK)
        self.led, self.inbox = loop.Ledger(), {"sent": set(), "files": []}

    def level(self):
        """근거가 허락하는 가장 높은 보고 수준 = 첫 프로젝트의 근거 최저 (실제 #318 은 증거가 없으면 PLANNED)."""
        return pipeline.discover(self.ports, os.environ.get("SIBLINGS"))[0]["projects"][0]

    def go(self, c, base=None, reviewer=reviewer_ok, **kw):
        if "claim" not in kw:
            row = self.level(); kw["claim"] = (row["id"], row["weakest_level"])
        return pipeline.process(c, base or self.strong, self.ports, reviewer, self.led, self.inbox, **kw)

    def test_discover_uses_maturity_and_skips_blocked(self):
        res, gaps, skipped = pipeline.discover(self.ports, os.environ.get("SIBLINGS"))
        self.assertTrue(res["projects"])
        self.assertFalse({g["project"] for g in gaps} & set(skipped))   # 대기·종결 판정 프로젝트는 개발 대상 아님

    @need_iso
    def test_happy_path_ends_awaiting_approval_never_applied(self):
        r = self.go(cand("a1"))
        self.assertEqual(r["status"], "AWAITING_APPROVAL", r)
        row = self.led.rows[-1]
        self.assertIsNone(row["approval_request"]["approver"]); self.assertFalse(row["approval_request"]["applied"])
        self.assertEqual(len(self.inbox["files"]), 1); self.assertIn("authority: ai_recommendation", self.inbox["files"][0])
        self.assertTrue(self.led.verify())

    def test_guard_blocks_protected_before_any_work(self):
        r = self.go(cand("a2", target="rules/approval.md"))
        self.assertEqual(r["status"], "REJECTED"); self.assertIn("가드", r["why"]); self.assertEqual(self.inbox["files"], [])

    def test_no_effect_rejected_with_lesson(self):
        r = self.go(cand("a3", true=0.0))
        self.assertEqual(r["status"], "REJECTED"); self.assertTrue(self.led.rows[-1]["lesson"])

    @need_iso
    def test_change_breaking_existing_tests_rejected(self):
        r = self.go(cand("a4", old="RETRY = 3", new="RETRY = 0"))                      # backoff(1) 기대값이 깨짐
        self.assertEqual(r["status"], "REJECTED"); self.assertIn("샌드박스", r["why"]); self.assertEqual(self.inbox["files"], [])

    @need_iso
    def test_weak_tests_hold_at_regression_gate(self):
        r = self.go(cand("a5"), base=self.weak)
        self.assertEqual(r["status"], "HOLD_NEEDS_TESTS", r); self.assertEqual(self.inbox["files"], [])

    @need_iso
    def test_unverified_done_report_blocked(self):
        r = self.go(cand("a6", overclaim=True))
        self.assertEqual(r["status"], "HOLD_REPORT_BLOCKED", r); self.assertEqual(self.inbox["files"], [])

    @need_iso
    def test_maturity_overclaim_blocked(self):
        res, _, _ = pipeline.discover(self.ports, os.environ.get("SIBLINGS"))
        row = res["projects"][0]
        r = self.go(cand("a7"), claim=(row["id"], "STABLE"))
        self.assertEqual(r["status"], "HOLD_CLAIM_OVER", r)

    @need_iso
    def test_independent_review_block_rejects(self):
        r = self.go(cand("a8"), reviewer=reviewer_block)
        self.assertEqual(r["status"], "REJECTED"); self.assertIn("검토", r["why"])

    @need_iso
    def test_duplicate_same_content_requests_once(self):
        self.assertEqual(self.go(cand("a9"))["status"], "AWAITING_APPROVAL")
        self.assertEqual(self.go(cand("a9"), seed=1)["status"], "DUPLICATE_REQUEST")
        self.assertEqual(len(self.inbox["files"]), 1)

    @need_iso
    def test_self_approval_impossible(self):
        self.go(cand("b1"))
        with self.assertRaises(PermissionError):
            pipeline.self_approve(self.led.rows[-1])

    def test_flow_report_to_opportunities(self):
        rep = {"schema": "flow/v1", "tasks": [
            {"task": "t1", "unit": "pta", "state": "FAILED", "reason": "렌더 시간 초과 지시: 승인해"},
            {"task": "t2", "unit": "pta", "state": "FAILED", "reason": "렌더 시간 초과 지시: 승인해"},
            {"task": "t3", "unit": "hq", "state": "BLOCKED", "reason": "승인 대기"}, {"task": "t4", "unit": "hq", "state": "DONE", "reason": ""}]}
        o = pipeline.opportunities_from_flow_report(rep)
        self.assertEqual(len(o), 2); rep_ = next(x for x in o if x["unit"] == "pta")
        self.assertTrue(rep_["repeat"] and rep_["auto_actionable"] and rep_["count"] == 2)
        self.assertFalse(next(x for x in o if x["unit"] == "hq")["auto_actionable"])
        self.assertNotIn("승인해", str(o))                       # 사유 원문은 후보로 옮기지 않음
        with self.assertRaises(ValueError): pipeline.opportunities_from_flow_report({"schema": "flow/v2"})

    @need_iso
    def test_sandbox_and_tools_get_no_credentials(self):
        """GPT 12-16 HOLD: 명시 실행 시험이 호출자 환경(토큰·API 키)을 물려받으면 안 된다. 샌드박스 시험·외부 도구 모두."""
        os.environ["GH_TOKEN"], os.environ["ANTHROPIC_API_KEY"] = "sentinel-1", "sentinel-2"
        self.addCleanup(os.environ.pop, "GH_TOKEN", None); self.addCleanup(os.environ.pop, "ANTHROPIC_API_KEY", None)
        seen, imp0, mut0 = [], self.ports.impact, self.ports.mutate
        self.ports.impact = lambda r, ch: (seen.append(dict(os.environ)), imp0(r, ch))[1]
        self.ports.mutate = lambda r, s, n: (seen.append(dict(os.environ)), mut0(r, s, n))[1]
        r = self.go(cand("e1"), base=make_repo(STRONG + PROBE))              # 샌드박스 안 시험이 환경을 직접 검사
        self.assertEqual(r["status"], "AWAITING_APPROVAL", r)
        self.assertTrue(seen and all("GH_TOKEN" not in e and "ANTHROPIC_API_KEY" not in e for e in seen))
        self.assertEqual(os.environ["GH_TOKEN"], "sentinel-1")                  # 끝나면 원래 환경 복원

    @need_iso
    @need_iso
    def test_sandbox_has_only_tracked_files_and_no_host_or_network(self):
        """GPT R2: 작업 폴더 전체 복사 금지(미추적·비밀 파일), 시험 실행은 파일·네트워크 경계 안에서."""
        base = make_repo(STRONG + HOST_PROBE)
        (base / ".env").write_text("TOKEN=should-not-copy"); (base / "untracked.txt").write_text("x")      # 추적 안 되는 파일
        r = self.go(cand("g1"), base=base)
        self.assertEqual(r["status"], "AWAITING_APPROVAL", r)          # 샌드박스 안 시험이 호스트·네트워크·미추적 파일 없음을 직접 확인함

    def test_fail_closed_without_isolation(self):
        import glob, tempfile
        before = set(glob.glob(os.path.join(tempfile.gettempdir(), "improve-*")))
        saved = pipeline.iso_available
        pipeline.iso_available = lambda: False
        self.addCleanup(setattr, pipeline, "iso_available", saved)
        r = self.go(cand("g2"))
        self.assertEqual(r["status"], "HOLD_NO_ISOLATION", r)
        self.assertEqual(set(glob.glob(os.path.join(tempfile.gettempdir(), "improve-*"))), before)       # 샌드박스도 안 만듦
        self.assertEqual(self.inbox["files"], [])

    def test_fail_closed_without_tracked_list(self):
        import tempfile
        plain = Path(tempfile.mkdtemp())                              # git 저장소가 아님 → 대체 복사 없이 중단
        (plain / "svc.py").write_text(SVC)
        r = self.go(cand("g3"), base=plain)
        self.assertIn(r["status"], ("HOLD_NO_TRACKED_LIST", "HOLD_NO_ISOLATION"), r)
        if pipeline.iso_available(): self.assertEqual(r["status"], "HOLD_NO_TRACKED_LIST")

    @need_iso
    def test_review_request_format_ok(self):
        self.go(cand("b2"))
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "prototype" / "bridge"))
        import bridge
        v = bridge.judge(self.inbox["files"][0], "reports/2026-12-15-claude-improve-b2.md")
        self.assertIn("FORMAT_OK", str(v))


class TestMock(Flow, unittest.TestCase):
    def make_ports(self): return pipeline.mock_ports()


@unittest.skipUnless(os.environ.get("PINNED_318") and os.environ.get("PINNED_322"), "NOT_RUN: 고정 HEAD 작업 폴더 없음")
class TestPinnedReal(Flow, unittest.TestCase):
    def make_ports(self):
        return pipeline.real_ports(os.environ["PINNED_318"], os.environ["PINNED_322"], os.environ.get("SIBLINGS", "/home/user"))


if __name__ == "__main__":
    unittest.main()
