import threading
import unittest

from hq_c4 import signedloop as sl
from hq_c4.toctou import Refused, guarded_run

K = b"k" * 32


class Env:
    def __init__(self, push=True, recheck=True, run_exc=None, finish_exc=None):
        self.log, self.claimed = [], set()
        self.push_v, self.recheck_v, self.run_exc, self.finish_exc = push, recheck, run_exc, finish_exc
        self.lock = threading.Lock()

    def claim(self, k):
        with self.lock:
            if k in self.claimed:
                raise Refused("claim 중복")
            self.claimed.add(k)

    def push(self):
        if isinstance(self.push_v, Exception):
            raise self.push_v
        return self.push_v

    def recheck(self):
        if isinstance(self.recheck_v, Exception):
            raise self.recheck_v
        return self.recheck_v

    def run(self):
        self.log.append("run")
        if self.run_exc:
            raise self.run_exc

    def finish(self, k, ok):
        if self.finish_exc:
            raise self.finish_exc
        self.log.append("finish")

    def go(self, k="k1"):
        return guarded_run(k, self.claim, self.push, self.recheck, self.run, self.finish, lambda x: x in self.claimed)


class Toctou(unittest.TestCase):
    def test_ok(self):
        e = Env(); self.assertEqual(e.go().state, "DONE"); self.assertEqual(e.log, ["run", "finish"])

    def test_push_rejected_no_run(self):
        e = Env(push=False); self.assertEqual(e.go().state, "NOT_STARTED"); self.assertEqual(e.log, [])

    def test_push_unknown_no_run_and_no_rerun(self):
        e = Env(push=OSError("net")); self.assertEqual(e.go().state, "NOT_STARTED"); self.assertEqual(e.log, [])
        with self.assertRaises(Refused): e.go()

    def test_recheck_blocks_expired_or_stopped(self):
        for v in (False, RuntimeError("조회 실패")):
            e = Env(recheck=v); self.assertEqual(e.go().state, "NOT_STARTED"); self.assertEqual(e.log, [])

    def test_unknown_result_blocks_rerun(self):
        e = Env(run_exc=TimeoutError()); self.assertEqual(e.go().state, "UNKNOWN")
        with self.assertRaises(Refused): e.go()
        self.assertEqual(e.log, ["run"])

    def test_record_failed_not_success(self):
        e = Env(finish_exc=OSError()); self.assertEqual(e.go().state, "RECORD_FAILED")

    def test_concurrent_same_key_runs_once(self):
        e = Env(); res = []
        def w():
            try: res.append(e.go().state)
            except Refused: res.append("REFUSED")
        ts = [threading.Thread(target=w) for _ in range(8)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(e.log.count("run"), 1); self.assertEqual(res.count("DONE"), 1)


def chain(n=3):
    rows = []
    for i in range(n): rows = sl.append(rows, K, 100 + i, f"round{i:02d}", {"x": i})
    return rows


class Sign(unittest.TestCase):
    def test_valid(self): self.assertTrue(sl.verify(chain(), K))

    def test_no_key_cannot_write(self):
        with self.assertRaises(sl.ChainError): sl.append([], b"", 1, "round01", {})

    def test_forged_row_rejected(self):
        rows = chain(); rows[1] = dict(rows[1], body={"x": "verified"})
        with self.assertRaises(sl.ChainError): sl.verify(rows, K)

    def test_forged_with_wrong_key(self):
        rows = chain(2); bad = sl.append(rows, b"z" * 32, 200, "round99", {})
        with self.assertRaises(sl.ChainError): sl.verify(bad, K)

    def test_past_time_and_bad_round(self):
        rows = chain()
        with self.assertRaises(sl.ChainError): sl.append(rows, K, 1, "round77", {})
        with self.assertRaises(sl.ChainError): sl.append(rows, K, 999, "../x", {})

    def test_delete_middle_row(self):
        rows = chain(); del rows[1]
        with self.assertRaises(sl.ChainError): sl.verify(rows, K)

    def test_restore_older_copy_caught_by_anchor(self):
        rows = chain(4); anchor = (4, sl.row_hash(rows[3]))
        self.assertTrue(sl.verify(rows, K, anchor))
        with self.assertRaises(sl.ChainError): sl.verify(rows[:3], K, anchor)
        alt = rows[:3] + sl.append(rows[:3], K, 500, "roundZZ", {"y": 1})[3:]
        with self.assertRaises(sl.ChainError): sl.verify(alt, K, anchor)


if __name__ == "__main__":
    unittest.main()
