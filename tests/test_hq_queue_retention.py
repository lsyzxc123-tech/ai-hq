"""Worker row cleanup and the read-only retention report (synthetic)."""
import tempfile
import unittest

from hq_core.queue import Queue, WORKER_TTL

DAY = 86_400_000


class RetentionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.now = [10 * DAY]
        self.q = Queue(tmp.name, clock=lambda: self.now[0])
        self.addCleanup(self.q.close)

    def test_purge_removes_only_old_stopped_or_lost_workers(self):
        stopped = self.q.register("a")
        self.q.drain(stopped)
        lost = self.q.register("b")
        busy = self.q.register("c")
        self.q.submit("j", {"value": 1})
        self.assertIsNotNone(self.q.claim(busy))
        self.now[0] += 2 * DAY
        live = self.q.register("d")
        self.q.recover()  # marks b and c lost; c's job is released
        self.assertEqual(self.q.purge_workers(DAY), 3)
        left = [r[0] for r in self.q.db.execute("SELECT session FROM workers")]
        self.assertEqual(left, [live])

    def test_purge_keeps_a_worker_that_still_owns_a_running_job(self):
        s = self.q.register("a", capacity=2)
        self.q.submit("j", {"value": 1})
        self.assertIsNotNone(self.q.claim(s))
        self.q.db.execute("UPDATE workers SET state='lost',heartbeat=1 WHERE session=?", (s,))  # inconsistent on purpose
        self.assertEqual(self.q.purge_workers(DAY), 0)

    def test_purge_rejects_a_retention_shorter_than_the_ttl(self):
        with self.assertRaises(ValueError):
            self.q.purge_workers(WORKER_TTL - 1)

    def test_retention_report_counts_and_deletes_nothing(self):
        s = self.q.register("a")
        parent = self.q.submit("p", {"value": 1})
        self.q.submit("c", {"value": 1}, depends_on=[parent])
        self.q.run_synthetic(s, limit=2)
        self.now[0] += 40 * DAY
        before = self.q.retention_report(30 * DAY)
        self.assertEqual(before["jobs_total"], 2)
        self.assertEqual(before["finished_older_than_retention"], 2)
        self.assertEqual(self.q.retention_report(30 * DAY), before)
        self.assertEqual(self.q.db.execute("SELECT count(*) FROM jobs").fetchone()[0], 2)

    def test_report_does_not_count_a_finished_parent_of_a_waiting_child(self):
        parent = self.q.submit("p", {"value": 1})
        self.q.submit("c", {"value": 1}, depends_on=[parent])
        s = self.q.register("a")
        self.q.run_synthetic(s, limit=1)  # parent succeeds, child stays queued
        self.now[0] += 40 * DAY
        self.assertEqual(self.q.retention_report(30 * DAY)["finished_older_than_retention"], 0)


if __name__ == "__main__":
    unittest.main()
