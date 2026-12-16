"""A1 부분 이전·롤백 리허설 합성 시험 (야간 04, 2026-12-16). 기준 = docs/A1_CUTOVER.md 5절.

전부 합성이다: 임시 SQLite·가짜 예약·주입 시계. 서버·Actions·운영 대기열·원장 접속 0. PASS 는 운영 PASS 가 아니다.
python -m unittest tests.test_cutover_rehearsal
"""
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "prototype" / "cutover_rehearsal"))
import rehearsal as r  # noqa: E402
from hq_core.queue import Queue  # noqa: E402

KIND = "dept-report"


class View:
    """같은 호스트 시계에 이 연결만 벽시계를 어긋나게 보는 창."""

    def __init__(self, base, skew):
        self.base, self.skew = base, skew

    def wall_fn(self):
        return self.base.wall + self.skew

    def mono_fn(self):
        return self.base.mono

    def boot_fn(self):
        return self.base.boot


class Rig(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.qdir = base / "queue"
        self.qdir.mkdir()
        self.owners = r.OwnerTable(base / "owners.sqlite3")
        self.owners.init([KIND], "github")
        self.sink = r.EffectSink(base / "effects.sqlite3")
        self.sched = r.FakeSchedule()
        self.sched.enable("github", KIND)
        self.clocks = r.Clocks()
        self.payloads = {}
        self.op = r.open_queue(self.qdir, KIND, self.owners, self.clocks)   # 운영자 연결 (제출·정산)
        self.addCleanup(self.op.close)
        self.cut = r.Cutover(KIND, self.owners, self.sched, self.sink, self.op)
        self.gh = self.runner("github")
        self.a1 = self.runner("a1")

    def runner(self, name, clocks=None):
        x = r.Runner(name, KIND, self.qdir, self.owners, self.sched, self.sink, clocks or self.clocks, self.payloads)
        self.addCleanup(x.close)
        return x

    def submit(self, key, value):
        payload = {"value": value}
        job = self.op.submit(key, payload)
        self.payloads[job] = (key, payload)
        return job

    def state(self, job):
        return self.op.db.execute("SELECT state FROM jobs WHERE id=?", (job,)).fetchone()[0]

    def shadow_ok_for_a1(self):
        """그림자: github 가 실제로 처리한 일을 a1 이 같은 입력으로 계산만 → N 회 일치."""
        for i in range(r.SHADOW_MIN):
            job = self.submit("shadow-%d" % i, 10 + i)
            self.assertEqual(self.gh.tick(), "applied")
            self.a1.shadow(job)

    def move_to_a1(self):
        self.shadow_ok_for_a1()
        self.assertEqual(self.cut.stop(), (True, ""))
        self.assertEqual(self.cut.transfer("a1"), (True, ""))
        self.assertEqual(self.cut.resume(), (True, ""))


class NormalMove(Rig):
    def test_shadow_stop_transfer_resume(self):
        self.shadow_ok_for_a1()
        before = len(self.sink.effects())
        self.assertEqual(before, r.SHADOW_MIN)
        self.assertEqual(len(self.owners.shadows(KIND, "a1")), r.SHADOW_MIN)  # 그림자는 기록소에 효과 0
        self.assertEqual(self.cut.stop(), (True, ""))
        self.assertFalse(self.sched.enabled("github", KIND))
        self.assertEqual(self.cut.transfer("a1"), (True, ""))
        self.assertEqual(self.cut.resume(), (True, ""))
        self.assertTrue(self.sched.enabled("a1", KIND))
        self.assertFalse(self.sched.enabled("github", KIND))
        self.assertIn(("github", KIND), self.sched.on)   # 끄기만, 지우지 않음
        job = self.submit("after", 7)
        self.assertEqual(self.gh.tick(), "schedule off")
        self.assertEqual(self.a1.tick(), "applied")      # A1 첫 실제 회차
        self.assertEqual(self.state(job), "succeeded")
        self.assertEqual([s for s, _ in self.owners.history(KIND)], ["stop", "transfer", "resume"])

    def test_transfer_refused_without_matching_shadow(self):
        self.cut.stop()
        self.assertEqual(self.cut.transfer("a1"), (False, "shadow runs not matched"))
        self.cut.resume()
        for i in range(r.SHADOW_MIN):
            job = self.submit("s%d" % i, i)
            self.gh.tick()
            self.owners.record_shadow(KIND, "a1", r.idem_key(KIND, *self.payloads[job]), -1)  # 불일치
        self.cut.stop()
        self.assertEqual(self.cut.transfer("a1"), (False, "shadow runs not matched"))
        self.assertEqual(self.owners.owner(KIND), ("github", "stopped"))

    def test_order_is_enforced(self):
        self.shadow_ok_for_a1()
        self.assertEqual(self.cut.transfer("a1"), (False, "not stopped"))      # 정지 없이 이전 금지
        self.cut.stop()
        self.sched.enable("github", KIND)                                       # 예약이 살아 있으면 이전 금지
        self.assertEqual(self.cut.transfer("a1"), (False, "old schedule still on"))
        self.sched.disable("github", KIND)
        self.assertEqual(self.cut.transfer("a1"), (True, ""))
        self.assertEqual(self.owners.owner(KIND), ("a1", "stopped"))
        self.submit("x", 1)
        self.assertEqual(self.a1.tick(), "schedule off")                        # 재개 전엔 아무도 안 돎
        self.sched.enable("a1", KIND)
        self.assertEqual(self.a1.tick(), "refused: not owner")                  # 예약만 켜도 단계가 stopped 면 거부


class StopPhaseRace(Rig):
    def test_both_try_at_once_one_wins(self):
        job = self.submit("race", 5)
        self.sched.enable("a1", KIND)                     # 잘못 켜진 A1 예약 (실수 주입)
        s1, c1 = self.gh.take()
        s2, c2 = self.a1.take()
        self.assertEqual((s1, s2), ("taken", "refused: not owner"))
        self.assertIsNone(self.a1.q.claim(self.a1.session))  # 표 검사를 건너뛰고 경계에 직접 와도 거부 (G8)
        self.assertEqual(self.gh.effect(c1), "applied")
        self.assertEqual(len([e for e in self.sink.effects() if e[2] == job]), 1)

    def test_stop_between_take_and_effect(self):
        self.shadow_ok_for_a1()
        job = self.submit("mid", 3)
        status, claim = self.gh.take()
        self.assertEqual(status, "taken")
        self.cut.stop()                                    # 집은 뒤 효과 전에 정지
        self.assertEqual(self.cut.transfer("a1"), (False, "a run is still in flight (wait or reconcile)"))
        self.assertEqual(self.gh.effect(claim), "refused before effect: not owner")   # G6 직전 재검증
        self.assertEqual([e for e in self.sink.effects() if e[2] == job], [])
        self.assertEqual(self.state(job), "retry_wait")    # 효과 전이 확실 → 되돌려 놓음
        self.assertEqual(self.cut.transfer("a1"), (True, ""))
        self.cut.resume()
        self.clocks.tick(5_000)                            # 재시도 대기 지난 뒤
        self.assertEqual(self.a1.tick(), "applied")
        self.assertEqual(len([e for e in self.sink.effects() if e[2] == job]), 1)

    def test_stopped_phase_nobody_runs(self):
        self.submit("p", 1)
        self.cut.stop()
        self.sched.enable("github", KIND)
        self.sched.enable("a1", KIND)
        self.assertEqual(self.gh.tick(), "refused: not owner")
        self.assertEqual(self.a1.tick(), "refused: not owner")
        self.assertEqual(self.sink.effects(), [])


class OwnerTableFailClosed(Rig):
    def corrupt(self, sql, args=()):
        db = sqlite3.connect(self.owners.path)
        db.execute(sql, args)
        db.commit()
        db.close()

    def both_refuse(self):
        self.submit("fc-%d" % len(self.payloads), 1)
        self.sched.enable("a1", KIND)
        self.assertIsNone(self.owners.owner(KIND))
        self.assertEqual(self.gh.tick(), "refused: not owner")
        self.assertEqual(self.a1.tick(), "refused: not owner")
        self.assertIsNone(self.gh.q.claim(self.gh.session))     # 경계에서도
        self.assertIsNone(self.a1.q.claim(self.a1.session))
        self.assertEqual(self.sink.effects(), [])
        self.assertEqual(self.cut.stop(), (False, "owner unknown"))
        self.assertEqual(self.cut.transfer("a1"), (False, "owner unknown"))

    def test_two_owners(self):
        self.corrupt("INSERT INTO owners VALUES(?,?,'active')", (KIND, "a1"))
        self.both_refuse()

    def test_same_owner_twice_is_ambiguous(self):
        self.corrupt("INSERT INTO owners VALUES(?,?,'active')", (KIND, "github"))
        self.both_refuse()

    def test_no_owner_row(self):
        self.corrupt("DELETE FROM owners")
        self.both_refuse()

    def test_unknown_runner_or_phase(self):
        self.corrupt("UPDATE owners SET runner='laptop'")
        self.both_refuse()
        self.corrupt("UPDATE owners SET runner='github', phase='half'")
        self.both_refuse()

    def test_file_missing(self):
        self.owners.path.unlink()
        self.both_refuse()

    def test_file_garbage(self):
        self.owners.path.write_bytes(b"not a database" * 100)
        self.both_refuse()


class A1DownNoAutoFailover(Rig):
    def test_a1_down_kind_pauses(self):
        self.move_to_a1()
        job = self.submit("during-outage", 4)
        self.a1.down = True
        self.sched.enable("github", KIND)                  # 누가 GitHub 예약을 다시 켜도
        self.assertEqual(self.a1.tick(), "down")
        self.assertEqual(self.gh.tick(), "refused: not owner")
        self.assertTrue(self.cut.on_runner_down("a1").startswith("HOLD"))
        self.assertEqual(self.owners.owner(KIND), ("a1", "active"))   # 자동 전환 없음
        self.assertEqual(self.state(job), "queued")
        self.assertEqual(len([e for e in self.sink.effects() if e[2] == job]), 0)

    def test_human_rollback_after_outage_with_inflight_run(self):
        self.move_to_a1()
        job = self.submit("inflight", 6)
        status, claim = self.a1.take()
        self.assertEqual(status, "taken")
        self.assertEqual(self.a1.effect(claim), "applied")   # 효과는 났는데 …
        # (효과 직후 완료 기록 전 A1 다운을 흉내: 대기열 완료를 되돌릴 수 없으니 새 일로 재현)
        job2 = self.submit("inflight-2", 8)
        status, claim2 = self.a1.take()
        key, payload = self.payloads[job2]
        self.sink.apply(r.idem_key(KIND, key, payload), job2, claim2[2], "a1", payload["value"] * 2)  # 효과만, 완료 기록 전
        self.a1.down = True
        self.assertEqual(self.cut.on_runner_down("a1")[:4], "HOLD")
        self.assertEqual(self.cut.stop(), (True, ""))                    # 사람 승인 롤백: 정지
        self.assertEqual(self.cut.transfer("github", rollback=True), (False, "a run is still in flight (wait or reconcile)"))
        self.clocks.tick(31_000)                                          # 임대·심장박동 만료
        self.assertEqual(self.cut.reconcile(), 1)                         # 정산: 임대 회수
        self.assertEqual(self.cut.transfer("github", rollback=True), (True, ""))
        self.assertEqual(self.cut.resume(), (True, ""))
        self.clocks.tick(5_000)
        self.assertEqual(self.gh.tick(), "duplicate")                     # 다시 돌려도 효과 1번뿐
        self.assertEqual(self.state(job2), "succeeded")
        self.assertEqual(len([e for e in self.sink.effects() if e[2] == job2]), 1)
        self.a1.down = False
        self.assertEqual(self.a1.effect(claim2), "refused before effect: not owner")  # 살아난 A1 의 늦은 쓰기
        self.assertEqual([s for s, _ in self.owners.history(KIND)],
                         ["stop", "transfer", "resume", "stop", "rollback", "resume"])  # 롤백도 같은 순서
        self.assertEqual(self.state(job), "succeeded")


class Rollback(Rig):
    def test_rollback_same_order(self):
        self.move_to_a1()
        self.assertEqual(self.cut.transfer("github", rollback=True), (False, "not stopped"))
        self.assertEqual(self.cut.stop(), (True, ""))
        self.assertFalse(self.sched.enabled("a1", KIND))
        self.assertEqual(self.cut.transfer("github", rollback=True), (True, ""))
        self.assertEqual(self.cut.resume(), (True, ""))
        job = self.submit("back", 2)
        self.sched.enable("a1", KIND)
        self.assertEqual(self.a1.tick(), "refused: not owner")
        self.assertEqual(self.gh.tick(), "applied")
        self.assertEqual(self.state(job), "succeeded")
        self.assertEqual([s for s, _ in self.owners.history(KIND)][-3:], ["stop", "rollback", "resume"])


class Idempotency(Rig):
    def test_same_key_twice_one_effect(self):
        job = self.submit("dup", 9)
        self.assertEqual(self.submit("dup", 9), job)               # 대기열 요청 키: 같은 일 하나
        with self.assertRaises(ValueError):
            self.op.submit("dup", {"value": 10})                   # 같은 키 다른 입력 = 충돌
        self.assertEqual(self.gh.tick(), "applied")
        key, payload = self.payloads[job]
        idem = r.idem_key(KIND, key, payload)
        self.assertEqual(self.sink.apply(idem, job, 99, "a1", 18), "duplicate")   # 다른 실행기가 같은 키로 와도
        self.assertEqual(len(self.sink.effects()), 1)

    def test_idem_key_binds_full_input(self):
        a = r.idem_key(KIND, "k", {"value": 1})
        self.assertNotEqual(a, r.idem_key(KIND, "k", {"value": 2}))
        self.assertNotEqual(a, r.idem_key("other", "k", {"value": 1}))


class FencingAndClock(Rig):
    def test_late_write_after_lease_expiry_is_fenced(self):
        job = self.submit("slow", 11)
        status, old = self.gh.take()                     # 옛 GitHub 회차가 집고 멈춤
        self.clocks.tick(31_000)
        self.assertEqual(self.cut.reconcile(), 1)        # 임대 만료 회수
        self.clocks.tick(2_000)
        gh2 = self.runner("github")                       # 새 회차
        status, new = gh2.take()
        self.assertEqual(new[2], old[2] + 1)              # 세대(토큰) 증가
        key, payload = self.payloads[job]
        idem = r.idem_key(KIND, key, payload)
        self.assertEqual(self.sink.apply(idem, job, old[2], "github", 22), "stale")   # 늦은 옛 세대 쓰기 거부
        self.assertEqual(self.gh.effect(old), "lease lost")                           # 대기열도 거부
        self.assertEqual(gh2.effect(new), "applied")
        self.assertEqual(len(self.sink.effects()), 1)

    def test_clock_skew_halts_everyone(self):
        self.submit("skew", 1)
        self.op.clock_status()
        skewed = self.runner("github", View(self.clocks, -60_000))   # 이 연결만 벽시계 1분 늦음
        self.assertEqual(skewed.tick(), "nothing taken")
        self.assertIsNotNone(self.op.clock_status()["halted"])
        self.assertEqual(self.gh.tick(), "nothing taken")             # 정상 시계 쪽도 멈춤 (사람 재개 전)
        self.assertEqual(self.sink.effects(), [])

    def test_skewed_runner_cannot_win_with_a_stale_token(self):
        """시계가 늦은 실행기가 '아직 내 임대'라고 믿어도 기록소는 시간이 아니라 세대 번호만 본다."""
        job = self.submit("s", 3)
        self.sink.fence(job, 5)
        self.assertEqual(self.sink.apply("x", job, 4, "github", 6), "stale")
        self.assertEqual(self.sink.apply("x", job, 5, "github", 6), "applied")


class KnownGap(Rig):
    def test_plain_queue_bypasses_owner_check(self):
        """알려진 갭(현재 사실 고정): 같은 DB 를 부모 Queue 로 열면 주인 표 검사 없이 집힌다 → 호스트 분리(C2 keys)가 필요."""
        self.submit("gap", 1)
        self.cut.stop()
        plain = Queue(self.qdir, clock=self.clocks.wall_fn, monotonic=self.clocks.mono_fn, boot=self.clocks.boot_fn)
        self.addCleanup(plain.close)
        session = plain.register("a1")
        self.assertIsNotNone(plain.claim(session))
        # 그래도 효과는 기록소가 아니라 실행기 코드가 내므로, 실행기 effect() 의 직전 재검증이 막는다.


if __name__ == "__main__":
    unittest.main()
