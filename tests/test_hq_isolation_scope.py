"""자동 부서 격리 범위 (Phase 8 검토 12-07): 귀책 증거 비교 가능성(G-P5-EVIDENCE)이 실제로 검증되기 전엔 자동 격리가
새 작업만 막는다(제한). 기다리는 작업 회수·실행 중 임대 종료는 'full' = 기능 활성화 ISOLATION(승인 관문 G-P5-ISOLATE)."""
import unittest
from unittest import mock

from hq_core.connect import FAULT_LIMIT, Hub
from hq_core.router import Router

import test_hq_connect as tc
from test_hq_connect import HubBase, MEDIA


class IsolationScope(HubBase):
    fail_jobs = tc.FailureIsolation.fail_jobs

    def park_waiting_job(self):
        job = self.req_unit("media", "waiting", MEDIA)[0]
        self.q.db.execute("UPDATE jobs SET due=due+? WHERE id=?", (10 ** 12, job))   # not claimable during the test
        return job

    def quarantine_media(self):
        self.prove_healthy()
        job = self.park_waiting_job()
        self.fail_jobs("media", MEDIA, FAULT_LIMIT)
        self.assertEqual(self.state("media"), "quarantined")
        return job

    def test_default_scope_is_limited(self):
        self.assertEqual(Hub.ISOLATION, "limited")

    def test_limited_quarantine_keeps_waiting_work(self):
        job = self.quarantine_media()
        self.assertEqual(self.job_state(job), "queued")                     # 회수 안 함
        self.assertRaisesRegex(PermissionError, "quarantined", self.req_unit, "media", "x", MEDIA)  # 새 작업은 막음
        auth = self.q.db.execute("SELECT state FROM authorizations WHERE job=?", (job,)).fetchone()[0]
        self.assertNotEqual(auth, "revoked")

    def test_full_quarantine_revokes_waiting_work(self):
        self.q.ISOLATION = "full"
        job = self.quarantine_media()
        self.assertEqual(self.job_state(job), "cancelled")

    def renew_allowed(self, job):
        # only the unit-scope part (Hub); route/executor checks of Router are covered by the Phase 3 tests
        row = self.q.db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
        with mock.patch.object(Router, "_act_allowed", lambda *a: True):
            return self.q._act_allowed("renew", row, self.q._now())

    def test_limited_lets_running_work_finish_full_does_not(self):
        job = self.quarantine_media()
        self.assertTrue(self.renew_allowed(job))
        self.q.ISOLATION = "full"
        self.assertFalse(self.renew_allowed(job))

if __name__ == "__main__":
    unittest.main()
