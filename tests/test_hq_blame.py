"""G-P5-BLAME: 장애 귀책 분류 (사용자 Phase 5 검토, 12-07). 실행 기록으로만 판단하고 실패 글은 보지 않는다."""
import unittest

from hq_core.connect import FAULT_LIMIT
from hq_core.router import COOLDOWN_MS

from test_hq_connect import HubBase, MEDIA
from test_hq_router import AI


class Blame(HubBase):
    def run_job(self, unit, key, who, action, result=None):
        job, _ = self.req_unit(unit, key, who)
        c = self.q.claim(self.w)
        self.assertIsNotNone(c, key)
        if action == "complete":
            self.q.act(c, "complete", 1, cost=0, calls=2)
        else:
            self.q.act(c, action, result, cost=0)
        return job

    def blame(self, job):
        row = self.q.db.execute("SELECT blame FROM unit_outcomes WHERE job=? ORDER BY id DESC", (job,)).fetchone()
        return row[0] if row else None

    def strikes(self, res="sub"):
        row = self.q.db.execute("SELECT failures,open_until FROM resource_health WHERE resource=?", (res,)).fetchone()
        return tuple(row) if row else (0, 0)

    def faults(self, unit):
        row = self.q.db.execute("SELECT consecutive FROM unit_faults WHERE unit=?", (unit,)).fetchone()
        return row[0] if row else 0

    def test_unknown_is_held_not_blamed_on_unit(self):
        j = self.run_job("media", "u1", MEDIA, "fail")
        self.assertEqual(self.blame(j), "UNKNOWN")
        self.assertEqual(self.faults("media"), 0)          # 부서 귀책 아님
        self.assertEqual(self.strikes()[0], 1)            # 공용 자원 쪽 안전 보류(회로 차단 횟수)

    def test_unit_fault_needs_evidence_and_skips_circuit(self):
        self.prove_healthy()
        j = self.run_job("media", "u1", MEDIA, "fail", result="the shared model is down")  # 실패 글은 안 봄
        self.assertEqual(self.blame(j), "UNIT")
        self.assertEqual(self.faults("media"), 1)
        self.assertEqual(self.strikes()[0], 0)            # 부서 귀책은 자원 회로 차단에 안 넣음

    def test_retry_is_task_not_unit(self):
        self.prove_healthy()
        j = self.run_job("media", "t1", MEDIA, "retry")
        self.assertEqual(self.blame(j), "TASK")
        self.assertEqual((self.faults("media"), self.strikes()[0]), (0, 0))

    def test_shared_resource_failure_quarantines_nobody(self):
        """옛 F6: 공용 자원 고장이 모든 부서를 격리하던 문제 — 이제 정상 회귀 시험."""
        for i in range(FAULT_LIMIT):
            self.run_job("media", f"m{i}", MEDIA, "fail")
        self.assertGreater(self.strikes()[1], 0)          # 회로 열림
        self.wait(COOLDOWN_MS + 1_000)
        j = self.run_job("securities", "s0", AI, "fail")  # HALF-OPEN 시험 1건 실패 → 다시 열림
        self.assertEqual(self.blame(j), "UNKNOWN")        # 증거 없음 → 보류(자원 쪽), 부서 귀책 아님
        self.assertGreater(self.strikes()[1], self.c.wall)
        self.assertEqual(self.state("media"), "connected")
        self.assertEqual(self.state("securities"), "connected")
        self.assertEqual((self.faults("media"), self.faults("securities")), (0, 0))
        self.assertTrue(self.q.verify_audit())

    def test_one_other_unit_cannot_vouch_resource_failure(self):
        self.prove_healthy()
        self.run_job("media", "m0", MEDIA, "fail")        # 바로 앞 성공이 있어 부서 귀책 1
        j1 = self.run_job("securities", "s1", AI, "fail")  # 다른 부서 성공 증거 없음 → 보류
        self.assertEqual(self.blame(j1), "UNKNOWN")
        j2 = self.run_job("media", "m1", MEDIA, "fail")   # 증명 안 된 다른 부서 실패 1개로는 RESOURCE 아님
        self.assertEqual(self.blame(j2), "UNKNOWN")
        self.assertEqual(self.faults("media"), 1)
        self.assertEqual(self.q.db.execute("SELECT count(*) FROM unit_outcomes WHERE blame='RESOURCE'").fetchone()[0], 0)

    def test_half_open_runs_one_probe_and_success_closes(self):
        for i in range(FAULT_LIMIT):
            self.run_job("media", f"m{i}", MEDIA, "fail")
        self.wait(COOLDOWN_MS + 1_000)
        self.req_unit("securities", "p1", AI)
        self.req_unit("securities", "p2", AI)
        probe = self.q.claim(self.w)
        self.assertIsNotNone(probe)
        self.assertIsNone(self.q.claim(self.w))           # 시험 1건만
        self.q.act(probe, "complete", 1, cost=0, calls=2)
        self.assertEqual(self.strikes(), (0, 0))          # 닫힘
        self.wait(6_000)
        self.assertIsNotNone(self.q.claim(self.w))

    def test_hung_job_with_live_worker_is_not_executor(self):
        self.prove_healthy()
        j, _ = self.req_unit("media", "h1", MEDIA)
        self.assertIsNotNone(self.q.claim(self.w))
        self.wait(31_000)                                 # 실행기는 살아 있음(생존 신호), 작업만 멈춤
        self.q.recover()
        self.assertEqual(self.blame(j), "UNIT")

    def test_lease_loss_is_executor(self):
        self.prove_healthy()
        j, _ = self.req_unit("media", "e1", MEDIA)
        self.assertIsNotNone(self.q.claim(self.w))
        self.c.tick(31_000)
        self.q.heartbeat(self.w)
        self.q.recover()
        self.assertEqual(self.blame(j), "EXECUTOR")
        self.assertEqual((self.faults("media"), self.strikes()[0]), (0, 0))

    def test_full_window_is_not_an_excuse(self):
        self.prove_healthy()
        j, _ = self.req_unit("media", "q1", MEDIA)
        c = self.q.claim(self.w)
        res = self.q.db.execute("SELECT * FROM resources WHERE id='sub'").fetchone()
        now = self.c.wall
        start = now - now % res["window_ms"]
        self.q.db.execute("UPDATE resource_usage SET calls=? WHERE resource='sub' AND window_start=?",
                          (res["calls_per_window"], start))
        self.q.act(c, "fail", cost=0)
        # 사용량은 claim 전에 예약·확인되므로 실행 중 실패를 창이 찼다는 이유로 QUOTA 로 보지 않는다
        self.assertEqual(self.blame(j), "UNIT")
        self.assertEqual((self.faults("media"), self.strikes()[0]), (1, 0))

    def test_control_integrity_breach_stops_everything(self):
        j, _ = self.req_unit("media", "c1", MEDIA)
        c = self.q.claim(self.w)
        self.q.db.execute("DELETE FROM routes WHERE job=?", (j,))  # 공통 통제 기록이 사라짐
        self.q.act(c, "fail", cost=0)
        self.assertEqual(self.blame(j), "CONTROL")
        self.assertRaisesRegex(PermissionError, "emergency stop", self.req_unit, "securities", "x", AI)

    def test_blame_summary_and_cost_untouched(self):
        self.prove_healthy()
        before = self.q.db.execute("SELECT count(*) FROM reservations").fetchone()[0]
        self.run_job("media", "b1", MEDIA, "fail")
        self.assertEqual(self.q.blame_summary("media"), [{"unit": "media", "blame": "UNIT", "n": 1}])
        after = self.q.db.execute("SELECT count(*) FROM reservations").fetchone()[0]
        self.assertGreaterEqual(after, before)            # 귀책은 정산 기록을 지우거나 바꾸지 않음
        self.assertTrue(self.q.verify_audit())


if __name__ == "__main__":
    unittest.main()
