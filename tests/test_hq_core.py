import ast
import concurrent.futures

from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest

from hq_core.queue import Queue
from hq_core.synthetic import main


class QueueTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = tmp.name
        self.time = 1000
        self.q = self.connect()
        self.addCleanup(self.q.close)

    def connect(self):
        return Queue(self.directory, clock=lambda: self.time, allow_unregistered=True)

    def submit(self):
        return self.q.submit("key", {"value": 7})

    def race(self, callback):
        gate = threading.Barrier(2)
        def run(i):
            q = self.connect()
            try:
                gate.wait(timeout=5)
                return callback(q, i)
            finally:
                q.close()
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            return list(pool.map(run, range(2)))

    def test_races_and_history(self):
        ids = self.race(lambda q, i: q.submit("key", {"value": 7}))
        self.assertEqual(ids, [1, 1])
        claims = self.race(lambda q, i: q.claim(str(i)))
        self.assertEqual(claims.count(None), 1)
        claim = next(c for c in claims if c)
        self.assertEqual(sorted(self.race(lambda q, i: q.act(claim, "complete", 14))), [False, True])
        self.assertIsNone(self.q.claim("other"))
        self.assertEqual(self.q.db.execute("SELECT value FROM results").fetchone()[0], 14)
        history = self.q.db.execute("SELECT previous,state,generation FROM events ORDER BY id")
        self.assertEqual(list(map(tuple, history)), [(None,"queued",0),("queued","running",1),("running","succeeded",1)])

    def test_input(self):
        for key, payload in [("", {"value":0}), ("k",{}), ("k",{"value":True}), ("k",{"value":0,"url":"x"})]:
            with self.assertRaises(ValueError):
                self.q.submit(key,payload)
        self.assertEqual(self.submit(),self.submit())
        with self.assertRaises(ValueError):
            self.q.submit("key",{"value":8})

    def test_fence_clock_and_backoff(self):
        self.submit()
        claim = self.q.claim("worker")
        self.time += 29999
        self.assertTrue(self.q.act(claim,"renew"))
        self.time += 30000
        self.assertFalse(self.q.act(claim,"renew"))
        self.time -= 100
        other = self.connect()
        try:
            self.assertFalse(other.act(claim,"complete",14))
            self.assertEqual(other.recover(),1)
        finally:
            other.close()
        self.time += 1099
        self.assertIsNone(self.q.claim("worker"))
        self.time += 1
        second = self.q.claim("worker")
        self.assertFalse(self.q.act(claim,"renew"))
        self.assertFalse(self.q.act(claim,"complete",14))
        self.assertTrue(self.q.act(second,"retry"))
        self.time += 1999
        self.assertIsNone(self.q.claim("worker"))
        self.time += 1
        self.assertTrue(self.q.act(self.q.claim("worker"),"retry"))
        self.assertEqual(self.q.db.execute("SELECT state FROM jobs").fetchone()[0],"failed")
        self.assertIsNone(self.q.claim("worker"))

    def test_cancel_block_fail(self):
        self.assertTrue(self.q.cancel(self.submit()))
        for action, state in [("block","blocked"),("fail","failed")]:
            job = self.q.submit(action,{"value":2})
            claim = self.q.claim("worker")
            self.assertFalse(self.q.cancel(job))
            self.assertTrue(self.q.act(claim,action))
            self.assertEqual(self.q.db.execute("SELECT state FROM jobs WHERE id=?",(job,)).fetchone()[0],state)
        self.assertIsNone(self.q.claim("worker"))

    def test_contention_and_rollback(self):
        self.submit()
        other = self.connect()
        self.addCleanup(other.close)
        other.db.execute("PRAGMA busy_timeout=20")
        with self.q.transaction():
            with self.assertRaisesRegex(sqlite3.OperationalError,"locked"):
                other.claim("worker")
        claim = other.claim("worker")
        other.db.execute("""CREATE TEMP TRIGGER stop BEFORE INSERT ON events BEGIN
                          SELECT RAISE(ABORT,'injected'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            other.act(claim,"complete",14)
        self.assertEqual(other.db.execute("SELECT count(*) FROM results").fetchone()[0],0)
        self.assertEqual(other.db.execute("SELECT state FROM jobs").fetchone()[0],"running")

    def test_process_crash(self):
        for mode in ("before","after"):
            job = self.q.submit(mode,{"value":7})
            code = """
import os,sys
from hq_core.queue import Queue
q = Queue(sys.argv[1],clock=lambda:int(sys.argv[3]), allow_unregistered=True)
claim = q.claim("child")
assert claim is not None
if sys.argv[2]=="before":
    q.db.create_function("crash",0,lambda:os._exit(73))
    q.db.execute("CREATE TEMP TRIGGER crash_event BEFORE INSERT ON events BEGIN SELECT crash(); END")
assert q.act(claim,"complete",14)
os._exit(73)
"""
            child = subprocess.run([sys.executable,"-c",code,self.directory,mode,str(self.time)],timeout=10)
            self.assertEqual(child.returncode,73)
            result = self.q.db.execute("SELECT value FROM results WHERE job=?",(job,)).fetchone()
            if mode=="before":
                self.assertIsNone(result)
                self.time += 30000
                self.assertEqual(self.q.recover(),1)
                self.time += 1000
                self.assertTrue(self.q.act(self.q.claim("recovery"),"complete",14))
            else:
                self.assertEqual(result[0],14)
                self.assertIsNone(self.q.claim("recovery"))

    def test_isolated_demo(self):
        root = Path(__file__).resolve().parents[1]
        allowed = {"ctypes","os","json","re","sqlite3","time","contextlib","pathlib","tempfile","queue",
                   "hashlib","hmac",  # Phase 2 서명·감사 사슬 (표준 라이브러리, 네트워크 없음)
                   "policy",  # Phase 3 라우터가 Phase 2 통제를 이어받음 (내부 모듈)
                   "router", "connect", "memory", "memory_index", "finance", "signed_log", "copy", "sys", "fcntl", "msvcrt", "math",  # 파일 잠금(표준 라이브러리) # memory_index 가 memory 의 비밀 필터를 재사용 (내부 모듈)
                     # Phase 5 Hub·Phase 6 재무가 보고 계약을 씀 가 Phase 3·4 라우터를 이어받음 (내부 모듈)
                   "posixpath","unicodedata","collections","datetime","types"}  # 자율 루프 agenda.py (순수 함수, 표준 라이브러리, 네트워크 없음)
        for path in (root/"hq_core").glob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf8"))):
                if isinstance(node,ast.Import):
                    self.assertTrue(all(n.name in allowed for n in node.names))
                elif isinstance(node,ast.ImportFrom):
                    self.assertIn(node.module,allowed)
        main()
