"""Process-level startup, lease and durability checks with synthetic data."""
import multiprocessing
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from hq_core.queue import Queue


def worker(directory, barrier, role, now, claim, output):
    barrier.wait(timeout=60)
    # 30 s like tests/test_hq_stress_1215.py: the default 2 s lock wait is a Linux-sized margin; Windows runners
    # (spawn start-up + slow fsync, 3 cold opens at once) have lost it 3 times in CI (12-13, 12-15, 12-22).
    q = Queue(directory, clock=lambda: now, allow_unregistered=True, timeout=30)
    try:
        if role.startswith("load"):
            shared = q.submit("same", {"value": 1})
            for n in range(12):
                q.submit(role + str(n), {"value": n})
            barrier.wait(timeout=60)
            completed = []
            for n in range(40):
                item = q.claim(role)
                if item is None:
                    break
                assert q.act(item, "complete", item[3])
                completed.append(item[0])
            output.put((shared, completed))
        elif role == "renew":
            output.put((role, q.act(claim, role)))
        elif role == "recover":
            output.put((role, q.recover()))
        elif role == "claim":
            output.put((role, q.claim("racer")))
        else:
            output.put((role, q.cancel(claim[0])))
    finally:
        q.close()


def crash_init(directory):
    connect = sqlite3.connect
    def hooked(*args, **kwargs):
        db = connect(*args, **kwargs)
        db.set_trace_callback(lambda sql: os._exit(79) if sql.startswith("CREATE TABLE events") else None)
        return db
    with patch("sqlite3.connect", hooked):
        Queue(directory, allow_unregistered=True)


class ProcessTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = tmp.name
        self.ctx = multiprocessing.get_context("spawn")

    def race(self, roles, now=100, claim=None):
        output = self.ctx.Queue()
        barrier = self.ctx.Barrier(len(roles))
        children = [self.ctx.Process(target=worker, args=(self.directory, barrier, role, now, claim, output))
                    for role in roles]
        try:
            for child in children:
                child.start()
            for child in children:
                child.join(90)
                self.assertEqual(child.exitcode, 0)
            return [output.get(timeout=2) for child in children]
        finally:
            for child in children:
                if child.is_alive():
                    child.kill()
                    child.join()
            output.close()

    def test_cold_open_and_competing_work(self):
        replies = self.race(["loadA","loadB","loadC"])
        self.assertEqual(len({shared for shared, _ in replies}), 1)
        completed = [job for _, jobs in replies for job in jobs]
        self.assertEqual(len(completed), 37)
        self.assertEqual(len(set(completed)), 37)
        q = Queue(self.directory, allow_unregistered=True)
        self.addCleanup(q.close)
        for table, count in [("results",37),("events",111)]:
            self.assertEqual(q.db.execute("SELECT count(*) FROM " + table).fetchone()[0], count)
        self.assertEqual(q.db.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_races_and_clock_jump(self):
        q = Queue(self.directory, clock=lambda: 100, allow_unregistered=True)
        job = q.submit("first", {"value": 1})
        old = q.claim("owner")
        q.close()
        reply = dict(self.race(["renew","recover","claim","cancel"], 30100, old))
        self.assertFalse(reply["renew"])
        self.assertEqual(reply["recover"], 1)
        self.assertIsNone(reply["claim"])
        q = Queue(self.directory, clock=lambda: 0, allow_unregistered=True)
        self.assertFalse(q.act(old,"complete",1))
        q.close()
        # Seed another pending job so claim and cancellation genuinely contend.
        q = Queue(self.directory, clock=lambda: 100000000, allow_unregistered=True)
        if not reply["cancel"]:
            self.assertTrue(q.cancel(job))
        new = q.submit("next", {"value": 2})
        q.close()
        reply = dict(self.race(["cancel","claim","recover"], 100000000, (new,)))
        self.assertNotEqual(reply["cancel"], bool(reply["claim"]))
        self.assertEqual(reply["recover"], 0)
        active = reply["claim"]
        if active is None:
            q = Queue(self.directory, clock=lambda: 100000000, allow_unregistered=True)
            q.submit("forward", {"value": 2})
            active = q.claim("racer")
            q.close()
        jump = dict(self.race(["renew","recover"], 200000000, active))
        self.assertEqual(jump, {"renew": False, "recover": 1})

    def test_initialization_crash(self):
        child = self.ctx.Process(target=crash_init, args=(self.directory,))
        child.start()
        child.join(15)
        self.assertEqual(child.exitcode,79)
        self.assertFalse((Path(self.directory)/"synthetic-queue.sqlite3").exists())
        q = Queue(self.directory, allow_unregistered=True)
        self.addCleanup(q.close)
        self.assertEqual(q.submit("ok",{"value":1}),1)

    def test_foreign_and_invalid_files(self):
        path = Path(self.directory)/"synthetic-queue.sqlite3"
        for data in [b"", b"not a sqlite database"]:
            path.write_bytes(data)
            with self.assertRaises((ValueError,sqlite3.DatabaseError)):
                Queue(self.directory, allow_unregistered=True)
            self.assertEqual(path.read_bytes(),data)
        path.unlink()
        for app, version in [(0,1),(1213280561,2),(1213280561,1)]:
            db = sqlite3.connect(path)
            db.execute("CREATE TABLE unrelated(x)")
            db.execute(f"PRAGMA application_id={app}")
            db.execute(f"PRAGMA user_version={version}")
            db.close()
            before = path.read_bytes()
            with self.assertRaises(ValueError):
                Queue(self.directory, allow_unregistered=True)
            self.assertEqual(path.read_bytes(),before)
            path.unlink()
