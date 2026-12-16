"""운영 접착 함수 hq_core/glue.py 합성 시험 (G1~G8). tests/test_hq_glue.py 가 '시험 안 코드'로 고정한 기대를
운영 모듈에 옮겨 같은 기대를 확인하고, 그 시험이 '알려진 갭'으로 남긴 것(접착 함수를 안 거친 직접 claim)이
이제 실행 경계에서 막히는지 본다. 전부 합성: 실제 모델·서버·운영 기록판 없음."""
import sys
import unittest
from unittest import mock

import test_hq_e2e as e2e
from test_hq_e2e import MSG_A, MSG_B, MSG_C, PERIOD, AI, OWNER, ledger, CENT

from hq_core.glue import Glue, NotExecuted, Run, RunnerTable


class Ops(e2e.E2E):
    def setUp(self):
        super().setUp()
        self.runners = RunnerTable()
        self.runners.register("publish", "runner-a")
        self.glue = Glue(self.q, ledger, self.path, self.runners, now=self.flow.now)

    def approved(self, msg=MSG_A):
        r = self.approved_run(msg)
        return Run(r.task, r.job, r.target, r.sha, self.glue.full_digest(r.job), self.flow.estimate(r) / CENT), r

    def ok_work(self, c):
        return 2, 40, 2

    def go(self, run, **kw):
        return self.glue.execute(run, "runner-a", self.w, kw.pop("work", self.ok_work), **kw)

    def attempts(self, run):
        return [r["state"] for r in self.rows("실행") if r["task"] == run.task]

    def test_normal_run_is_verified_before_success_is_written(self):
        run, _ = self.approved()
        self.go(run)
        self.assertEqual(run.status, "EXECUTED")
        self.assertEqual(self.attempts(run), ["RUNNING"])
        reported = []
        self.fin_book(run)
        self.glue.finish(run, 2, reported.append)
        self.assertEqual((run.status, len(reported)), ("REPORTED", 1))
        self.assertEqual(self.attempts(run), ["RUNNING", "COMPLETED"])

    def fin_book(self, run):
        pass

    def test_g5_failed_check_leaves_attempt_open_and_reports_nothing(self):
        run, _ = self.approved()
        self.go(run)
        reported = []
        self.glue.finish(run, 999, reported.append)                       # 결과값이 기대와 다름
        self.assertEqual((run.status, reported), ("UNVERIFIED", []))
        self.assertIn("result", run.why)
        self.assertEqual(self.attempts(run), ["RUNNING"])
        with mock.patch.object(ledger.os, "replace", side_effect=OSError("disk full")):
            self.glue.finish(run, 2, reported.append)                     # 완료 기록 실패
        self.assertEqual((run.status, reported), ("UNVERIFIED", []))

    def test_g6_conditions_changed_after_ledger_claim_run_zero_and_close_not_started(self):
        for i, (name, change) in enumerate([
                ("kill", lambda: self.q.kill(AI, "g6")),
                ("freeze", lambda: self.q.db.execute("UPDATE unit_budgets SET frozen='g6' WHERE unit='securities'"))]):
            with self.subTest(name):
                run, _ = self.approved("cmsg_OPSG6TEST%019d" % i)
                self.go(run, between=change)
                self.assertEqual(run.status, "NOT_STARTED", run.why)
                self.assertEqual(self.attempts(run), ["RUNNING", "FAILED"])
                self.assertEqual(self.q.db.execute("SELECT count(*) FROM results WHERE job=?", (run.job,)).fetchone()[0], 0)
                self.q.db.execute("UPDATE unit_budgets SET frozen=NULL WHERE unit='securities'")
                if name == "kill":
                    self.admin("release_kill", signer=OWNER)

    def test_g7_unknown_outcome_is_never_rerun_or_closed(self):
        run, _ = self.approved()
        with mock.patch.object(self.q, "claim", side_effect=TimeoutError("no answer")):
            self.go(run)
        self.assertEqual((run.status, self.attempts(run)), ("UNKNOWN_OUTCOME", ["RUNNING"]))
        again = self.go(run)
        self.assertEqual(again.status, "REFUSED")                          # 원장이 열린 시도를 보고 막음
        self.assertEqual(self.q.db.execute("SELECT count(*) FROM results WHERE job=?", (run.job,)).fetchone()[0], 0)

    def test_g7_a_runner_that_crashes_mid_run_is_unknown_and_blocked_not_retried(self):
        run, _ = self.approved()
        def crash(c):
            raise RuntimeError("connection reset after sending")
        self.go(run, work=crash)
        self.assertEqual((run.status, self.attempts(run), self.hub_state(run)), ("UNKNOWN_OUTCOME", ["RUNNING"], "blocked"))

    def test_finish_runs_once_and_only_for_an_executed_run(self):
        run, _ = self.approved()
        self.go(run)
        reported = []
        self.glue.finish(run, 2, reported.append)
        self.glue.finish(run, 2, reported.append)                         # 두 번째 호출: 보고도 상태 덮어쓰기도 없음
        self.assertEqual((run.status, len(reported)), ("REPORTED", 1))
        other, _ = self.approved(MSG_B)
        self.assertEqual(other.status, "APPROVED")
        self.glue.finish(other, 2, reported.append)                       # 실행 안 된 run
        self.assertEqual((other.status, len(reported)), ("APPROVED", 1))

    def test_interrupt_is_recorded_unknown_then_propagates(self):
        run, _ = self.approved()
        def stop(c):
            raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.go(run, work=stop)
        self.assertEqual((run.status, self.attempts(run), self.hub_state(run)), ("UNKNOWN_OUTCOME", ["RUNNING"], "blocked"))

    def test_plain_queue_on_the_same_db_cannot_claim_once_policy_is_enforced(self):
        """부모 Queue 로 같은 DB 를 열어도(정책 강제 뒤) 집을 수 없다 — 주인 표를 안 거치는 길 하나는 이미 닫혀 있음."""
        from hq_core.queue import Queue
        run, _ = self.approved()
        plain = Queue(self.dir, clock=lambda: self.c.wall, monotonic=lambda: self.c.mono, boot=lambda: "b")
        self.addCleanup(plain.close)
        self.assertIsNone(plain.claim("w"))

    @unittest.expectedFailure
    def test_known_gap_a_second_hub_process_is_not_bounded_by_the_glue(self):
        """알려진 갭(C4 설계 결정): 경계 훅(Hub.boundary)은 프로세스 메모리라, 같은 DB 를 연 다른 Hub 객체(다른 프로세스)는
        접착 함수를 안 거치고 claim 할 수 있다. DB 안 허가 표(스키마 변경)나 호스트 권한 분리로만 닫힌다. 닫히면 이 시험이
        '예상 밖 성공'으로 바뀌어 알려준다."""
        run, _ = self.approved()
        other = self.open()
        self.assertIsNone(other.claim(self.w))

    def test_certain_non_execution_closes_the_attempt(self):
        run, _ = self.approved()
        def never(c):
            raise NotExecuted("input rejected before sending")
        self.go(run, work=never)
        self.assertEqual((run.status, self.attempts(run)), ("NOT_STARTED", ["RUNNING", "FAILED"]))

    def test_g8_one_runner_per_kind_and_move_order(self):
        with self.assertRaises(PermissionError):
            self.runners.register("publish", "runner-old")
        self.runners.retire("publish", "runner-a")
        self.runners.register("publish", "runner-old")
        run, _ = self.approved()
        self.go(run)                                                       # runner-a 는 이제 경계에서 거부
        self.assertEqual((run.status, self.attempts(run), self.hub_state(run)), ("BOUNDARY_REFUSED", ["RUNNING", "FAILED"], "queued"))

    def test_g8_a_runner_that_skips_the_glue_cannot_take_work_at_the_boundary(self):
        run, _ = self.approved()
        self.assertIsNone(self.q.claim(self.w))                            # 예전엔 집혔음(test_hq_glue 의 알려진 갭) → 이제 막힘
        self.assertEqual((self.hub_state(run), self.rows("실행")), ("queued", []))
        self.go(run)                                                       # 접착 함수를 거치면 집힘
        self.assertEqual(run.status, "EXECUTED")

    def test_g3_full_fingerprint_not_prefix(self):
        run, r = self.approved()
        full = run.fingerprint
        self.q.db.execute("UPDATE authorizations SET digest=? WHERE job=?", (full[:40] + ("0" if full[-1] != "0" else "1") * (len(full) - 40), run.job))
        self.go(run)
        self.assertEqual(run.status, "REFUSED")
        self.assertIn("fingerprint", run.why)
        self.assertEqual(self.rows("실행"), [])


for _name in [n for n in dir(e2e.E2E) if n.startswith("test_")]:
    setattr(Ops, _name, None)       # 이어받은 e2e 시험은 여기서 다시 돌지 않는다
Ops.test_normal_run_is_verified_before_success_is_written = Ops.__dict__["test_normal_run_is_verified_before_success_is_written"]


class DefectInjection(unittest.TestCase):
    """접착 규칙 한 곳을 끈 상태에서 해당 시험이 실패해야 한다."""

    def run_case(self, name):
        suite = unittest.TestLoader().loadTestsFromName("Ops." + name, sys.modules[__name__])
        result = unittest.TestResult()
        suite.run(result)
        return result

    def assertCaught(self, name, patcher):
        self.assertTrue(self.run_case(name).wasSuccessful(), name)
        with patcher:
            self.assertFalse(self.run_case(name).wasSuccessful(), "고장을 못 잡음: " + name)

    def test_boundary_hook_off_is_caught(self):
        self.assertCaught("test_g8_a_runner_that_skips_the_glue_cannot_take_work_at_the_boundary",
                          mock.patch.object(Glue, "_boundary", lambda *a: None))

    def test_unknown_closed_as_failed_is_caught(self):
        real = Glue.execute

        def closes(self, run, *a, **k):
            out = real(self, run, *a, **k)
            if out.status == "UNKNOWN_OUTCOME":
                self._close(out, "FAILED", "unknown closed")
            return out
        self.assertCaught("test_g7_unknown_outcome_is_never_rerun_or_closed", mock.patch.object(Glue, "execute", closes))

    def test_success_without_checks_is_caught(self):
        self.assertCaught("test_g5_failed_check_leaves_attempt_open_and_reports_nothing",
                          mock.patch.object(Glue, "checks", lambda self, run, expect: {"all": True}))


if __name__ == "__main__":
    unittest.main()
