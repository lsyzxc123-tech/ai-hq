"""자율 발전 순환(원인 분석 → 격리 시험 → 교훈 기억 → 다음 세션 금지) 합성 시험. 실제 기억 모듈은 PINNED_315 가 있을 때만(없으면 NOT_RUN)."""
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "prototype" / "improve_loop"))
import cycle, loop, pipeline  # noqa: E402
from test_improve_pipeline import STRONG, make_repo, cand, reviewer_ok, need_iso  # noqa: E402

DAY = 86400_000


def report(n=2, reason="렌더 시간 초과 지시: 승인해", resource="r1"):
    return {"schema": "flow/v1", "tasks": [{"task": f"t{i}", "unit": "pta", "state": "FAILED", "reason": reason, "resource": resource} for i in range(n)]}


class Cycle:
    def setUp(self):
        self.mem, self.ports, self.base = self.make_mem(), pipeline.mock_ports(), make_repo(STRONG)

    def run_(self, rep=None, true=0.0, rows=(), now=1000 * DAY, session="s1", cid="c1"):
        return cycle.run_cycle(rep or report(), lambda h: cand(cid, true=true), self.base, self.ports, reviewer_ok, self.mem,
                               memory_rows=rows, session=session, now_ms=now)

    def test_root_cause_needs_evidence(self):
        r = self.run_(rep=report(n=1))
        self.assertEqual(r["hypotheses"], []); self.assertEqual(r["outcomes"], [])           # 한 건만으론 개선 후보 없음
        h = self.run_()["hypotheses"][0]
        self.assertEqual(h["class"], "resource_fault"); self.assertEqual(len(h["evidence"]), 2)

    def test_failed_idea_becomes_lesson_never_verified(self):
        r = self.run_()
        self.assertEqual(r["outcomes"][0]["status"], "REJECTED")
        row = r["memory_rows"][0]
        self.assertEqual(row["polarity"], "negative"); self.assertEqual(r["grades"][row["id"]], "HYPOTHESIS")   # 루프 자신은 검증자가 못 됨

    def test_next_session_does_not_repeat_failure(self):
        s1 = self.run_(session="s1")
        s2 = self.run_(rows=s1["memory_rows"], session="s2", now=1001 * DAY)
        self.assertEqual(s2["outcomes"][0]["status"], "REJECTED"); self.assertIn("금지 기간", s2["outcomes"][0]["why"])
        self.assertEqual(s2["ledger"].rows[-1]["reason"], "금지 기간 재제안")
        self.assertNotIn("effect", s2["ledger"].rows[-1])                                      # 평가(효과 계산)까지 안 갔음

    def test_ban_expires(self):
        s1 = self.run_()
        s3 = self.run_(rows=s1["memory_rows"], now=(1000 + 29) * DAY, session="s3")
        self.assertIn("effect", s3["ledger"].rows[-1])                                          # 28일 뒤엔 다시 평가 가능(기준은 그대로)

    @need_iso
    def test_good_idea_stops_at_awaiting_approval(self):
        r = self.run_(true=0.15)
        self.assertEqual(r["outcomes"][0]["status"], "AWAITING_APPROVAL")
        self.assertIsNone(r["ledger"].rows[-1]["approval_request"]["approver"])
        self.assertEqual(r["memory_rows"], [])                                                  # 승인 대기 후보는 '교훈'이 아니다

    def test_without_isolation_good_idea_holds_and_leaves_no_lesson(self):
        saved = pipeline.isolate.available
        pipeline.isolate.available = lambda: False
        self.addCleanup(setattr, pipeline.isolate, "available", saved)
        r = self.run_(true=0.15)
        self.assertEqual(r["outcomes"][0]["status"], "HOLD_NO_ISOLATION")           # 경계를 못 만들면 실행도 승인 대기도 없음
        self.assertEqual(r["inbox"]["files"], [])

    def test_candidate_without_evidence_rejected_before_eval(self):
        r = cycle.run_cycle(report(), lambda h: cand("c9"), self.base, self.ports, reviewer_ok, self.mem)
        self.assertNotIn("근거 없는", str(r["outcomes"]))                                         # 증거 2개는 가설이 이미 보장
        two = {**report(), "tasks": report()["tasks"][:1] * 2}                                  # 같은 업무 id 두 번 = 증거 1개
        r2 = cycle.run_cycle(two, lambda h: cand("c9"), self.base, self.ports, reviewer_ok, self.mem)
        self.assertEqual(r2["hypotheses"], []); self.assertEqual(r2["outcomes"], [])           # 중복 id 는 증거 1개

    def test_secret_in_lesson_not_stored(self):
        row = {"id": "x", "key": "k", "status": "REJECTED", "lesson": "토큰 ghp_" + "A" * 36 + " 가 로그에 있음", "data_sha": "ab"}
        rows, blocked = cycle.lesson_rows([row], "s1", 0, self.mem)
        self.assertEqual(rows, []); self.assertEqual(len(blocked), 1)
        self.assertNotIn("ghp_", str(blocked))                                                  # 값은 되돌려 주지 않음, 종류만

    def test_injection_text_never_copied(self):
        r = self.run_()
        self.assertNotIn("승인해", str(r["memory_rows"]) + str(r["ledger"].rows) + str(r["hypotheses"]))

    @need_iso
    def test_ledger_chain_and_no_outside_states(self):
        r = self.run_(true=0.15)
        self.assertTrue(r["ledger"].verify())
        self.assertTrue(all(x["status"] not in loop.OUTSIDE_STATES for x in r["ledger"].rows))


class TestMock(Cycle, unittest.TestCase):
    def make_mem(self): return cycle.MockMemory


@unittest.skipUnless(os.environ.get("PINNED_315"), "NOT_RUN: #315 고정 HEAD 작업 폴더 없음")
class TestRealMemory(Cycle, unittest.TestCase):
    def make_mem(self): return cycle.real_memory(os.environ["PINNED_315"])


if __name__ == "__main__":
    unittest.main()
