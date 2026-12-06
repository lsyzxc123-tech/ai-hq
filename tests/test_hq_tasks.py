import concurrent.futures
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from hq_core import queue
from hq_core.queue import Queue


class TaskManagement(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = 10
        self.q = self.open()
        self.addCleanup(self.q.close)

    def open(self):
        return Queue(self.tmp.name, clock=lambda: self.now, allow_unregistered=True)

    def job(self, key, priority=0):
        return self.q.submit(key, {"value": 1}, priority=priority)

    def race(self, left, right):
        gate = threading.Barrier(2)
        def run(fn):
            q = self.open()
            try:
                gate.wait(timeout=10)
                return fn(q)
            finally:
                q.close()
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            return list(pool.map(run, (left,right)))

    def test_approval_once_version_and_expiry(self):
        job = self.job("synthetic")
        token = self.q.claim("worker")
        self.assertTrue(self.q.act(token,"block"))
        self.q.issue_approval("request",job,1,11)
        with self.assertRaises(ValueError):
            self.q.resume("request",job,True)
        self.q.issue_approval("request",job,1,11)
        with self.assertRaises(ValueError):
            self.q.issue_approval("request",job,1,12)
        self.assertFalse(self.q.resume("request",job+1,1))
        self.assertFalse(self.q.resume("request",job,2))
        self.now = 11
        self.assertFalse(self.q.resume("request",job,1))
        self.q.issue_approval("current",job,1,20)
        apply = lambda q: q.resume("current",job,1)
        self.assertEqual(sorted(self.race(apply,apply)),[False,True])
        token = self.q.claim("worker")
        self.assertTrue(self.q.act(token,"block"))
        self.assertFalse(self.q.resume("current",job,1))
        self.assertEqual(self.q.db.execute("SELECT COUNT(*) FROM events WHERE reason='approved'").fetchone()[0],1)

    def test_dependencies_cycle_propagation_and_age(self):
        a,b,c = [self.job(k) for k in ("a","b","c")]
        self.q.add_dependency(c,b)
        self.q.add_dependency(b,a)
        with self.assertRaises(ValueError):
            self.q.add_dependency(a,c)
        self.assertEqual(self.q.claim("worker")[0],a)
        self.assertIsNone(self.q.claim("other"))
        with self.assertRaises(ValueError):
            self.q.add_dependency(a,b)
        self.assertTrue(self.q.act((a,"worker",1,1),"fail"))
        self.assertEqual([r[0] for r in self.q.db.execute("SELECT state FROM jobs")], ["failed"]*3)
        a,b = self.job("p"),self.job("q")
        self.q.add_dependency(b,a)
        self.assertTrue(self.q.cancel(a))
        self.assertEqual(self.q.db.execute("SELECT state FROM jobs WHERE id=?",(b,)).fetchone()[0],"cancelled")
        low,high = self.job("low"),self.job("high",9)
        self.assertEqual(self.q.claim("one")[0],high)
        self.now += 9001
        self.job("latest",9)
        self.assertEqual(self.q.claim("two")[0],low)

    def test_cancel_complete_race_and_recovery(self):
        job = self.job("race")
        token = self.q.claim("worker")
        cancel, done = self.race(lambda q:q.request_cancel(job), lambda q:q.act(token,"complete",2))
        self.assertNotEqual(cancel,done)
        self.assertEqual(self.q.db.execute("SELECT COUNT(*) FROM results").fetchone()[0],int(done))
        next_job = self.job("lost")
        lost = self.q.claim("lostworker")
        self.assertTrue(self.q.request_cancel(next_job))
        self.now += 30000
        other = self.open()
        try:
            self.assertEqual(other.recover(),1)
            self.assertFalse(other.act(lost,"complete",2))
            self.assertIsNone(other.claim("new"))
            self.assertEqual(other.db.execute("SELECT state FROM jobs WHERE id=?",(next_job,)).fetchone()[0],"cancelled")
        finally:
            other.close()

    def test_atomic_dependency_submission(self):
        parent = self.job("parent")
        self.q.claim("held")
        submit = lambda q: q.submit("child", {"value":1}, depends_on=[parent])
        child, claim = self.race(submit,lambda q:q.claim("other"))
        self.assertIsNone(claim)
        self.assertEqual(submit(self.q),child)
        self.assertIsNone(self.q.claim("other"))
        with self.assertRaises(ValueError):
            self.job("child")

    def test_migration_atomicity(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "synthetic-queue.sqlite3"
            queue._publish_empty_queue(path)
            db = sqlite3.connect(path)
            db.execute("INSERT INTO jobs(request_key,payload,state,due) VALUES('legacy',?, 'queued',0)", ('{"value":1}',))
            db.commit()
            db.close()
            with patch.object(queue,"TASK_SCHEMA",queue.TASK_SCHEMA + ("INVALID SQL",)):
                with self.assertRaises(sqlite3.DatabaseError):
                    Queue(tmp, allow_unregistered=True)
            db = sqlite3.connect(path)
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0],1)
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='task_options'").fetchone())
            db.close()
            q = Queue(tmp, allow_unregistered=True)
            try:
                self.assertEqual(q.submit("legacy",{"value":1}),1)
                self.assertEqual(q.claim("new")[0],1)
            finally:
                q.close()
