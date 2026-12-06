"""#93 독립 검증에서 찾은 결함 3개의 회귀 시험 (Claude, 2026-12-06)."""
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from hq_core import queue
from hq_core.queue import Queue


@unittest.skipUnless(os.name == "nt" or os.uname().sysname == "Linux", "no-replace rename 지원 플랫폼만")
class NoReplacePublish(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def test_existing_target_is_never_replaced(self):
        target, source = self.dir / "t", self.dir / "s"
        target.write_bytes(b"published")
        source.write_bytes(b"late")
        with self.assertRaises(FileExistsError):
            queue._rename_noreplace(source, target)
        self.assertEqual(target.read_bytes(), b"published")
        self.assertTrue(source.exists())

    def test_missing_target_is_published(self):
        target, source = self.dir / "t", self.dir / "s"
        source.write_bytes(b"new")
        queue._rename_noreplace(source, target)
        self.assertEqual(target.read_bytes(), b"new")
        self.assertFalse(source.exists())

    def test_late_initializer_keeps_published_queue(self):
        path = self.dir / "synthetic-queue.sqlite3"
        queue._publish_empty_queue(path)
        db = sqlite3.connect(path)
        db.execute("INSERT INTO jobs(request_key,payload,state,due) VALUES('k','{\"value\":1}','queued',0)")
        db.commit()
        db.close()
        queue._publish_empty_queue(path)   # 경쟁에서 진 초기화: 덮으면 안 됨
        db = sqlite3.connect(path)
        self.assertEqual(db.execute("SELECT count(*) FROM jobs").fetchone()[0], 1)
        db.close()
        self.assertEqual([p.name for p in self.dir.iterdir() if p.name.startswith(".hq-init-")], [])


class QueueFixes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = tmp.name
        self.now = 100
        try:
            self.q = Queue(self.directory, clock=lambda: self.now)
        except ValueError as error:   # hq_core 는 Windows 로컬 고정 볼륨만 연다
            self.skipTest(f"지원 환경 아님: {error}")
        self.addCleanup(self.q.close)

    def test_unregistered_worker_cannot_claim(self):
        job = self.q.submit("a", {"value": 1})
        self.assertIsNone(self.q.claim("stranger"))
        session = self.q.register("w")
        self.assertEqual(self.q.claim(session)[0], job)

    def test_unregistered_opt_in_is_explicit_bool(self):
        with self.assertRaises(ValueError):
            Queue(self.directory, allow_unregistered=1)

    def _force(self, job, state):
        # 지금 API 로는 부모가 성공하지 않은 채 자식이 retry_wait·blocked 가 될 길이 없다.
        # 예전 자료·향후 기능에 대비한 방어 시험이라 상태를 직접 만든다.
        self.q.db.execute("UPDATE jobs SET state=?, attempt=1 WHERE id=?", (state, job))

    def test_failed_parent_ends_waiting_and_blocked_descendants(self):
        parent = self.q.submit("p", {"value": 1})
        waiting = self.q.submit("c1", {"value": 2}, depends_on=[parent])
        blocked = self.q.submit("c2", {"value": 3}, depends_on=[parent])
        grandchild = self.q.submit("g", {"value": 4}, depends_on=[waiting])
        self._force(waiting, "retry_wait")
        self._force(blocked, "blocked")
        session = self.q.register("w")
        self.assertTrue(self.q.act(self.q.claim(session), "fail"))
        states = {r["id"]: r["state"] for r in self.q.db.execute("SELECT id,state FROM jobs")}
        self.assertEqual(states[parent], "failed")
        self.assertEqual(states[waiting], "failed")
        self.assertEqual(states[blocked], "failed")
        self.assertEqual(states[grandchild], "failed")
        events = {(r["job"], r["previous"]) for r in self.q.db.execute(
            "SELECT * FROM events WHERE reason='dependency'")}
        self.assertIn((waiting, "retry_wait"), events)
        self.assertIn((blocked, "blocked"), events)

    def test_cancelled_parent_cancels_blocked_child(self):
        parent = self.q.submit("p", {"value": 1})
        child = self.q.submit("c", {"value": 2}, depends_on=[parent])
        self._force(child, "blocked")
        self.assertTrue(self.q.cancel(parent))
        state = self.q.db.execute("SELECT state FROM jobs WHERE id=?", (child,)).fetchone()[0]
        self.assertEqual(state, "cancelled")

    def test_running_and_finished_children_are_untouched(self):
        parent = self.q.submit("p", {"value": 1})
        done = self.q.submit("d", {"value": 2}, depends_on=[parent])
        self._force(done, "succeeded")
        session = self.q.register("w")
        self.assertTrue(self.q.act(self.q.claim(session), "fail"))
        state = self.q.db.execute("SELECT state FROM jobs WHERE id=?", (done,)).fetchone()[0]
        self.assertEqual(state, "succeeded")


if __name__ == "__main__":
    unittest.main()
