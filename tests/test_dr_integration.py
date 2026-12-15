"""재난 복구 × 중앙 실행 엔진(Hub·Router·큐) 통합 격리 시험 (합성만, 12-15 야간 통합 지시 9번).

docs/DR_RUNBOOK.md 의 복구 절차가 엔진과 맞물려 돌아가는지 본다: 서버 중단·사용량 소진·자원 장애·데이터 손상·복원 뒤 정합성.
엔진 코어(hq_core)는 고치지 않는다. 지금 동작이 잘못으로 확인된 1건은 expectedFailure(원하는 동작)로 두고,
고치는 안은 docs/proposals/hub_resource_outage.patch 에 있다 (S등급 — GPT 독립 검토·사용자 승인 대상, 적용 안 함).
"""
import glob
import shutil
import unittest

from test_hq_connect import HubBase, MEDIA
from test_hq_router import AI, OWNER

from hq_core.connect import Hub


class DrEngine(HubBase):
    def q_all(self, sql, *args):
        return self.q.db.execute(sql, args).fetchall()

    def run_ok(self, unit, key, who):
        job, _ = self.req_unit(unit, key, who)
        c = self.q.claim(self.w)
        self.assertIsNotNone(c, key)
        self.q.act(c, "complete", 1, cost=0, calls=2)
        return job

    def run_fail(self, unit, key, who):
        job, _ = self.req_unit(unit, key, who)
        c = self.q.claim(self.w)
        if c is None:
            return job, False
        self.q.act(c, "fail", None, cost=0)
        return job, True

    # ── 서버 중단 ────────────────────────────────────────────
    def test_server_stop_mid_job_is_not_rerun_and_unit_frozen_until_signed_reconcile(self):
        """실행 중 서버가 멈췄다 켜지면: 그 작업은 다시 돌지 않고(blocked), 부서는 '비용 미확정'으로 동결, 서명된 정산 뒤 재개."""
        self.prove_healthy()
        job, _ = self.req_unit("media", "stop1", MEDIA)
        self.assertIsNotNone(self.q.claim(self.w))
        self.q.close()
        self.c.tick(120_000)                      # 서버가 2분 꺼져 있었음
        self.q = self.open()
        self.q.recover()
        self.assertEqual(self.job_state(job), "blocked")                    # 외부 효과를 모르는 작업은 자동 재시도 안 함
        frozen = self.q_all("SELECT frozen FROM unit_budgets WHERE unit='media'")[0][0]
        self.assertEqual(frozen, "unknown cost")
        again, _ = self.req_unit("media", "stop2", MEDIA)                   # 새 요청은 받지만
        self.w = self.worker(label="w2")
        self.assertIsNone(self.q.claim(self.w), "동결된 부서의 작업은 실행되지 않음")
        gen = self.q_all("SELECT generation FROM reservations WHERE job=? AND state='unknown'", job)[0][0]
        self.admin("reconcile", job=job, generation=gen, actual=0)          # 사람(OWNER)이 서명해 정산
        self.assertIsNone(self.q_all("SELECT frozen FROM unit_budgets WHERE unit='media'")[0][0])
        self.assertEqual(self.job_state(job), "blocked", "정산이 막힌 옛 작업을 되살리지는 않음")
        self.assertIsNotNone(self.q.claim(self.w), "정산 뒤 다른 작업은 다시 돈다")
        self.assertTrue(self.q.verify_audit())
        del again

    # ── 사용량 소진 ──────────────────────────────────────────
    def test_usage_exhaustion_defers_job_without_losing_it_or_burning_an_attempt(self):
        self.prove_healthy()
        job, _ = self.req_unit("media", "q1", MEDIA)
        res = self.q.db.execute("SELECT * FROM resources WHERE id='sub'").fetchone()
        start = self.c.wall - self.c.wall % res["window_ms"]
        self.q.db.execute("INSERT OR REPLACE INTO resource_usage VALUES('sub',?,?)", (start, res["calls_per_window"]))
        self.assertIsNone(self.q.claim(self.w), "사용량 창이 찼으면 claim 안 됨")
        self.assertEqual(self.job_state(job), "queued")
        attempts = self.q_all("SELECT attempt FROM jobs WHERE id=?", job)[0][0]
        self.assertEqual(attempts, 0, "사용량 때문에 미룬 것은 시도 횟수를 쓰지 않음")
        self.wait(res["window_ms"] + 1_000)                                 # 창이 지나가면
        c = self.q.claim(self.w)
        self.assertIsNotNone(c)                                              # 같은 작업이 그대로 돈다
        self.q.act(c, "complete", 1, cost=0, calls=2)
        self.assertEqual(self.job_state(job), "succeeded")

    # ── 자원 장애 ────────────────────────────────────────────
    @unittest.expectedFailure
    def test_shared_resource_outage_after_healthy_period_opens_circuit_and_quarantines_nobody(self):
        """[알려진 결함 후보 D-1] 건강했던 공용 자원이 죽으면 앞선 실패가 부서 탓으로 적혀 뒤따른 실패도 계속 부서 탓이 되고,
        회로는 안 열리며 두 부서가 격리된다. 원하는 동작: 회로가 열리고(=작업 보류) 아무 부서도 격리되지 않음.
        패치(S등급, 미적용): docs/proposals/hub_resource_outage.patch — 적용하면 이 시험이 통과한다."""
        self.prove_healthy()
        self.run_ok("media", "ok1", MEDIA)
        for i in range(8):
            unit, who = ("media", MEDIA) if i % 2 == 0 else ("securities", AI)
            try:
                self.run_fail(unit, f"f{i}", who)
            except PermissionError:
                pass                                                           # 격리 뒤 요청 거절
        health = self.q_all("SELECT open_until FROM resource_health WHERE resource='sub'")
        self.assertTrue(health and health[0][0] > self.c.wall, "자원 회로가 열려야 함")
        self.assertEqual((self.state("media"), self.state("securities")), ("connected", "connected"))

    # ── 데이터 손상·복원 ─────────────────────────────────────
    def test_corrupted_queue_file_fails_closed(self):
        self.q.close()
        for f in glob.glob(self.dir + "/*.sqlite3"):
            with open(f, "r+b") as fh:
                fh.write(b"\0" * 64)
        with self.assertRaises(Exception):                                     # 조용히 빈 큐로 열리지 않음
            self.open()

    def test_old_queue_snapshot_restored_on_new_host_halts_instead_of_rerunning_done_work(self):
        self.prove_healthy()
        self.q.close()
        snap = self.dir + "_snap"
        shutil.copytree(self.dir, snap)
        self.addCleanup(shutil.rmtree, snap, True)
        self.q = self.open()
        job = self.run_ok("media", "done1", MEDIA)                             # 백업 뒤에 끝난 작업
        self.assertEqual(self.job_state(job), "succeeded")
        self.q.close()
        shutil.rmtree(self.dir)
        shutil.copytree(snap, self.dir)                                        # 옛 사본으로 되돌림 = 이 작업이 사라지고 큐에 다시 없음
        new = Hub(self.dir, keys=self.keys, owner=OWNER, clock=lambda: self.c.wall + 60_000, monotonic=lambda: 5,
                  boot=lambda: "other-host")
        self.addCleanup(new.close)
        self.q = new
        self.assertEqual(new.clock_status()["halted"], "restart")              # 새 호스트(부팅 식별자 다름) → 정지
        self.assertIsNone(new.claim(self.w), "복원 직후에는 사람이 재개하기 전까지 아무 작업도 안 돈다")


if __name__ == "__main__":
    unittest.main()
