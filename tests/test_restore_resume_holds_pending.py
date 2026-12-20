"""큐 복원 뒤 재개가 '백업 뒤 이미 끝난 일'을 다시 돌리지 않는다 (합성, 야간 06 → GPT r1 HOLD 반영).

복원본에는 백업 뒤 끝난 일의 요청 키·결과가 없어 그 일이 다시 queued 로 보인다. 재개(resume_clock)는 running 만
blocked 로 돌렸다 → queued 가 다시 실행됐다(외부 효과 중복).
수정: 복원 원인을 구조로 남긴다 — 기준점이 본 restore·anchor lost, 또는 복원 절차가 남긴 mark_restore(이미 'restart'
로 멈춘 뒤에도 기록됨). 마지막 재개 이후 그런 기록이 있으면 재개 때 대기 일을 전부 blocked 로 두고 승인으로만 푼다.
평범한 재부팅·시계 이상 재개는 그대로(가용성 유지).
"""
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from hq_core.queue import CLOCK_STABLE_MS, Queue, _queue_path


class Clock:
    def __init__(self):
        self.wall, self.mono = 1_800_000_000_000, 10_000

    def tick(self, ms):
        self.wall += ms
        self.mono += ms


class RestoreResumeHoldsPending(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.base = Path(t.name)
        self.qdir = self.base / "queue"
        self.qdir.mkdir()
        self.anchor = self.base / "outside" / "anchor.json"
        self.anchor.parent.mkdir()
        self.c = Clock()
        self.boot = "b"

    def open(self, anchor=True):
        q = Queue(self.qdir, clock=lambda: self.c.wall, monotonic=lambda: self.c.mono, boot=lambda: self.boot,
                  anchor=self.anchor if anchor else None)
        self.addCleanup(q.close)
        return q

    def resume(self, q, request):
        for _ in range(int(CLOCK_STABLE_MS * 4 / 500)):
            q.clock_status()
            if q.resume_clock(request):
                return True
            self.c.tick(500)
        return False

    def drain(self, q, w):
        ran = []
        while True:
            q.heartbeat(w)
            c = q.claim(w)
            if c is None:
                return ran
            q.act(c, "complete", 1)
            ran.append(c[0])

    def run_three_after_backup(self, anchor=True):
        """4건 넣고 백업 → 백업 뒤 3건 실행(외부 효과 있었다고 봄) → 옛 사본으로 되돌림."""
        q = self.open(anchor)
        w = q.register("w", capacity=4)
        jobs = [q.submit("k%d" % i, {"value": i}) for i in range(4)]
        snap = self.base / "snap.sqlite3"
        dst = sqlite3.connect(snap)
        q.db.backup(dst)
        dst.close()
        done = []
        for _ in range(3):
            c = q.claim(w)
            q.act(c, "complete", 1)
            done.append(c[0])
        q.close()
        path = _queue_path(self.qdir)
        for s in ("", "-wal", "-shm"):
            Path(str(path) + s).unlink(missing_ok=True)
        shutil.copyfile(snap, path)
        return jobs, done

    def assert_held_then_only_approved_runs(self, r, jobs, done):
        w2 = r.register("w2", capacity=4)
        self.assertEqual(self.drain(r, w2), [], "복원 뒤 재개만으로는 아무 일도 다시 돌지 않는다")
        states = {row[0]: row[1] for row in r.db.execute("SELECT id,state FROM jobs")}
        self.assertTrue(all(states[j] == "blocked" for j in jobs), states)
        self.assertEqual(r.db.execute("SELECT count(*) FROM events WHERE reason='restore reconcile'").fetchone()[0], 4)
        left = [j for j in jobs if j not in done]       # 사람이 바깥 기록을 대조해 아직 안 돈 일만 승인
        attempt = r.db.execute("SELECT attempt FROM jobs WHERE id=?", (left[0],)).fetchone()[0]
        r.issue_approval("ok-left", left[0], attempt, self.c.wall + 60_000)
        self.assertTrue(r.resume("ok-left", left[0], attempt))
        self.assertEqual(self.drain(r, w2), left)

    def test_anchor_detected_restore_holds_waiting_work(self):
        jobs, done = self.run_three_after_backup()
        r = self.open()
        self.assertEqual(r.clock_status()["halted"], "restore")
        self.assertTrue(self.resume(r, "approved-restore"))
        self.assert_held_then_only_approved_runs(r, jobs, done)

    def test_restore_to_new_host_without_anchor_seen_as_restart_is_held_once_marked(self):
        jobs, done = self.run_three_after_backup(anchor=False)
        self.boot = "new-host"
        r = self.open(anchor=False)
        self.assertEqual(r.clock_status()["halted"], "restart")          # 기준점 없음: restart 로만 보임
        self.assertFalse(r.halt_clock("restore"), "이미 멈춰 있으면 halt_clock 은 원인을 못 남긴다(옛 구멍)")
        self.assertTrue(r.mark_restore("new-host-copy"))                  # 런북: 워커 시작 전 복원 표시
        self.assertEqual(r.clock_status()["halted"], "restart")          # 정지 사유는 그대로, 원인은 기록에
        self.assertTrue(self.resume(r, "approved-new-host"))
        self.assert_held_then_only_approved_runs(r, jobs, done)

    def test_manual_restore_on_a_running_queue_halts_and_holds(self):
        jobs, done = self.run_three_after_backup(anchor=False)           # 같은 호스트·같은 부팅: 자동 감지 0
        r = self.open(anchor=False)
        self.assertIsNone(r.clock_status()["halted"])
        self.assertTrue(r.mark_restore("vm-snapshot"))
        self.assertEqual(r.clock_status()["halted"], "manual:restore")
        self.assertIsNone(r.claim(r.register("w0", capacity=1)), "표시 뒤 재개 전엔 아무것도 안 돈다")
        self.assertTrue(self.resume(r, "approved-snapshot"))
        self.assert_held_then_only_approved_runs(r, jobs, done)

    def test_restore_mark_survives_a_later_different_halt(self):
        jobs, done = self.run_three_after_backup()
        r = self.open()
        self.assertEqual(r.clock_status()["halted"], "restore")
        self.c.wall -= 3_600_000                                         # 복원 뒤 시계까지 역행
        r.clock_status()
        self.assertTrue(self.resume(r, "approved-mixed"))
        self.assert_held_then_only_approved_runs(r, jobs, done)

    def test_plain_restart_and_clock_anomaly_still_let_waiting_work_run(self):
        q = self.open(anchor=False)
        w = q.register("w", capacity=4)
        jobs = [q.submit("c%d" % i, {"value": i}) for i in range(3)]
        q.close()
        self.boot = "rebooted"                                            # 평범한 재부팅
        r = self.open(anchor=False)
        self.assertEqual(r.clock_status()["halted"], "restart")
        self.assertTrue(self.resume(r, "approved-reboot"))
        self.assertEqual(sorted(self.drain(r, r.register("w2", capacity=4))), jobs, "재부팅 재개는 대기 일을 막지 않는다")
        more = [r.submit("d%d" % i, {"value": i}) for i in range(2)]
        self.c.wall -= 3_600_000
        self.assertEqual(r.clock_status()["halted"], "clock jump")
        self.assertTrue(self.resume(r, "approved-clock"))
        self.assertEqual(sorted(self.drain(r, r.register("w3", capacity=4))), more)

    def test_a_restore_mark_is_consumed_by_the_resume_that_handled_it(self):
        jobs, done = self.run_three_after_backup()
        r = self.open()
        r.clock_status()
        self.assertTrue(self.resume(r, "approved-restore"))
        nxt = [r.submit("n%d" % i, {"value": i}) for i in range(2)]
        self.c.wall -= 3_600_000                                         # 다음 이상은 시계뿐
        self.assertEqual(r.clock_status()["halted"], "clock jump")
        self.assertTrue(self.resume(r, "approved-clock-later"))
        self.assertEqual(sorted(self.drain(r, r.register("w9", capacity=4))), nxt, "지난 복원 표시로 계속 막지 않는다")

    def test_mark_restore_needs_an_identifier(self):
        r = self.open(anchor=False)
        with self.assertRaises(ValueError):
            r.mark_restore("bad reason with spaces")
        self.assertIsNone(r.clock_status()["halted"], "거부된 표시는 아무것도 바꾸지 않는다")

if __name__ == "__main__":
    unittest.main()
