"""재난 복구 × 중앙 실행 엔진(Hub·Router·큐) 통합 격리 시험 (합성만, 12-15 야간 통합 지시 9번).

docs/DR_RUNBOOK.md 의 복구 절차가 엔진과 맞물려 돌아가는지 본다: 서버 중단·사용량 소진·자원 장애·데이터 손상·복원 뒤 정합성.
엔진 코어(hq_core)는 고치지 않는다. 지금 동작이 잘못으로 확인된 1건은 expectedFailure(원하는 동작)로 두고,
고치는 안은 docs/proposals/hub_resource_outage.patch 에 있다 (S등급 — GPT 독립 검토·사용자 승인 대상, 적용 안 함).
"""
import glob
import os
import shutil
import subprocess
import tempfile
import unittest

from test_hq_connect import HubBase, MEDIA
from test_hq_router import AI, OWNER, task

from hq_core.connect import FAULT_LIMIT, Hub
from hq_core.policy import sign
from hq_core.router import Router


def _loop_ext4(case):
    """작은 ext4 이미지를 루프 마운트해 경로를 돌려준다. 못 하면 None. 끝나면 마운트 해제."""
    if not hasattr(os, "geteuid") or os.geteuid() != 0 or not shutil.which("mkfs.ext4") or not shutil.which("mount"):
        return None
    base = tempfile.mkdtemp()
    img, mnt = os.path.join(base, "d.img"), os.path.join(base, "m")
    os.mkdir(mnt)
    try:
        with open(img, "wb") as f:
            f.truncate(6 * 1024 * 1024)
        if subprocess.run(["mkfs.ext4", "-q", "-F", img], capture_output=True).returncode:
            return None
        if subprocess.run(["mount", "-o", "loop", img, mnt], capture_output=True).returncode:
            shutil.rmtree(base, ignore_errors=True)
            return None
    except OSError:
        return None

    def cleanup():
        subprocess.run(["umount", mnt], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)
    case.addCleanup(cleanup)
    return mnt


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

    # ── 귀책 패치(S등급, 미적용) 조건 시험 4종 — GPT 02:00 조건. 패치 없이도 지켜져야 하는 것은 일반 시험,
    #    패치가 있어야 통과하는 것은 expectedFailure. 패치는 docs/proposals/hub_resource_outage.patch ──
    def blames(self):
        return [r[0] for r in self.q_all("SELECT blame FROM unit_outcomes WHERE ok=0 ORDER BY id")]

    def streak(self, unit):
        r = self.q_all("SELECT consecutive FROM unit_faults WHERE unit=?", unit)
        return r[0][0] if r else 0

    @unittest.expectedFailure
    def test_p1_no_success_after_another_units_failure_is_not_proof_of_healthy_resource(self):
        """다른 부서가 이 자원에서 실패한 뒤 성공이 없으면, 이어지는 실패를 부서 탓(UNIT)으로 적지 않는다(UNKNOWN 유지)."""
        self.prove_healthy()
        self.run_ok("media", "p1ok", MEDIA)
        self.run_fail("securities", "p1a", AI)      # 건강했던 직후 첫 실패 = 부서 탓으로 볼 수 있음
        self.run_fail("media", "p1b", MEDIA)        # 다른 부서가 실패한 뒤 성공 없음 → 부서 탓 금지
        self.assertNotEqual(self.blames()[-1], "UNIT")

    def test_p2_after_recovery_success_unit_failures_are_attributed_normally(self):
        """자원이 실제로 회복(다른 부서 성공)된 뒤의 실패는 정상적으로 그 부서 탓 — 패치가 귀책을 영영 막지 않는다."""
        self.prove_healthy()
        self.run_ok("media", "p2ok", MEDIA)
        self.run_fail("securities", "p2a", AI)
        self.run_ok("media", "p2ok2", MEDIA)        # 회복 증거
        self.run_fail("securities", "p2b", AI)
        self.assertEqual(self.blames()[-1], "UNIT")

    def test_p3_executor_history_insufficient_stays_unknown_and_not_unit(self):
        """증거(자원·실행기 성공 이력)가 없는 첫 실패는 UNIT 으로 단정하지 않는다."""
        self.run_fail("media", "p3a", MEDIA)
        self.assertNotEqual(self.blames()[-1], "UNIT")
        self.assertEqual(self.streak("media"), 0)

    def test_p4_resource_outage_leaves_department_counter_unchanged(self):
        """증거 없는 실패(UNKNOWN)·자원 장애 실패가 이어져도 부서 장애 카운터는 오르지 않고 격리되지 않는다."""
        for i in range(FAULT_LIMIT + 1):
            self.run_fail("media", f"p4{i}", MEDIA)
        self.assertEqual(self.streak("media"), 0)
        self.assertEqual(self.state("media"), "connected")

    # ── 자원 회로가 열린 뒤 대체 배정 (통합 지시 11번) ────────────
    def req_paid(self, unit, key, who, allow_paid):
        n = self.nonce()
        args = Router.route_args(key, {"value": 1}, unit, "research", task(), 1_000, allow_paid)
        return self.q.request_model(key, {"value": 1}, requester=who, unit=unit, action="research", task=task(), max_cost=1_000,
                                    nonce=n, signature=sign(self.keys[who], "route", args, n, self.q.instance), allow_paid=allow_paid)

    def test_open_circuit_never_falls_back_to_paid_resource_without_opt_in_and_approval(self):
        """무료 자원 회로가 열려도: 유료 허용을 안 한 요청은 무료 자원에서 기다리고(실행 안 됨), 허용한 요청도 승인 전에는 안 돈다."""
        for i in range(FAULT_LIMIT):                                  # 증거 없는 실패 3번 → 자원 회로 열림(UNKNOWN 보류)
            self.run_fail("media", f"c{i}", MEDIA)
        open_until = self.q_all("SELECT open_until FROM resource_health WHERE resource='sub'")[0][0]
        self.assertGreater(open_until, self.c.wall)
        free, _ = self.req_paid("securities", "fb-free", AI, False)
        paid, _ = self.req_paid("securities", "fb-paid", AI, True)
        route = lambda j: self.q_all("SELECT resource, estimate FROM routes WHERE job=?", j)[0]
        self.assertEqual(tuple(route(free)), ("sub", 0), "유료 미허용 → 무료 자원에 남아 기다림")
        self.assertEqual(route(paid)[0], "api", "유료 허용 요청만 유료 후보로 배정")
        self.assertEqual(self.job_state(free), "queued")
        self.assertEqual(self.job_state(paid), "blocked", "유료 자원은 승인 전까지 실행 대기")
        self.assertIsNone(self.q.claim(self.w), "회로가 열려 있는 동안 어느 것도 실행되지 않음")
        self.assertEqual(self.job_state(free), "queued")

    # ── 디스크 부족 (통합 지시 14번) ─────────────────────────
    def test_disk_full_rejects_new_work_loudly_and_recovers_when_space_returns(self):
        mnt = _loop_ext4(self)
        if mnt is None:
            self.skipTest("루프 ext4 마운트 불가(root·loop 장치 필요) — 건너뜀")
        import hq_core.queue as hq_queue
        orig = hq_queue._check_linux_volume
        hq_queue._check_linux_volume = lambda d: None                  # 루프 장치는 엔진이 '운영 볼륨'으로 안 받으므로 시험에서만 우회
        self.addCleanup(setattr, hq_queue, "_check_linux_volume", orig)
        self.q.close()
        moved = os.path.join(mnt, "queue")
        shutil.copytree(self.dir, moved)                               # 설정된 큐를 그대로 작은 디스크로 옮김
        self.dir = moved
        self.q = self.open()
        jobs_before = self.q_all("SELECT count(*) FROM jobs")[0][0]
        filler = os.path.join(mnt, "filler.bin")
        with open(filler, "wb") as f:
            try:
                while True:
                    f.write(b"x" * 4096)
                    f.flush()
            except OSError:
                pass
        rejected = 0
        for i in range(10):
            try:
                self.req_unit("media", f"full{i}", MEDIA)
            except Exception as e:                                      # 조용히 받지 않고 오류로 거절
                self.assertIn("disk is full", str(e))
                rejected += 1
        self.assertEqual(rejected, 10)
        os.remove(filler)
        self.assertTrue(self.q.verify_audit())
        self.assertEqual(self.q_all("SELECT count(*) FROM jobs")[0][0], jobs_before, "거절된 요청은 일감으로 남지 않음")
        self.q.close()
        self.q = self.open()
        self.q.recover()
        self.assertEqual(self.q_all("PRAGMA integrity_check")[0][0], "ok")
        job, _ = self.req_unit("media", "after-space", MEDIA)           # 공간이 돌아오면 다시 받음
        self.assertEqual(self.job_state(job), "queued")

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
