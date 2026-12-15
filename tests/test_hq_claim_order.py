"""claim() picks the same job as the original full-sort query (synthetic, no network)."""
import json
import random
import tempfile
import unittest

from hq_core import queue
from hq_core.queue import Queue

OLD = """SELECT j.* FROM jobs j LEFT JOIN task_options o ON o.job=j.id
 WHERE j.state IN ('queued','retry_wait') AND j.due<=? AND NOT EXISTS
 (SELECT 1 FROM dependencies d JOIN jobs p ON p.id=d.parent WHERE d.job=j.id AND p.state!='succeeded')
 AND j.id NOT IN (SELECT value FROM json_each(?)) AND 1
 ORDER BY j.due-coalesce(o.priority,0)*1000,j.id LIMIT 1"""


class ClaimOrderTests(unittest.TestCase):
    def check(self, spread, count, seed):
        rng = random.Random(seed)
        with tempfile.TemporaryDirectory() as directory:
            now = 1_000_000
            q = Queue(directory, clock=lambda: now)
            try:
                with q.transaction():
                    for i in range(count):
                        state = rng.choice(["queued", "queued", "retry_wait", "succeeded"])
                        q.db.execute("INSERT INTO jobs(request_key,payload,state,due) VALUES(?,?,?,?)",
                                     ("k%d" % i, '{"value":1}', state, now - rng.randint(0, spread)))
                        q.db.execute("INSERT INTO task_options(job,priority) VALUES(?,?)", (i + 1, rng.randint(0, 9)))
                skipped = []
                for _ in range(40):
                    expected = q.db.execute(OLD, (now, json.dumps(skipped))).fetchone()
                    got = q._best_ready(now, skipped)
                    self.assertEqual(expected and expected["id"], got and got["id"])
                    if expected is None:
                        break
                    skipped.append(expected["id"])
            finally:
                q.close()

    def test_same_winner_across_due_distributions(self):
        for spread in (0, 50, 3000, 9000, 9001, 20000, 500000):
            for seed in range(3):
                with self.subTest(spread=spread, seed=seed):
                    self.check(spread, 60 + seed * 90, seed)

    def test_burst_larger_than_scan_cap_falls_back_to_full_sort(self):
        self.check(10, queue.SCAN_CAP * 3, 11)


if __name__ == "__main__":
    unittest.main()
