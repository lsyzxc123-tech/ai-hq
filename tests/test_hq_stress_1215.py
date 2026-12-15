"""Failure and load tolerance of the HQ task queue, synthetic data only (no network, no cost).

Covers: real multi-process load (no loss, no double completion), kill -9 of workers and of a
writer mid-transaction (state restores, no lost job), bounded retries (no endless loop), AI
failure and quota exhaustion handled by a worker loop, and a long simulated run.
Run: python -m unittest tests.test_hq_stress_1215
"""
import multiprocessing
import os
import random
import signal
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from hq_core.queue import Queue, WORKER_TTL


def file_clock(path):
    """A wall clock shared by several processes through one small file (deterministic time)."""
    return lambda: int(Path(path).read_text())


def set_clock(path, value):
    tmp = str(path) + ".tmp"
    Path(tmp).write_text(str(value))
    os.replace(tmp, path)


def drain_worker(directory, clockfile, label, out):
    q = Queue(directory, clock=file_clock(clockfile), timeout=30)
    try:
        session = q.register(label, capacity=1)
        done = 0
        while True:
            q.heartbeat(session)
            claim = q.claim(session)
            if claim is None:
                break
            if q.act(claim, "complete", claim[3] * 2):
                done += 1
        out.put((label, done))
    finally:
        q.close()


def hold_worker(directory, clockfile, label, ready):
    """Claim one job, tell the parent, then hang (the parent kills it with SIGKILL)."""
    q = Queue(directory, clock=file_clock(clockfile), timeout=30)
    session = q.register(label, capacity=1)
    claim = q.claim(session)
    ready.put((label, claim[0] if claim else None))
    time.sleep(600)


def churn_writer(directory, clockfile):
    """Submit, claim and complete forever, so a kill lands in some transaction."""
    q = Queue(directory, clock=file_clock(clockfile), timeout=30)
    session = q.register("churn", capacity=4)
    n = 0
    while True:
        q.heartbeat(session)
        q.submit("c%d" % n, {"value": n % 1000})
        claim = q.claim(session)
        if claim:
            q.act(claim, "complete", claim[3])
        n += 1


def invariants(test, q):
    """Facts that must hold in any state a crash can leave behind."""
    db = q.db
    test.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
    test.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
    results = db.execute("SELECT count(*) FROM results").fetchone()[0]
    succeeded = db.execute("SELECT count(*) FROM jobs WHERE state='succeeded'").fetchone()[0]
    test.assertEqual(results, succeeded, "a result exists exactly for each succeeded job")
    test.assertEqual(db.execute("""SELECT count(*) FROM results r JOIN jobs j ON j.id=r.job
                                   WHERE j.state!='succeeded'""").fetchone()[0], 0)
    # every attempt that was started has a 'claimed' event (nothing runs without a record)
    bad = db.execute("""SELECT j.id FROM jobs j WHERE j.attempt !=
        (SELECT count(*) FROM events e WHERE e.job=j.id AND e.reason='claimed')""").fetchall()
    test.assertEqual(bad, [], "attempt count matches claim events")
    test.assertEqual(db.execute("""SELECT count(*) FROM jobs WHERE state='running'
        AND worker NOT IN (SELECT session FROM workers)""").fetchone()[0], 0)


class LoadAndKillTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = tmp.name
        self.clockfile = os.path.join(tmp.name, "clock.txt")
        set_clock(self.clockfile, 1_000_000)
        self.ctx = multiprocessing.get_context("spawn")
        self.q = Queue(self.directory, clock=file_clock(self.clockfile), timeout=30)
        self.addCleanup(self.q.close)
        self.children = []
        self.addCleanup(self.reap)

    def reap(self):
        for p in self.children:  # a failed assertion must never leave a sleeping child behind
            if p.is_alive():
                p.kill()
            p.join(10)

    def spawn(self, **kwargs):
        p = self.ctx.Process(daemon=True, **kwargs)
        self.children.append(p)
        return p

    def test_multiprocess_load_completes_each_job_exactly_once(self):
        total = 400
        for i in range(total):
            self.q.submit("j%d" % i, {"value": i}, priority=i % 10)
        out = self.ctx.Queue()
        procs = [self.spawn(target=drain_worker, args=(self.directory, self.clockfile, "w%d" % n, out))
                 for n in range(6)]
        started = time.monotonic()
        for p in procs:
            p.start()
        for p in procs:
            p.join(120)
            self.assertEqual(p.exitcode, 0)
        elapsed = time.monotonic() - started
        counts = dict(out.get(timeout=5) for _ in procs)
        self.assertEqual(sum(counts.values()), total, "no loss, no double completion")
        self.assertEqual(self.q.db.execute("SELECT count(*) FROM jobs WHERE state='succeeded' AND attempt=1").fetchone()[0], total)
        invariants(self, self.q)
        self.assertLess(elapsed, 100)  # coarse guard against a livelock, not a performance claim

    @unittest.skipUnless(os.name == "posix", "SIGKILL semantics are POSIX; Windows has no equivalent signal")
    def test_sigkill_of_workers_midjob_loses_nothing(self):
        for i in range(8):
            self.q.submit("k%d" % i, {"value": i})
        ready = self.ctx.Queue()
        victims = [self.spawn(target=hold_worker, args=(self.directory, self.clockfile, "v%d" % n, ready))
                   for n in range(4)]
        for p in victims:
            p.start()
        held = dict(ready.get(timeout=60) for _ in victims)
        self.assertEqual(len(set(held.values())), 4, "four distinct jobs held")
        for p in victims:
            os.kill(p.pid, signal.SIGKILL)
            p.join(10)
        # nothing moved yet: the lease is still valid, the dead workers' jobs stay 'running'
        self.assertEqual(self.q.recover(), 0)
        set_clock(self.clockfile, 1_000_000 + WORKER_TTL + 1)
        self.assertEqual(self.q.recover(), 4, "dead workers' jobs are released after the lease")
        out = self.ctx.Queue()
        survivor = self.spawn(target=drain_worker, args=(self.directory, self.clockfile, "s", out))
        set_clock(self.clockfile, 1_000_000 + WORKER_TTL + 60_000)  # past retry back-off
        survivor.start()
        survivor.join(60)
        self.assertEqual(out.get(timeout=5)[1], 8)
        states = {r[0] for r in self.q.db.execute("SELECT state FROM jobs")}
        self.assertEqual(states, {"succeeded"})
        self.assertEqual(self.q.db.execute("SELECT max(attempt) FROM jobs").fetchone()[0], 2)
        invariants(self, self.q)

    @unittest.skipUnless(os.name == "posix", "SIGKILL semantics are POSIX; Windows has no equivalent signal")
    def test_sigkill_of_writer_in_transactions_leaves_consistent_state(self):
        rounds = 12
        rng = random.Random(1215)
        for n in range(rounds):
            p = self.spawn(target=churn_writer, args=(self.directory, self.clockfile))
            p.start()
            time.sleep(0.3 + rng.random() * 0.4)  # land the kill at a random point
            os.kill(p.pid, signal.SIGKILL)
            p.join(10)
            set_clock(self.clockfile, 1_000_000 + (n + 1) * 5000)
            q = Queue(self.directory, clock=file_clock(self.clockfile), timeout=30)
            try:
                invariants(self, q)
                q.recover()
            finally:
                q.close()
        self.assertGreater(self.q.db.execute("SELECT count(*) FROM jobs").fetchone()[0], 0)


class RetryBoundTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.now = [10_000]
        self.q = Queue(tmp.name, clock=lambda: self.now[0])
        self.addCleanup(self.q.close)
        self.session = self.q.register("w", capacity=4)

    def tick(self, ms):
        self.now[0] += ms
        self.q.heartbeat(self.session)

    def test_always_failing_job_stops_at_its_budget(self):
        job = self.q.submit("bad", {"value": 1}, max_attempts=5)
        attempts = 0
        for _ in range(300):
            claim = self.q.claim(self.session)
            if claim:
                attempts += 1
                self.assertTrue(self.q.act(claim, "retry"))
            self.tick(10_000)  # under the 30 s worker TTL; back-off is at most 8 s here
        self.assertEqual(attempts, 5)
        self.assertEqual(self.q.db.execute("SELECT state FROM jobs WHERE id=?", (job,)).fetchone()[0], "failed")

    def test_job_whose_worker_dies_every_time_stops_at_its_budget(self):
        self.q.submit("dies", {"value": 1})
        starts = 0
        for _ in range(60):
            claim = self.q.claim(self.session)
            if claim:
                starts += 1  # the worker dies here: no act()
            self.now[0] += WORKER_TTL + 1
            self.q.heartbeat(self.session)  # a fresh heartbeat for the (surviving) session
            self.q.recover()
            self.session = self.q.register("w", capacity=4)
        self.assertEqual(starts, 3, "default budget, lease expiry counts as an attempt")
        self.assertEqual(self.q.db.execute("SELECT state FROM jobs").fetchone()[0], "failed")

    def test_retry_back_off_doubles(self):
        self.q.submit("b", {"value": 1}, max_attempts=4)
        gaps, last = [], None
        for _ in range(500):
            claim = self.q.claim(self.session)
            if claim:
                if last is not None:
                    gaps.append(self.now[0] - last)
                last = self.now[0]
                self.q.act(claim, "retry")
            self.tick(250)
        self.assertEqual(len(gaps), 3)
        self.assertEqual(gaps[0] // 1000, 1)
        self.assertTrue(gaps[0] < gaps[1] < gaps[2])

    def test_failed_parent_fails_whole_dependent_chain_not_loop(self):
        parent = self.q.submit("p", {"value": 1}, max_attempts=1)
        child = self.q.submit("c", {"value": 1}, depends_on=[parent])
        grand = self.q.submit("g", {"value": 1}, depends_on=[child])
        self.q.act(self.q.claim(self.session), "fail")
        self.assertIsNone(self.q.claim(self.session))
        states = {r[0]: r[1] for r in self.q.db.execute("SELECT id,state FROM jobs")}
        self.assertEqual((states[child], states[grand]), ("failed", "failed"))


class QuotaExhausted(Exception):
    pass


def ai_worker_loop(q, session, ai, calls):
    """The shape every AI-calling worker must follow: transient failure retries (bounded),
    quota exhaustion blocks the job and stops the worker (no hammering of an empty quota)."""
    while q.heartbeat(session):
        claim = q.claim(session)
        if claim is None:
            return
        calls.append(claim[0])
        try:
            q.act(claim, "complete", ai(claim[3]))
        except QuotaExhausted:
            q.act(claim, "block")
            q.drain(session)
            return
        except Exception:
            q.act(claim, "retry")


class AiFailureTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.now = [10_000]
        self.q = Queue(tmp.name, clock=lambda: self.now[0])
        self.addCleanup(self.q.close)
        self.session = self.q.register("ai", capacity=1)

    def test_transient_ai_failures_are_retried_then_succeed(self):
        for i in range(20):
            self.q.submit("a%d" % i, {"value": i})
        seen = {}
        def flaky(value):
            seen[value] = seen.get(value, 0) + 1
            if seen[value] < 2 and value % 3 == 0:
                raise TimeoutError("synthetic")
            return value
        calls = []
        for _ in range(10):
            ai_worker_loop(self.q, self.session, flaky, calls)
            self.now[0] += 5000
            self.q.heartbeat(self.session)
        self.assertEqual(self.q.db.execute("SELECT count(*) FROM jobs WHERE state='succeeded'").fetchone()[0], 20)
        self.assertLessEqual(len(calls), 20 + 7)

    def test_quota_exhaustion_stops_calls_and_keeps_every_job(self):
        for i in range(30):
            self.q.submit("q%d" % i, {"value": i})
        budget = {"left": 10}
        def metered(value):
            if budget["left"] <= 0:
                raise QuotaExhausted()
            budget["left"] -= 1
            return value
        calls = []
        ai_worker_loop(self.q, self.session, metered, calls)
        self.assertEqual(len(calls), 11, "10 paid calls + exactly one refused call, then stop")
        states = {}
        for (state,) in self.q.db.execute("SELECT state FROM jobs"):
            states[state] = states.get(state, 0) + 1
        self.assertEqual(states, {"succeeded": 10, "blocked": 1, "queued": 19})
        self.assertEqual(sum(states.values()), 30, "nothing is lost")
        self.assertEqual(self.q.worker_status(self.session)["state"], "stopped")
        self.assertIsNone(self.q.claim(self.session), "a stopped worker cannot claim again")


class LongRunTests(unittest.TestCase):
    def test_simulated_day_with_random_worker_deaths_loses_no_job(self):
        rng = random.Random(7)
        with tempfile.TemporaryDirectory() as directory:
            now = [1_000_000]
            q = Queue(directory, clock=lambda: now[0])
            try:
                sessions = {}
                submitted = 0
                step = 15_000  # rounds must stay under the 30 s worker TTL or every worker looks dead
                steps = 24 * 3600 * 1000 // step  # one simulated day
                for r in range(steps):
                    now[0] += step
                    for _ in range(rng.randint(0, 3)):
                        q.submit("w%d" % submitted, {"value": submitted % 999})
                        submitted += 1
                    while len(sessions) < 3:
                        s = q.register("w", capacity=2)
                        sessions[s] = True
                    for s in list(sessions):
                        if rng.random() < 0.005:  # worker dies silently, mid-job if it holds one
                            claim = q.claim(s)
                            del sessions[s]
                            continue
                        q.heartbeat(s)
                        for _ in range(2):
                            claim = q.claim(s)
                            if claim and rng.random() < 0.01:
                                q.act(claim, "retry")
                            elif claim:
                                q.act(claim, "complete", claim[3])
                    q.recover()
                # let the tail drain: fresh workers, no more deaths
                for _ in range(200):
                    now[0] += 20_000
                    q.recover()
                    s = q.register("tail", capacity=8)
                    q.run_synthetic(s, limit=64)
                    q.drain(s)
                counts = dict(q.db.execute("SELECT state,count(*) FROM jobs GROUP BY state").fetchall())
                total = sum(counts.values())
                self.assertEqual(total, submitted, "every submitted job still exists")
                self.assertEqual(set(counts) - {"succeeded", "failed"}, set(), counts)
                self.assertGreater(counts.get("succeeded", 0), submitted * 0.97)
                invariants(self, q)
                events_per_job = q.db.execute("SELECT count(*) FROM events").fetchone()[0] / submitted
                self.assertLess(events_per_job, 6)  # history growth per job stays small and bounded
            finally:
                q.close()


if __name__ == "__main__":
    unittest.main()
