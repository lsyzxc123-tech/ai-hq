"""승인 원장 운영 순서 시험 (GPT 12-11 12:00 판정 #212): python -m unittest tests.test_ledger_ops_pipeline
운영 순서 = claim(로컬) → push(원격 fast-forward 만) → anchor(원격 판본으로 기준점 전진) → 실행 → finish/reap.
1 지금 운영 경로(hq-precheck 의 `ledger.py sync`)는 기준점 없이 그대로 돈다 — 호환성
2 원장과 기준점이 같은 백업에서 함께 되돌아가면 로컬 claim 은 통과한다(한계) → push 거절이 막는다. 원격까지 되돌아가면 못 막는다
3 claim / push / anchor / 실행 각 단계 뒤에 끊겨도 한 승인으로 두 번 실행되지 않는다
합성: 원격은 문자열(fast-forward 만 받는 보호 브랜치 흉내), 임시 폴더, 가짜 조회. 네트워크·유료 호출 없음."""
import os
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))
sys.path.insert(0, str(HQ))

import ledger  # noqa: E402
from tests.test_ledger import T0, orow  # noqa: E402
from tests.test_ledger_faults import NOW, RUN, SHA, TARGET, WF, Probe, appr  # noqa: E402

MERGED = {"head": SHA, "state": "closed", "merged": True, "url": "https://github.com/lsyzxc123-tech/ai-hq/pull/152"}


class OpsSyncCompat(unittest.TestCase):
    """hq-precheck.yml 은 `ledger.py sync` 만 돌리고 HQ_LEDGER_ANCHOR 를 설정하지 않는다(워크플로·스크립트 전수 grep).
    #212 의 기준점 필수는 claim·check 에만 걸리므로 지금 운영 경로는 바뀌지 않는다."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.p = Path(self.tmp.name) / "ledger.jsonl"

    def test_ops_workflows_do_not_set_the_anchor_or_call_claim(self):
        wf = HQ / ".github" / "workflows"
        for f in sorted(wf.glob("*.yml")):
            text = f.read_text(encoding="utf-8")
            self.assertNotIn(ledger.ANCHOR_ENV, text, f.name)
            for cmd in ("ledger.py claim", "ledger.py check", "ledger.py anchor", "ledger.py restored"):
                self.assertNotIn(cmd, text, f"{f.name}: {cmd} — 운영 연결은 A1 배치 승인 뒤, 이 시험도 함께 고친다")
        self.assertIn("ledger.py\" sync", (wf / "hq-precheck.yml").read_text(encoding="utf-8"))

    def test_sync_without_anchor_works_as_before(self):
        with mock.patch.dict(os.environ, {ledger.ANCHOR_ENV: ""}):
            self.assertEqual(ledger.sync(self.p, [orow("대기", text="x")], [], T0), 1)
            self.assertEqual(ledger.sync(self.p, [orow("대기", text="x")], [], T0), 0)
            self.assertTrue(ledger.verify(self.p)[0])

    def test_setting_anchor_on_the_sync_runner_without_its_file_stops_sync(self):
        # precheck 러너에 기준점 변수만 넣으면 sync 가 막힌다(워크플로는 FAIL 로 보고 원장 변경을 버림) → 넣지 않는다
        with mock.patch.dict(os.environ, {ledger.ANCHOR_ENV: str(Path(self.tmp.name) / "none.anchor")}):
            with self.assertRaises(ledger.LedgerError):
                ledger.sync(self.p, [orow("대기", text="x")], [], T0)
        self.assertFalse(self.p.exists())


class Pipeline(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = Path(self.tmp.name)
        self.path, self.anc = d / "ledger.jsonl", d / "exec" / "ledger.anchor"
        self.anc.parent.mkdir()
        env = mock.patch.dict(os.environ, {ledger.ANCHOR_ENV: str(self.anc)})
        env.start()
        self.addCleanup(env.stop)
        ledger.anchor("", init_expect=(0, ledger.GENESIS))
        self.origin = ""
        self.executed = []
        ledger.record(appr(), self.path)
        self.assertTrue(self.push())
        self.advance()

    # 원격·실행기 흉내
    def push(self):
        """보호된 원격 흉내: 지금 원격 내용으로 시작하는(fast-forward) 판본만 받는다. 실제 보관함은 보호 규칙을 못 건다(Free 플랜
        비공개) → 이 거절은 다른 기계가 먼저 올린 경우의 git 동작만 뜻하고, 강제 push 는 분리된 기준점만 잡는다."""
        local = self.path.read_text(encoding="utf-8")
        if not local.startswith(self.origin):
            return False
        self.origin = local
        return True

    def advance(self):
        return ledger.anchor(self.origin)

    def fresh_runner(self):
        """휘발 러너: 로컬 원장 = 원격 판본. 기준점 파일은 실행 기계(A1)에 남는다."""
        self.path.write_text(self.origin, encoding="utf-8")

    def run_once(self, attempt, stop_after=None, now=NOW):
        """claim → push → anchor → 실행. 실행은 push 가 받아들여지고 기준점이 전진한 뒤에만. stop_after 단계 뒤 끊김."""
        ok, why = ledger.claim_at("t1", TARGET, SHA, attempt, 0.2, now, path=self.path, run=RUN, workflow=WF)
        if not ok or stop_after == "claim":
            return ok, why
        if not self.push():
            return False, "push 거절 — 실행 금지"
        if stop_after == "push":
            return True, "push 뒤 끊김"
        self.advance()
        if stop_after == "anchor":
            return True, "anchor 뒤 끊김"
        self.executed.append(attempt)
        return True, "실행"

    def states(self, text=None):
        rows = ledger._parse(text) if text is not None else ledger.read(self.path)
        return [(r["attempt"], r["state"]) for r in rows if r.get("kind") == "실행"]


class RollbackTogether(Pipeline):
    """원장과 기준점이 같은 백업에서 함께 되돌아간 경우 (GPT 12-11 12:00: 동시 후퇴 검출 검증)."""

    def _done_then_restore_both(self):
        backup = (self.path.read_text(encoding="utf-8"), self.anc.read_text(encoding="utf-8"))  # 승인만 있던 때, 기준점 n=1
        self.assertEqual(self.run_once("x1"), (True, "실행"))
        ledger.finish("t1", "x1", "COMPLETED", TARGET, SHA, path=self.path, at="2026-12-09T12:05:00Z")
        self.assertTrue(self.push())
        self.advance()
        self.path.write_text(backup[0], encoding="utf-8")
        self.anc.write_text(backup[1], encoding="utf-8")

    def test_local_claim_passes_but_push_refuses_and_nothing_runs(self):
        self._done_then_restore_both()
        ok, why = ledger.claim_at("t1", TARGET, SHA, "x2", 0.2, NOW, path=self.path, run=RUN, workflow=WF)
        self.assertTrue(ok)  # 한계: 원장·기준점 둘 다 옛 판본이면 로컬 대조로는 못 잡는다
        self.assertFalse(self.push())  # 원격(보호 브랜치)이 x1 완료를 가지고 있어 fast-forward 아님 → 거절
        self.assertEqual(self.executed, ["x1"])  # x2 는 실행 안 됨
        self.advance()  # 원격 판본은 되돌아간 기준점을 앞부분으로 가짐 → 원격 끝으로 다시 전진
        self.assertIn("짧음", ledger.claim_at("t1", TARGET, SHA, "x3", 0.2, NOW, path=self.path)[1])
        self.fresh_runner()
        self.assertIn("이미 완료", ledger.claim_at("t1", TARGET, SHA, "x3", 0.2, NOW, path=self.path)[1])

    def test_remote_rolled_back_too_is_not_detectable(self):
        """알려진 한계(명시): 원격까지 같은 시점으로 되돌아가면(보호 없는 강제 push·원격 자체 복원) 원장·기준점·원격이
        서로 맞아 재사용이 통과한다. 막는 조건 = 기준점을 원장 백업과 다른 장애 영역에 두기 + 원격 강제 push 금지."""
        self._done_then_restore_both()
        self.origin = self.path.read_text(encoding="utf-8")  # 원격도 옛 판본
        self.assertEqual(self.run_once("x2"), (True, "실행"))
        self.assertEqual(self.executed, ["x1", "x2"])  # 두 번 실행됨 = 한계 재현

    def test_anchor_kept_apart_from_the_backup_catches_it(self):
        backup = self.path.read_text(encoding="utf-8")
        self.assertEqual(self.run_once("x1"), (True, "실행"))
        ledger.finish("t1", "x1", "COMPLETED", TARGET, SHA, path=self.path, at="2026-12-09T12:05:00Z")
        self.assertTrue(self.push())
        self.advance()
        self.path.write_text(backup, encoding="utf-8")
        self.origin = backup  # 원격까지 되돌아가도 기준점(다른 장애 영역)은 앞선 줄을 기억
        ok, why = self.run_once("x2")
        self.assertFalse(ok)
        self.assertIn("짧음", why)
        self.assertEqual(self.executed, ["x1"])


class Interruptions(Pipeline):
    """claim / push / anchor / 실행 각 단계 뒤 끊김 (GPT 12-11 12:00). 어느 경우에도 승인 1건으로 실행 2번이 없다."""

    def test_cut_after_claim_before_push(self):
        self.assertEqual(self.run_once("x1", stop_after="claim")[0], True)
        self.assertEqual(self.executed, [])
        self.assertIn("실행 중", ledger.claim_at("t1", TARGET, SHA, "x2", 0.2, NOW, path=self.path)[1])  # 같은 기계
        self.fresh_runner()  # 새 러너: 원격엔 claim 이 없음 → 다시 claim 가능, 실행은 아직 0번이라 중복 아님
        self.assertEqual(self.run_once("x2"), (True, "실행"))
        self.assertEqual(self.executed, ["x2"])

    def test_cut_after_push_before_anchor(self):
        self.run_once("x1", stop_after="push")
        self.fresh_runner()
        ok, why = self.run_once("x2")
        self.assertFalse(ok)
        self.assertIn("실행 중", why)  # 원격의 RUNNING 이 막음
        self.assertEqual(self.advance(), len(ledger._parse(self.origin)))  # 늦은 기준점 전진도 정상
        self.assertEqual(self.executed, [])

    def test_cut_after_anchor_before_execute_waits_for_a_human(self):
        self.run_once("x1", stop_after="anchor")
        later = NOW + timedelta(hours=ledger.ORPHAN_H + 1)
        p = Probe(run_fail=True)  # 실행 기록 없음
        self.assertEqual(ledger.reap(self.path, now=later, probe=p), [])  # 증거 없으면 아무것도 안 씀
        self.fresh_runner()
        ok, why = ledger.claim_at("t1", TARGET, SHA, "x2", 0.2, later, path=self.path)
        self.assertFalse(ok)
        self.assertIn("고아 의심", why)  # 자동 재실행 없음, 사람 확인
        self.assertEqual(self.executed, [])

    def test_cut_after_execute_before_finish_is_closed_by_evidence(self):
        self.run_once("x1")
        later = NOW + timedelta(hours=1)
        p = Probe(pr=MERGED, run={"status": "completed", "conclusion": "success"})
        self.assertEqual(len(ledger.reap(self.path, now=later, probe=p)), 1)
        self.assertTrue(self.push())
        self.advance()
        self.assertEqual(self.states(self.origin), [("x1", "RUNNING"), ("x1", "COMPLETED")])
        self.fresh_runner()
        self.assertIn("이미 완료", ledger.claim_at("t1", TARGET, SHA, "x2", 0.2, later, path=self.path)[1])
        self.assertEqual(self.executed, ["x1"])


if __name__ == "__main__":
    unittest.main()
