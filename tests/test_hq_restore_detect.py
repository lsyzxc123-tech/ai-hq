"""G-P2-RESTORE (합성): 큐가 옛 복사본으로 되돌려진 것을 DB 밖 기준점으로 스스로 알아채고 멈춘다.
기준점 = 큐 폴더 밖 파일(쓰기 위치 최대값). 복원본은 그보다 낮아 'restore' 로 정지, 승인된 재개 때만 기준점이 내려온다."""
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


class RestoreDetect(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.base = Path(t.name)
        self.qdir = self.base / "queue"
        self.qdir.mkdir()
        self.anchor = self.base / "outside" / "anchor.json"
        self.anchor.parent.mkdir()
        self.c = Clock()

    def open(self, anchor=True):
        q = Queue(self.qdir, clock=lambda: self.c.wall, monotonic=lambda: self.c.mono, boot=lambda: "b",
                  anchor=self.anchor if anchor else None)
        self.addCleanup(q.close)
        return q

    def work(self, q, n, w=None):
        w = w or q.register("w", capacity=4)
        for i in range(n):
            q.submit("k%d-%d" % (self.c.wall, i), {"value": i})
            self.c.tick(10)
        return w

    def snapshot(self, q, name="snap.sqlite3"):
        snap = self.base / name
        dst = sqlite3.connect(snap)
        q.db.backup(dst)
        dst.close()
        return snap

    def restore(self, q, snap):
        q.close()
        path = _queue_path(self.qdir)
        for suffix in ("", "-wal", "-shm"):
            Path(str(path) + suffix).unlink(missing_ok=True)
        shutil.copyfile(snap, path)

    def old_copy_restored(self):
        q = self.open()
        w = self.work(q, 2)
        snap = self.snapshot(q)
        self.work(q, 3, w)                      # 복사본 뒤에도 일이 있었음 (잃게 될 기록)
        self.restore(q, snap)
        return self.open()

    def test_restored_old_copy_halts_by_itself(self):
        r = self.old_copy_restored()
        st = r.clock_status()
        self.assertEqual(st["halted"], "restore")
        w = r.register("w2", capacity=2) if r.clock_status()["halted"] is None else "w"
        self.assertIsNone(r.claim(w))           # 정지 중 새 작업 안 받음

    def test_without_anchor_the_gap_stays_documented(self):
        q = self.open(anchor=False)
        w = self.work(q, 2)
        snap = self.snapshot(q)
        self.work(q, 3, w)
        self.restore(q, snap)
        self.assertIsNone(self.open(anchor=False).clock_status()["halted"])     # 기준점 없이는 못 알아챔(옛 동작 그대로)

    def test_normal_restart_is_not_halted_and_anchor_follows_writes(self):
        q = self.open()
        self.work(q, 3)
        q.close()
        r = self.open()
        self.assertIsNone(r.clock_status()["halted"])
        self.assertEqual(r._anchor_read(), r._anchor_position())

    def test_missing_or_damaged_anchor_fails_closed_and_adopt_is_explicit(self):
        q = self.open()
        self.work(q, 2)
        q.close()
        self.anchor.unlink()
        r = self.open()
        self.assertEqual(r.clock_status()["halted"], "anchor lost")             # 자동 재생성 없음
        self.assertFalse(self.anchor.exists())
        r.adopt_anchor("first-deploy")
        with self.assertRaises(ValueError):
            r.adopt_anchor("again")                                              # 있는 기준점은 덮어쓰지 않음
        r.close()
        self.anchor.write_text("{not json")
        self.assertEqual(self.open().clock_status()["halted"], "anchor lost")

    def test_halted_restore_never_moves_the_anchor_back_then_approved_resume_rebases(self):
        r = self.old_copy_restored()
        high = self.anchor.read_text()
        self.assertEqual(r.clock_status()["halted"], "restore")
        w = r.register("w2", capacity=2)                                          # 정지 중에도 쓰기는 가능한 작업(등록)
        self.work(r, 4, w)
        self.assertEqual(self.anchor.read_text(), high)                          # 낮은 DB 가 기준점을 못 내림
        for _ in range(int(CLOCK_STABLE_MS * 4 / 500)):
            r.clock_status()
            if r.resume_clock("approved-1"):
                break
            self.c.tick(500)
        self.assertIsNone(r.clock_status()["halted"])                             # 승인된 재개
        self.assertEqual(r._anchor_read(), r._anchor_position())                  # 기준점이 DB 위치로 다시 맞춰짐
        self.work(r, 1, w)
        r.close()
        self.assertIsNone(self.open().clock_status()["halted"])                   # 다시 시작해도 정지 안 함

    def test_adopt_is_refused_once_policy_is_enforced(self):
        q = self.open()
        self.work(q, 1)
        q.close()
        self.anchor.unlink()
        r = self.open()
        r._enforced = lambda: True                    # 정책 강제 뒤엔 서명 없는 경로로 기준점을 못 받아들임
        with self.assertRaises(PermissionError):
            r.adopt_anchor("x")
        self.assertFalse(self.anchor.exists())

    def test_anchor_inside_the_queue_directory_is_refused(self):
        with self.assertRaises(ValueError):
            Queue(self.qdir, clock=lambda: 1, monotonic=lambda: 1, boot=lambda: "b", anchor=self.qdir / "a.json")

    def test_anchor_needs_the_clock_guard(self):
        with self.assertRaises(ValueError):
            Queue(self.qdir, clock=lambda: 1, anchor=self.anchor)


    def test_copy_taken_while_halted_is_still_detected_and_never_lowers_the_anchor(self):
        q = self.open()
        w = self.work(q, 2)
        self.c.wall += 3_600_000                                                  # 시계 점프 → 다른 사유로 정지
        q.clock_status()
        self.assertEqual(q.clock_status()["halted"], "clock jump")
        snap = self.snapshot(q)                                                   # 정지 중에 뜬 복사본
        for _ in range(int(CLOCK_STABLE_MS * 4 / 500)):
            q.clock_status()
            if q.resume_clock("approved-1"):
                break
            self.c.tick(500)
        self.assertIsNone(q.clock_status()["halted"])
        self.work(q, 3, w)                                                        # 재개 뒤 일이 더 쌓임 → 기준점이 올라감
        high = self._pos(q)
        self.restore(q, snap)
        r = self.open()
        self.assertEqual(r.clock_status()["halted"], "restore")                   # 사유가 restore 로 덮임
        self.assertEqual(r._anchor_read(), high)                                  # 기준점은 그대로
        for _ in range(int(CLOCK_STABLE_MS * 4 / 500)):
            r.clock_status()
            if r.resume_clock("approved-3"):
                break
            self.c.tick(500)
        self.assertIsNone(r.clock_status()["halted"])

    def _pos(self, q):
        return q._anchor_read()


if __name__ == "__main__":
    unittest.main()
