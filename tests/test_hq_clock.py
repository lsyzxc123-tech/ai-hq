"""Phase 1B-3 시계 이상 시험: 탐지 → 신규 획득 중단 → 안정 관측 → 승인된 재개·대조 (Claude, 2026-12-06)."""
import os
import sqlite3
import tempfile
import unittest

from hq_core import queue
from hq_core.queue import Queue


class Clocks:
    def __init__(self):
        self.wall, self.mono, self.boot = 1_000_000_000, 50_000, "boot-a"

    def tick(self, ms, wall=None):
        self.mono += ms
        self.wall += ms if wall is None else wall


class ClockGuard(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.c = Clocks()
        self.q = self.open()

    def open(self):
        q = Queue(self.dir, clock=lambda: self.c.wall, monotonic=lambda: self.c.mono, boot=lambda: self.c.boot)
        self.addCleanup(q.close)
        return q

    def worker(self, q=None):
        return (q or self.q).register("w", capacity=4)

    def log(self):
        return [tuple(r) for r in self.q.db.execute("SELECT kind,detail FROM clock_log ORDER BY id")]

    def test_steady_clock_never_halts(self):
        self.q.submit("a", {"value": 1})
        for _ in range(20):
            self.c.tick(1_000)
            self.assertIsNone(self.q.clock_status()["halted"])
        self.assertIsNotNone(self.q.claim(self.worker()))

    def test_slow_drift_is_tolerated(self):
        self.q.clock_status()
        self.c.tick(36_000_000, wall=36_000_000 + 3_000)  # 10시간에 3초 (100 ppm 안)
        self.assertIsNone(self.q.clock_status()["halted"])

    def test_forward_jump_halts_claims_and_lease_expiry(self):
        w = self.worker()
        self.q.submit("a", {"value": 1})
        self.q.submit("b", {"value": 2})
        claim = self.q.claim(w)
        self.c.tick(1_000, wall=3_600_000)  # 벽시계만 1시간 앞으로
        self.assertEqual(self.q.recover(), 0)  # 임대를 의심스러운 시계로 회수하지 않음
        self.assertIsNone(self.q.claim(w))
        self.assertEqual(self.q.clock_status()["halted"], "clock jump")
        self.assertEqual(self.q.db.execute("SELECT state FROM jobs WHERE id=?", (claim[0],)).fetchone()[0], "running")
        self.assertEqual(self.log(), [("halt", "clock jump")])

    def test_backward_jump_halts(self):
        self.q.clock_status()
        self.c.tick(1_000, wall=-600_000)
        self.assertEqual(self.q.clock_status()["halted"], "clock jump")

    def test_boot_change_and_monotonic_reset_halt(self):
        self.q.clock_status()
        self.c.boot = "boot-b"
        self.c.tick(1_000)
        self.assertEqual(self.q.clock_status()["halted"], "restart")
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        q = Queue(other.name, clock=lambda: self.c.wall, monotonic=lambda: self.c.mono, boot=lambda: None)
        self.addCleanup(q.close)
        q.clock_status()
        self.c.mono -= 40_000  # 단조 시계가 처음부터 다시 셈 = 재부팅
        self.c.wall += 1_000
        self.assertEqual(q.clock_status()["halted"], "restart")

    def test_halt_survives_reopen(self):
        self.q.clock_status()
        self.c.tick(1_000, wall=3_600_000)
        self.q.clock_status()
        self.q.close()
        q = self.open()
        self.assertEqual(q.clock_status()["halted"], "clock jump")
        self.assertIsNone(q.claim(self.worker(q)))

    def test_resume_requires_stable_observation(self):
        self.q.clock_status()
        self.c.tick(1_000, wall=3_600_000)
        self.q.clock_status()
        self.assertFalse(self.q.resume_clock("r1"))  # 아직 안정 관측 없음
        self.c.tick(1_000)
        self.q.clock_status()
        self.c.tick(queue.CLOCK_STABLE_MS - 2_000)
        self.assertFalse(self.q.resume_clock("r1"))  # 안정 기간 모자람
        self.c.tick(1_000, wall=5_000)  # 안정 중 또 튐 → 처음부터
        self.c.tick(queue.CLOCK_STABLE_MS)
        self.assertFalse(self.q.resume_clock("r1"))
        self.c.tick(1_000)
        self.assertFalse(self.q.resume_clock("r1"))  # 튄 뒤 첫 안정 관측 = 여기서부터 셈
        self.c.tick(queue.CLOCK_STABLE_MS)
        self.assertTrue(self.q.resume_clock("r1"))
        self.assertIsNone(self.q.clock_status()["halted"])
        self.assertFalse(self.q.resume_clock("r2"))  # 멈춘 상태가 아니면 재개 없음

    def halt_and_stabilize(self, q=None):
        q = q or self.q
        q.clock_status()
        self.c.tick(1_000, wall=3_600_000)
        q.clock_status()
        self.c.tick(1_000)
        q.clock_status()
        self.c.tick(queue.CLOCK_STABLE_MS + 1)

    def test_resume_blocks_unconfirmed_running_work(self):
        # 성공 기준: 미확인 외부 작업 자동 재실행 0, 옛 세대 유효 쓰기 0, 미조정 임대 재개 0
        w = self.worker()
        a = self.q.submit("a", {"value": 1})
        b = self.q.submit("b", {"value": 2}, depends_on=[a])
        old = self.q.claim(w)
        self.halt_and_stabilize()
        self.assertTrue(self.q.resume_clock("ok"))
        self.assertEqual(self.q.db.execute("SELECT count(*) FROM jobs WHERE state='running'").fetchone()[0], 0)
        self.assertEqual(self.q.db.execute("SELECT state FROM jobs WHERE id=?", (a,)).fetchone()[0], "blocked")
        self.assertFalse(self.q.act(old, "complete", 2))
        self.assertEqual(self.q.db.execute("SELECT count(*) FROM results").fetchone()[0], 0)
        self.c.tick(10_000)
        self.assertTrue(self.q.heartbeat(w))  # 재개 때 하트비트를 새로 맞춰서 TTL 안에서는 살아 있음
        self.assertIsNone(self.q.claim(w))  # a 는 승인 없이는 안 돎, b 는 a 를 기다림
        self.q.issue_approval("re-a", a, old[2], self.c.wall + 60_000)
        self.assertTrue(self.q.resume("re-a", a, old[2]))
        new = self.q.claim(w)
        self.assertEqual((new[0], new[2]), (a, old[2] + 1))
        self.assertTrue(self.q.act(new, "complete", 2))
        self.assertEqual(self.q.claim(w)[0], b)
        kinds = self.log()
        self.assertEqual([k for k, _ in kinds], ["halt", "resume"])
        self.assertIn('"reconciled":1', kinds[1][1])

    def test_resume_request_is_single_use(self):
        self.halt_and_stabilize()
        self.assertTrue(self.q.resume_clock("once"))
        self.halt_and_stabilize()
        self.assertFalse(self.q.resume_clock("once"))
        self.assertTrue(self.q.resume_clock("twice"))

    def test_no_release_without_resume(self):
        # 성공 기준: 승인 없는 위험 상태 해제 0 — 시계가 오래 안정돼도 스스로 풀리지 않음
        self.halt_and_stabilize()
        for _ in range(10):
            self.c.tick(60_000)
            self.assertEqual(self.q.clock_status()["halted"], "clock jump")

    def test_cumulative_small_steps_halt(self):
        self.q.clock_status()
        for _ in range(5):
            self.c.tick(10_000, wall=11_500)  # 매번 1.5초씩 (한 번에는 허용 범위)
            self.q.clock_status()
        self.assertEqual(self.q.clock_status()["halted"], "clock drift")

    def test_reference_restarts_after_resume(self):
        self.q.clock_status()
        self.c.tick(10_000, wall=11_500)
        self.q.clock_status()
        self.halt_and_stabilize()
        self.assertTrue(self.q.resume_clock("r"))
        self.c.tick(10_000, wall=11_500)
        self.assertIsNone(self.q.clock_status()["halted"])

    def test_lost_boot_id_halts(self):
        self.q.clock_status()
        self.c.boot = None
        self.c.tick(1_000)
        self.assertEqual(self.q.clock_status()["halted"], "restart")

    def test_reboot_then_late_time_sync_restarts_stabilization(self):
        self.q.clock_status()
        self.c.boot, self.c.mono = "boot-b", 1_000
        self.c.wall += 120_000
        self.q.clock_status()
        self.c.tick(1_000)
        self.q.clock_status()
        self.c.tick(1_000, wall=90_000)  # 부팅 뒤 늦은 시간 동기화
        self.c.tick(queue.CLOCK_STABLE_MS + 1)
        self.assertFalse(self.q.resume_clock("r"))  # 안정 관측이 처음부터
        self.c.tick(1_000)
        self.q.clock_status()
        self.c.tick(queue.CLOCK_STABLE_MS + 1)
        self.assertTrue(self.q.resume_clock("r"))
        self.assertEqual([d for k, d in self.log() if k == "halt"], ["restart"])

    def test_approvals_not_issued_or_consumed_while_halted(self):
        # 성공 기준: 만료된 승인 재활성화 0, 이상 중 승인 소모 0
        w = self.worker()
        a = self.q.submit("a", {"value": 1})
        claim = self.q.claim(w)
        self.q.act(claim, "block")
        self.q.issue_approval("ap", a, claim[2], self.c.wall + 10_000)
        self.c.tick(1_000, wall=-3_600_000)  # 역행: 만료가 다시 미래처럼 보이게
        self.assertFalse(self.q.resume("ap", a, claim[2]))
        with self.assertRaises(ValueError):
            self.q.issue_approval("ap2", a, claim[2], self.c.wall + 10_000)
        self.assertEqual(self.q.db.execute("SELECT consumed FROM approvals WHERE request='ap'").fetchone()[0], 0)
        self.c.tick(1_000)
        self.q.clock_status()
        self.c.tick(queue.CLOCK_STABLE_MS + 1)
        self.assertTrue(self.q.resume_clock("r"))
        self.c.tick(3_600_000 + 20_000)  # 역행분까지 지나 실제로 만료 시각이 지남 (시계 바닥은 뒤로 안 감)
        self.assertFalse(self.q.resume("ap", a, claim[2]))

    def test_concurrent_detection_logs_one_halt(self):
        # 여러 워커(연결)가 같은 이상을 동시에 봐도 멈춤 기록은 하나, 신규 획득 0
        qs = [self.open() for _ in range(3)]
        w = self.worker()
        self.q.submit("a", {"value": 1})
        self.q.clock_status()
        self.c.tick(1_000, wall=3_600_000)
        self.assertEqual([q.claim(w) for q in qs], [None, None, None])
        self.assertEqual(self.log(), [("halt", "clock jump")])

    def test_crash_before_commit_redetects(self):
        self.q.clock_status()
        self.c.tick(1_000, wall=3_600_000)
        with self.assertRaises(RuntimeError):
            with self.q.transaction():
                self.q._now()
                raise RuntimeError("killed before commit")
        self.assertEqual(self.log(), [])
        self.assertEqual(self.q.clock_status()["halted"], "clock jump")

    def test_manual_halt_for_restore(self):
        w = self.worker()
        self.q.submit("a", {"value": 1})
        self.assertTrue(self.q.halt_clock("db-restore"))
        self.assertFalse(self.q.halt_clock("again"))
        self.assertIsNone(self.q.claim(w))
        self.c.tick(1_000)
        self.q.clock_status()
        self.c.tick(queue.CLOCK_STABLE_MS + 1)
        self.assertTrue(self.q.resume_clock("restored"))
        self.assertEqual(self.log()[0], ("halt", "manual:db-restore"))

    def test_single_owner_after_resume(self):
        # 성공 기준: 동일 작업 중복 소유 0
        ws = [self.worker() for _ in range(3)]
        for i in range(4):
            self.q.submit(f"j{i}", {"value": i})
        for w in ws:
            self.q.claim(w)
        self.halt_and_stabilize()
        self.assertTrue(self.q.resume_clock("r"))
        for w in ws:
            self.q.heartbeat(w)
        self.c.tick(5_000)
        got = [self.q.claim(w) for w in ws]
        ids = [g[0] for g in got if g]
        self.assertEqual(len(ids), len(set(ids)))
        owners = self.q.db.execute("SELECT id,count(DISTINCT worker) FROM jobs WHERE state='running' GROUP BY id").fetchall()
        self.assertTrue(all(n == 1 for _, n in owners))

    # --- 독립 검증(별도 에이전트)에서 찾은 결함의 회귀 시험 ---
    def test_forward_jump_does_not_poison_queue_time(self):
        w = self.worker()
        a = self.q.submit("a", {"value": 1})
        self.q.claim(w)
        self.q.clock_status()
        floor = self.q.db.execute("SELECT last_ms FROM clock_floor").fetchone()[0]
        self.c.tick(1_000, wall=86_400_000)  # 하루 앞으로 튐
        self.q.clock_status()
        self.assertEqual(self.q.db.execute("SELECT last_ms FROM clock_floor").fetchone()[0], floor)
        self.c.tick(1_000, wall=-86_400_000 + 1_000)  # 바로 잡힘
        self.q.clock_status()
        self.c.tick(1_000)
        self.q.clock_status()
        self.c.tick(queue.CLOCK_STABLE_MS + 1)
        self.assertTrue(self.q.resume_clock("r"))
        self.assertEqual(self.q.db.execute("SELECT state FROM jobs WHERE id=?", (a,)).fetchone()[0], "blocked")
        self.q.submit("b", {"value": 2})
        w2 = self.worker()
        c = self.q.claim(w2)
        self.c.tick(31_000)  # 실제 시간으로 임대가 끝나면 회수됨 (하루 동안 얼지 않음)
        self.assertEqual(self.q.recover(), 1)
        self.assertEqual(self.q.db.execute("SELECT state FROM jobs WHERE id=?", (c[0],)).fetchone()[0], "retry_wait")

    def test_backward_jump_resume_honours_real_expiry(self):
        w = self.worker()
        a = self.q.submit("a", {"value": 1})
        c = self.q.claim(w)
        self.q.act(c, "block")
        self.q.issue_approval("before", a, c[2], self.c.wall + 10_000)
        self.c.tick(1_000, wall=-3_600_000)
        self.q.clock_status()
        self.c.tick(1_000)
        self.q.clock_status()
        self.c.tick(queue.CLOCK_STABLE_MS + 1)
        self.assertTrue(self.q.resume_clock("r"))
        self.assertFalse(self.q.resume("before", a, c[2]))  # 의심 시계에서 낸 승인은 재개 때 무효
        self.q.issue_approval("after", a, c[2], self.c.wall + 10_000)  # 실제 시각 기준 만료로 다시 냄
        self.c.tick(11_000)
        self.assertFalse(self.q.resume("after", a, c[2]))  # 실제 10초 뒤 만료

    def test_fast_clock_during_stabilization_is_not_stable(self):
        self.q.clock_status()
        self.c.tick(1_000, wall=3_600_000)
        self.q.clock_status()
        for _ in range(60):
            self.c.tick(100, wall=2_099)  # 한 번에는 2초 안, 합치면 크게 빠름
            self.q.clock_status()
        self.assertFalse(self.q.resume_clock("r"))

    def test_resume_request_id_matched_exactly(self):
        self.halt_and_stabilize()
        self.assertTrue(self.q.resume_clock("rA1"))
        self.halt_and_stabilize()
        self.assertTrue(self.q.resume_clock("r_1"))

    def test_no_write_during_halt(self):
        w = self.worker()
        a = self.q.submit("a", {"value": 1})
        old = self.q.claim(w)
        self.q.clock_status()
        self.c.tick(1_000, wall=-600_000)  # 역행: 시계 바닥 때문에 임대는 살아 보임
        for action in ("renew", "complete", "retry", "fail", "block"):
            self.assertFalse(self.q.act(old, action, 7))
        self.assertEqual(self.q.db.execute("SELECT state FROM jobs WHERE id=?", (a,)).fetchone()[0], "running")
        self.assertEqual(self.q.db.execute("SELECT count(*) FROM results").fetchone()[0], 0)

    # --- 2차 독립 검증: 오래 켜 둔 뒤에도 허용치가 커지지 않음 ---
    def long_uptime(self, days):
        for _ in range(days * 24):
            self.c.tick(3_600_000)
            self.assertIsNone(self.q.clock_status()["halted"])

    def test_fast_clock_after_long_uptime_halts(self):
        self.long_uptime(30)
        for _ in range(100):
            self.c.tick(100, wall=2_050)  # 실제보다 약 20배 빠름, 한 번에는 2초 안
            self.q.clock_status()
        self.assertEqual(self.q.clock_status()["halted"], "clock drift")

    def test_frozen_wall_after_long_uptime_halts(self):
        self.long_uptime(30)
        for _ in range(5):
            self.c.tick(1_000, wall=0)
            self.q.clock_status()
        self.assertEqual(self.q.clock_status()["halted"], "clock drift")

    def test_idle_then_large_step_halts(self):
        self.q.clock_status()
        self.c.tick(30 * 86_400_000, wall=30 * 86_400_000 - 2_400_000)  # 30일 쉬고 40분 역행
        self.assertEqual(self.q.clock_status()["halted"], "clock jump")

    def test_invalid_observation_fails_closed(self):
        q = Queue(self.dir, clock=lambda: self.c.wall, monotonic=lambda: 1.5, boot=lambda: None)
        self.addCleanup(q.close)
        with self.assertRaises(ValueError):
            q.clock_status()

    def test_injected_wall_clock_alone_keeps_legacy_behaviour(self):
        now = [10_000]
        q = Queue(self.dir, clock=lambda: now[0], allow_unregistered=True)
        self.addCleanup(q.close)
        q.submit("a", {"value": 1})
        now[0] = 1  # 뒤로 튀어도 1A 동작(시계 바닥)만
        self.assertIsNotNone(q.claim("legacy"))
        self.assertIsNone(q.clock_status()["halted"])

    def test_v3_database_migrates_to_clock_schema(self):
        self.q.close()
        path = os.path.join(self.dir, "synthetic-queue.sqlite3")
        db = sqlite3.connect(path)
        db.execute("DROP TABLE clock_guard")
        db.execute("DROP TABLE clock_log")
        for table in ("audit", "used_nonces", "reservations", "unit_budgets", "authorizations", "grants",
                      "principals", "control_state", "resources", "task_kinds", "data_floor", "routes",
                      "resource_usage", "resource_health", "resource_stats", "worker_principals", "bindings",
                      "route_flags", "unit_links", "unit_reports", "unit_faults", "unit_outcomes"):  # Phase 2~5 도 v3 이후라 함께 지움
            db.execute(f"DROP TABLE {table}")
        db.execute("PRAGMA user_version=3")
        db.commit()
        db.close()
        q = self.open()
        self.assertEqual(q.db.execute("PRAGMA user_version").fetchone()[0], 9)
        self.assertIsNone(q.clock_status()["halted"])


if __name__ == "__main__":
    unittest.main()
