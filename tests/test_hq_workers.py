import concurrent.futures
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from hq_core import queue
from hq_core.queue import Queue


class WorkerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = tmp.name
        self.now = 100
        self.q = self.open()
        self.addCleanup(self.q.close)

    def open(self, **kwargs):
        return Queue(self.directory, clock=lambda: self.now, **kwargs)

    def test_concurrent_capacity_drain_and_session_identity(self):
        session = self.q.register("same", capacity=2)
        other = self.q.register("same")
        self.assertNotEqual(other, session)
        for i in range(6):
            self.q.submit(str(i), {"value":i})
        gate = threading.Barrier(4)
        def claim(_):
            q = self.open()
            try:
                gate.wait(timeout=5)
                return q.claim(session)
            finally:
                q.close()
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            claims = [item for item in pool.map(claim,range(4)) if item]
        self.assertEqual(len(claims),2)
        self.assertEqual(self.q.worker_status(session)["jobs"],sorted(item[0] for item in claims))
        self.assertTrue(self.q.drain(session))
        self.assertIsNone(self.q.claim(session))
        self.assertEqual(self.q.worker_status(session)["state"],"draining")
        for item in claims:
            self.assertTrue(self.q.act(item,"complete",0))
        self.assertEqual(self.q.worker_status(session)["state"],"stopped")
        self.assertFalse(self.q.heartbeat(session))
        self.assertEqual(self.q.run_synthetic(other,2),2)
        self.assertEqual(self.q.db.execute("SELECT count(*) FROM results").fetchone()[0],4)

    def test_stale_worker_fences_even_live_job_lease_after_reopen(self):
        self.q.submit("a",{"value":3},max_attempts=2)
        with self.assertRaises(ValueError):
            self.q.submit("a",{"value":3},max_attempts=3)
        worker = self.q.register("a")
        item = self.q.claim(worker)
        self.now += 29999
        self.assertTrue(self.q.act(item,"renew"))
        self.now += 1
        q = self.open()
        self.addCleanup(q.close)
        self.assertFalse(q.heartbeat(worker))
        self.assertFalse(q.act(item,"complete",6))
        self.assertEqual(q.recover(),1)
        self.assertEqual(q.worker_status(worker)["state"],"lost")
        self.now += 1000
        new = q.register("a")
        next_claim = q.claim(new)
        self.assertFalse(q.act(item,"renew"))
        self.assertTrue(q.act(next_claim,"retry"))
        self.assertEqual(q.db.execute("SELECT state FROM jobs").fetchone()[0],"failed")

    def test_busy_budget_at_begin_only(self):
        q = self.open(timeout=0,lock_retries=2)
        self.addCleanup(q.close)
        with self.q.transaction(), patch.object(queue.time,"sleep") as sleep:
            with self.assertRaisesRegex(sqlite3.OperationalError,"locked"):
                q.register("blocked")
            self.assertEqual(sleep.call_count,2)
        self.assertIsNotNone(q.register("released"))

    def test_cancel_pending_grant_and_approval_does_not_reset_budget(self):
        worker = self.q.register("worker")
        for key in ("cancel","resume"):
            job = self.q.submit(key,{"value":1},max_attempts=1)
            self.assertTrue(self.q.act(self.q.claim(worker),"block"))
            self.q.issue_approval(key,job,1,1000)
            if key == "cancel":
                self.assertTrue(self.q.cancel(job))
                self.assertFalse(self.q.resume(key,job,1))
            else:
                self.assertTrue(self.q.resume(key,job,1))
                claim = self.q.claim(worker)
                self.assertEqual(claim[2],2)
                self.assertTrue(self.q.act(claim,"retry"))
                self.assertEqual(self.q.db.execute("SELECT state FROM jobs WHERE id=?",(job,)).fetchone()[0],"failed")

    def test_v2_migration_failure_reopen(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"synthetic-queue.sqlite3"
            queue._publish_empty_queue(path)
            db = sqlite3.connect(path)
            for ddl in queue.TASK_SCHEMA:
                db.execute(ddl)
            db.execute("PRAGMA user_version=2")
            db.close()
            with patch.object(queue,"WORKER_SCHEMA",queue.WORKER_SCHEMA+("INVALID SQL",)):
                with self.assertRaises(sqlite3.DatabaseError):
                    Queue(tmp)
            db = sqlite3.connect(path)
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0],2)
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='workers'").fetchone())
            db.close()
            q = Queue(tmp)
            try:
                self.assertIsNotNone(q.register("migrated"))
            finally:
                q.close()
