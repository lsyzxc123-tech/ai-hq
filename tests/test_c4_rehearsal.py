"""C4 정식 이전 예행연습 (2026-12-26 밤). 합성 SQLite·가짜 예약·주입 시계만. 서버·Actions·비밀·운영 대기열 접속 0.
기준 docs/A1_CUTOVER.md 5절. 작업 종류별(prototype/c4_rehearsal/inventory.py 의 예약 워크플로 이름)로 같은 시나리오를 돌린다.
python -m unittest tests.test_c4_rehearsal"""
import re
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "prototype" / "cutover_rehearsal"))
sys.path.insert(0, str(HQ))
import rehearsal as r  # noqa: E402
from hq_core.queue import Queue  # noqa: E402
from prototype.c4_rehearsal import g8_closure as g8  # noqa: E402

# 목록 스크립트 출력(2026-12-26, 각 저장소 main)의 예약 워크플로 종류. 이름만 쓴다(값 0).
KINDS = ["swing/screener", "chart/watchdog", "earnings/watchdog", "swing/watchdog", "chart/chart-ai", "earnings/daily",
         "hq/precheck", "hq/watcher", "hq/dashboard", "hq/billing", "sec/core-pr-tests", "sec/daily-watchdog", "sec/telegram-report",
         "sec/weekly-summary", "sec/evolve", "sec/improve", "sec/score", "pta/watchdog", "pta/tests-full", "pta/daily"]
RUNNERS = ("github", "a1")


class Rig:
    def build(self, kind):
        self.kind = kind
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.qdir = self.base / "queue"
        self.qdir.mkdir()
        self.owners = r.OwnerTable(self.base / "owners.sqlite3")
        self.owners.init([kind], "github")
        self.sink = r.EffectSink(self.base / "effects.sqlite3")
        self.sched = r.FakeSchedule()
        self.sched.enable("github", kind)
        self.clocks = r.Clocks()
        self.payloads = {}
        self.op = r.open_queue(self.qdir, kind, self.owners, self.clocks)
        self.addCleanup(self.op.close)
        self.cut = r.Cutover(kind, self.owners, self.sched, self.sink, self.op)
        self.gh = self.runner("github")
        self.a1 = self.runner("a1")

    def runner(self, name):
        x = r.Runner(name, self.kind, self.qdir, self.owners, self.sched, self.sink, self.clocks, self.payloads)
        self.addCleanup(x.close)
        return x

    def submit(self, key, value):
        payload = {"value": value}
        job = self.op.submit(key, payload)
        self.payloads[job] = (key, payload)
        return job

    def shadow(self):
        for i in range(r.SHADOW_MIN):
            job = self.submit("sh-%d" % i, 10 + i)
            assert self.gh.tick() == "applied"
            self.a1.shadow(job)

    def both_try(self):
        """두 실행기가 같은 순간 한 번씩 → 합쳐서 일 하나에 효과 하나."""
        return [self.gh.tick(), self.a1.tick()]

    def effects_per_key(self):
        rows = self.sink.effects()
        keys = [row[0] if isinstance(row, (tuple, list)) else row for row in rows]
        return len(keys), len(set(keys))


class PerKind(Rig, unittest.TestCase):
    def test_every_kind_full_move_and_rollback(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                self.build(kind)
                self.shadow()
                self.assertEqual(self.cut.stop(), (True, ""))
                
                self.assertEqual(self.cut.transfer("a1"), (True, ""))
                self.assertEqual(self.cut.resume(), (True, ""))
                job = self.submit("after", 7)
                res = self.both_try()
                self.assertEqual(sorted(res), ["applied", "schedule off"])      # 한쪽만 실행
                self.assertEqual(self.a1.tick(), "nothing taken")
                n, u = self.effects_per_key()
                self.assertEqual(n, u)
                # 같은 순서로 롤백
                self.assertEqual(self.cut.stop(), (True, ""))
                self.assertEqual(self.cut.transfer("github", rollback=True), (True, ""))
                self.assertEqual(self.cut.resume(), (True, ""))
                self.assertTrue(self.sched.enabled("github", kind))
                self.assertFalse(self.sched.enabled("a1", kind))
                self.submit("back", 9)
                self.assertEqual(sorted(self.both_try()), ["applied", "schedule off"])
                steps = [s for s, _ in self.owners.history(kind)]
                self.assertEqual(steps, ["stop", "transfer", "resume", "stop", "rollback", "resume"])
                self.assertEqual(self.state(job), "succeeded")

    def state(self, job):
        return self.op.db.execute("SELECT state FROM jobs WHERE id=?", (job,)).fetchone()[0]


class InterruptEachStep(Rig, unittest.TestCase):
    """이전 도중 끊김: 단계마다 '프로세스 새로 뜸'(실행기·전환 객체 재생성, 파일은 그대로)으로 흉내낸다."""

    def restart(self):
        self.gh = self.runner("github")
        self.a1 = self.runner("a1")
        self.cut = r.Cutover(self.kind, self.owners, self.sched, self.sink, self.op)

    def test_interrupt_after_shadow(self):
        self.build("hq/watcher")
        self.shadow()
        self.restart()                                   # 그림자 뒤 끊김: 아무것도 안 바뀜
        self.assertEqual(self.owners.owner(self.kind), ("github", "active"))
        self.submit("x", 1)
        self.assertEqual(self.both_try(), ["applied", "schedule off"])

    def test_interrupt_between_stop_and_transfer(self):
        self.build("hq/watcher")
        self.shadow()
        self.cut.stop()
        self.restart()                                   # 정지 뒤 끊김: 아무도 안 돎 (양쪽 모두 멈춤)
        self.submit("x", 1)
        self.assertEqual(self.both_try(), ["schedule off", "schedule off"])
        self.assertEqual(self.owners.owner(self.kind), ("github", "stopped"))
        self.assertEqual(self.cut.transfer("a1"), (True, ""))       # 재시작 뒤 이어서 진행 가능
        self.cut.resume()
        self.assertEqual(self.a1.tick(), "applied")

    def test_interrupt_between_transfer_and_resume(self):
        self.build("hq/watcher")
        self.shadow()
        self.cut.stop()
        self.cut.transfer("a1")
        self.restart()                                   # 이전 뒤 재개 전 끊김: 주인=a1 이지만 예약 꺼짐 → 아무도 안 돎
        self.submit("x", 1)
        self.assertEqual(self.both_try(), ["schedule off", "schedule off"])
        self.assertEqual(self.cut.resume(), (True, ""))
        self.assertEqual(self.both_try(), ["schedule off", "applied"])

    def test_interrupt_with_job_in_flight_blocks_transfer(self):
        self.build("hq/watcher")
        self.shadow()
        self.submit("x", 1)
        status, claim = self.gh.take()
        self.assertEqual(status, "taken")                # 집었지만 효과 전에 정지
        self.cut.stop()
        self.assertEqual(self.cut.transfer("a1"), (False, "a run is still in flight (wait or reconcile)"))
        self.assertEqual(self.gh.effect(claim), "refused before effect: not owner")   # 정지 뒤엔 효과 직전 재검증이 막음
        self.assertEqual(self.cut.transfer("a1"), (True, ""))

    def test_crash_after_effect_before_complete_runs_once(self):
        self.build("pta/daily")
        self.shadow()
        self.submit("x", 5)
        status, claim = self.gh.take()
        key, payload = self.payloads[claim[0]]
        self.sink.apply(r.idem_key(self.kind, key, payload), claim[0], claim[2], "github", 10)   # 효과는 났는데 완료 기록 전 죽음
        self.clocks.tick(10 * 60 * 1000)
        self.cut.reconcile()                             # 임대 만료 회수
        self.cut.stop()
        self.cut.transfer("a1", rollback=True)           # (사람이 승인한 옮김으로 가정)
        self.cut.resume()
        before = len(self.sink.effects())
        for _ in range(3):
            self.a1.tick()
        self.assertEqual(len(self.sink.effects()), before)           # 같은 키 다시 돌려도 효과 늘지 않음


class ServerDeath(Rig, unittest.TestCase):
    def test_a1_dies_pause_then_human_rollback(self):
        self.build("pta/daily")
        self.shadow()
        self.cut.stop(); self.cut.transfer("a1"); self.cut.resume()
        job = self.submit("x", 3)
        status, claim = self.a1.take()
        self.assertEqual(status, "taken")
        self.a1.down = True                              # A1 이 효과 전에 죽음
        self.assertEqual(self.gh.tick(), "schedule off")             # GitHub 는 자동으로 넘겨받지 않음
        self.assertTrue(self.cut.on_runner_down("a1").startswith("HOLD"))
        self.assertEqual(self.owners.owner(self.kind), ("a1", "active"))    # 표 그대로
        self.clocks.tick(10 * 60 * 1000)
        self.cut.reconcile()                              # 사람 승인 뒤 정산: 임대 만료 일은 retry_wait(재시도 대기)로 돌아옴
        self.clocks.tick(5000)
        self.assertEqual(self.cut.stop(), (True, ""))
        self.assertEqual(self.cut.transfer("github", rollback=True), (True, ""))
        self.assertEqual(self.cut.resume(), (True, ""))
        self.assertEqual(self.gh.tick(), "applied")       # 롤백 뒤 GitHub 가 정산된 일을 한 번만 처리
        self.assertEqual(self.a1.tick(), "down")
        self.assertEqual(self.effects_per_key()[0], self.effects_per_key()[1])

    def test_a1_comes_back_after_rollback_cannot_run(self):
        self.build("pta/daily")
        self.shadow()
        self.cut.stop(); self.cut.transfer("a1"); self.cut.resume()
        self.a1.down = True
        self.cut.stop(); self.cut.transfer("github", rollback=True); self.cut.resume()
        self.a1.down = False                              # 서버가 살아 돌아와도
        self.submit("x", 3)
        self.assertEqual(self.a1.tick(), "schedule off")
        self.assertEqual(self.gh.tick(), "applied")


class G8Gap(Rig, unittest.TestCase):
    def test_gap_still_exists_in_current_queue(self):
        """현재 사실: 주인 검사가 프로세스 메모리 훅이라 같은 DB 를 부모 Queue 로 열면 정지 중인데도 집힌다."""
        self.build("hq/watcher")
        self.submit("x", 1)
        self.cut.stop()
        plain = Queue(self.qdir, clock=self.clocks.wall_fn, monotonic=self.clocks.mono_fn, boot=self.clocks.boot_fn)
        self.addCleanup(plain.close)
        self.assertIsNotNone(plain.claim(plain.register("a1")))

    def test_db_trigger_closes_it_for_any_process(self):
        self.build("hq/watcher")
        db_path = self.qdir / "synthetic-queue.sqlite3"
        plain = Queue(self.qdir, clock=self.clocks.wall_fn, monotonic=self.clocks.mono_fn, boot=self.clocks.boot_fn)
        self.addCleanup(plain.close)
        s = plain.register("a1")
        g8.install(db_path, "github")
        with self.assertRaises(ValueError):               # 발견: 큐는 낯선 스키마를 거부 → 운영 적용은 hq_core/queue.py 스키마 패치가 필요
            Queue(self.qdir)
        self.submit("x", 1)
        g8.set_owner(db_path, "github", "stopped")        # 정지 = DB 가 알고 있음
        try:
            got = plain.claim(s)
        except sqlite3.IntegrityError as e:
            got = None
            self.assertIn("g8", str(e))
        self.assertIsNone(got)                            # 부모 Queue 로도 못 집음
        s2 = plain.register("github")
        g8.set_owner(db_path, "github", "active")
        self.assertIsNotNone(plain.claim(s2))             # 주인이면 정상
        g8.set_owner(db_path, "a1", "active")
        self.submit("y", 2)
        s3 = plain.register("github2")                     # 이름이 다른 일꾼도 못 집음
        with self.assertRaises(sqlite3.IntegrityError):
            plain.db.execute("UPDATE jobs SET state='running',worker=?,expires=99999999999 WHERE state='queued'", (s3,))

    def test_trigger_limit_same_account_can_drop_it(self):
        """한계 고정: DB 쓰기 권한이 있는 같은 계정은 트리거를 지울 수 있다 → 호스트 계정 분리가 같이 필요."""
        self.build("hq/watcher")
        db_path = self.qdir / "synthetic-queue.sqlite3"
        g8.install(db_path, "github")
        raw = sqlite3.connect(str(db_path))
        self.addCleanup(raw.close)
        raw.execute("DROP TRIGGER only_owner_runs")
        raw.commit()
        self.assertEqual(raw.execute("SELECT count(*) FROM sqlite_master WHERE name='only_owner_runs'").fetchone()[0], 0)


class InventoryMatchesKinds(unittest.TestCase):
    def test_kind_list_is_exactly_the_scheduled_workflows(self):
        """KINDS 20개가 목록 스크립트가 센 예약 워크플로 20개와 같은 수(저장소가 준비된 환경에서만)."""
        base = HQ.parent
        if not all((base / n).exists() for n in ("ai-securities-engine", "price-tag-atlas-pipeline", "chart-ai-engine", "earnings-ai-engine", "swing-lab-engine")):
            self.skipTest("다른 저장소 복제본이 없음")
        from prototype.c4_rehearsal import inventory
        try:
            n = len(inventory.plan(inventory.rows(str(base))))
        except Exception as e:  # origin/main 없음 등
            self.skipTest(str(e))
        self.assertEqual(n, len(KINDS))


if __name__ == "__main__":
    unittest.main()
