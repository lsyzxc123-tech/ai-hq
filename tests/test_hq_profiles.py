"""자원 프로필 SMALL·MEDIUM 합성 시험 (야간 작업 F). 실제 A1·증설·ARM64 검증은 NOT_RUN."""
import ast
import inspect
import tempfile
import unittest
from pathlib import Path

from hq_core import profiles
from hq_core.profiles import Profile, Profiled, SMALL, MEDIUM
from hq_core.queue import Queue
from hq_core.router import Router
from test_hq_router import Base, task

HQ = Path(__file__).resolve().parents[1]


class PQ(Profiled, Queue):
    pass


class PR(Profiled, Router):
    pass


class QueueProfiles(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir, self.now, self.free = t.name, 100, 8192

    def open(self, profile):
        q = PQ(self.dir, profile=profile, free_mb=lambda: self.free, clock=lambda: self.now)
        self.addCleanup(q.close)
        return q

    def drain_claims(self, q, w, n=10):
        got = []
        for _ in range(n):
            c = q.claim(w)
            if c is None:
                break
            got.append(c)
        return got

    def test_host_cap_small_vs_medium_and_waiting_is_not_failure(self):
        q = self.open(SMALL)
        w = [q.register("w", capacity=8) for _ in range(3)]      # 워커별 capacity 합 24 > 호스트 상한
        for i in range(6):
            q.submit("lo%d" % i, {"value": i})                  # 우선순위 0
        got = [c for s in w for c in self.drain_claims(q, s)]
        self.assertEqual(len(got), SMALL.max_running - SMALL.reserve)   # 낮은 우선순위는 예약 칸을 못 씀
        states = [r[0] for r in q.db.execute("SELECT state FROM jobs ORDER BY id")]
        self.assertEqual(states.count("queued"), 5)               # 대기, 실패 아님
        self.assertNotIn("failed", states)

    def test_high_priority_uses_reserved_slot_then_capped(self):
        q = self.open(SMALL)
        s = q.register("w", capacity=8)
        q.submit("lo", {"value": 1})
        q.submit("hi1", {"value": 2}, priority=SMALL.high_priority)   # 경계값 7 자체도 예약 칸 사용
        q.submit("hi2", {"value": 3}, priority=SMALL.high_priority)
        got = self.drain_claims(q, s)
        self.assertEqual(len(got), SMALL.max_running)             # 상한 2 를 넘지 않음
        running = {r[0] for r in q.db.execute("SELECT request_key FROM jobs WHERE state='running'")}
        self.assertEqual(running, {"hi1", "hi2"})                  # 낮은 우선순위는 밀림

    def test_profile_switch_keeps_data_and_widens_cap(self):
        q = self.open(SMALL)
        s = q.register("w", capacity=8)
        for i in range(6):
            q.submit("j%d" % i, {"value": i}, priority=8)
        first = self.drain_claims(q, s)
        self.assertEqual(len(first), SMALL.max_running)
        q.close()
        q2 = self.open(MEDIUM)                                    # 같은 데이터 폴더, 프로필만 교체
        self.assertEqual(q2.db.execute("SELECT count(*) FROM jobs").fetchone()[0], 6)
        self.assertEqual(q2.db.execute("SELECT count(*) FROM jobs WHERE state='running'").fetchone()[0], 2)
        more = self.drain_claims(q2, s)
        self.assertEqual(len(more), MEDIUM.max_running - SMALL.max_running)
        q2.close()
        q3 = self.open(SMALL)                                     # 되돌려도 실행 중 작업 유지, 새 작업만 막힘
        self.assertEqual(q3.db.execute("SELECT count(*) FROM jobs WHERE state='running'").fetchone()[0], 4)
        self.assertIsNone(q3.claim(s))

    def test_low_memory_or_unknown_waits(self):
        q = self.open(SMALL)
        s = q.register("w")
        q.submit("a", {"value": 1}, priority=9)
        self.free = SMALL.min_free_mb - 1
        self.assertIsNone(q.claim(s))
        q._free_mb = lambda: None                                  # 못 읽으면 닫힌 쪽
        self.assertIsNone(q.claim(s))
        q._free_mb = lambda: SMALL.min_free_mb
        self.assertIsNotNone(q.claim(s))                           # 여유가 돌아오면 같은 작업을 받음

    def test_profile_definitions_valid(self):
        self.assertLess(SMALL.max_running, MEDIUM.max_running)
        self.assertEqual(profiles.get("SMALL"), SMALL)
        for bad in ("small", "", None, "LARGE"):
            with self.assertRaises(ValueError):
                profiles.get(bad)
        with self.assertRaises(ValueError):
            Profile("X", 2, 2, 7, 1, 1, 1)                         # reserve >= max_running
        with self.assertRaises(TypeError):
            PQ(self.dir, profile="SMALL")
        # c2_host 의 cfg 이름과 같고, 메모리 상한이 실제 A1 6GB 안
        import sys
        sys.path.insert(0, str(HQ / "tools"))
        import c2_host
        self.assertLessEqual(set(SMALL.c2_cfg()), set(c2_host.DEFAULTS))
        self.assertLess(SMALL.max_mem_mb, 6 * 1024)
        self.assertLess(MEDIUM.max_mem_mb, 12 * 1024)

    def test_no_hardcoded_host_sizes_in_core(self):
        # 호스트 크기·코어 수를 읽거나 박아 둔 곳이 hq_core 에 없음 (프로필만이 자원 값을 가짐)
        for p in (HQ / "hq_core").glob("*.py"):
            if p.name == "profiles.py":
                continue
            src = p.read_text(encoding="utf-8")
            for bad in ("cpu_count", "OCPU", "nproc"):
                self.assertNotIn(bad, src, p.name)


class RouterProfiles(Base):
    def open(self):
        q = PR(self.dir, profile=SMALL, free_mb=lambda: 8192, keys=self.keys, owner="owner",
               clock=lambda: self.c.wall, monotonic=lambda: self.c.mono, boot=lambda: "b")
        self.addCleanup(q.close)
        return q

    def test_profile_keeps_budget_and_approval_gates(self):
        job, _ = self.req(t=task(quality=5, difficulty=5), max_cost=1_000)   # 자동 한도 초과 → 사람 승인 필요
        self.assertIsNone(self.q.claim(self.w))
        before = self.q.db.execute("SELECT * FROM unit_budgets ORDER BY unit,period").fetchall()
        self.assertTrue(before)
        self.q.close()
        self.q = PR(self.dir, profile=MEDIUM, free_mb=lambda: 8192, keys=self.keys, owner="owner",
                    clock=lambda: self.c.wall, monotonic=lambda: self.c.mono, boot=lambda: "b")
        self.addCleanup(self.q.close)
        self.assertIsNone(self.q.claim(self.w))            # 프로필을 바꿔도 승인 없이는 그대로 대기
        self.assertEqual([tuple(r) for r in before],      # 예산 칸은 프로필과 무관하게 같음
                         [tuple(r) for r in self.q.db.execute("SELECT * FROM unit_budgets ORDER BY unit,period")])
        self.approve(job)
        self.assertIsNotNone(self.q.claim(self.w))          # 승인 뒤에는 새 프로필에서 실행
        self.assertEqual(self.q.db.execute("SELECT count(*) FROM reservations").fetchone()[0], 1)  # 예약 1건(이중 계상 없음)


if __name__ == "__main__":
    unittest.main()
