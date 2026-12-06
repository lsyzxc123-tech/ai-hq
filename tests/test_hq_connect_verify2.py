"""Phase 5 독립 검증 2차 (12-07). F1~F5 = 고친 결함의 회귀 시험, F6 = 남은 설계 한계(관문 G-P5-BLAME, 기대 실패)."""
import unittest

from hq_core.connect import FAULT_LIMIT, Hub, links_digest, plan_links
from hq_core.router import COOLDOWN_MS, Router
from hq_core.policy import sign

from test_hq_connect import HubBase, MEDIA, LEAD, report
from test_hq_router import AI, OWNER, PERIOD, task


class Round1FixesHold(HubBase):
    """Regression checks for round-1 fixes (expected to PASS)."""

    def test_paused_backlog_does_not_starve(self):
        for i in range(70):
            self.req_unit("media", f"m{i}", MEDIA)
        self.link([{"id": "media", "status": "paused"}], version="v2")
        job, _ = self.req_unit("securities", "s1", AI)
        self.assertEqual(self.q.claim(self.w)[0], job)

    def test_disconnect_relist_lands_in_quarantine(self):
        for i in range(FAULT_LIMIT):
            self.req_unit("media", f"f{i}", MEDIA)
            self.q.act(self.q.claim(self.w), "fail", cost=0)
        self.link([{"id": "media", "status": "archived"}], version="v2")
        self.link([{"id": "media", "status": "active"}], version="v3")
        self.assertEqual(self.state("media"), "quarantined")

    def test_running_retry_after_disconnect_is_drained(self):
        j, _ = self.req_unit("media", "k", MEDIA)
        c = self.q.claim(self.w)
        self.link([{"id": "media", "status": "archived"}], version="v2")
        self.q.act(c, "retry", cost=0)
        self.assertEqual(self.job_state(j), "cancelled")
        self.assertTrue(self.q.verify_audit())

    def test_quarantined_cannot_report_and_bad_inputs(self):
        self.assertTrue(__import__("hq_core.connect").connect.validate_report(report(at=2 ** 63)))
        self.assertTrue(__import__("hq_core.connect").connect.validate_report(report(evidence=["ai-hq#1\n"])))
        self.assertRaises(Exception, self.admin, "reconnect", unit="media", registry_version="x" * 65)
        for i in range(FAULT_LIMIT):
            self.req_unit("media", f"q{i}", MEDIA)
            self.q.act(self.q.claim(self.w), "fail", cost=0)
        self.assertEqual(self.state("media"), "quarantined")
        self.assertRaisesRegex(PermissionError, "quarantined", self.send, report("media", "rq"), MEDIA)


class Round2Findings(HubBase):
    def test_F1_drain_cancels_dependent_job_twice(self):
        """_drain fetches rows once; the cascade in _release already cancelled the child, then the loop
        releases the stale child row again -> a second queued->cancelled event (double cancel)."""
        a, _ = self.req_unit("media", "a", MEDIA)
        n = self.nonce()
        args = Router.route_args("b", {"value": 1}, "media", "research", task(), 1_000, True, depends_on=[a])
        b, _ = self.q.request_model("b", {"value": 1}, requester=MEDIA, unit="media", action="research", task=task(),
                                    max_cost=1_000, nonce=n, signature=sign(self.keys[MEDIA], "route", args, n,
                                                                            self.q.instance), allow_paid=True,
                                    depends_on=[a])
        self.link([{"id": "media", "status": "archived"}], version="v2")
        ev = self.q.db.execute("SELECT count(*) FROM events WHERE job=? AND state='cancelled'", (b,)).fetchone()[0]
        self.assertEqual(ev, 1)

    def test_F2_cross_unit_dependency_breaks_isolation(self):
        """Quarantining/disconnecting media cancels securities' dependent job silently (authorization left
        'authorized', no audit) -> other unit is not untouched."""
        a, _ = self.req_unit("media", "a", MEDIA)
        n = self.nonce()
        args = Router.route_args("s", {"value": 1}, "securities", "research", task(), 1_000, True, depends_on=[a])
        with self.assertRaisesRegex(PermissionError, "another unit"):
          self.q.request_model("s", {"value": 1}, requester=AI, unit="securities", action="research",
                                    task=task(), max_cost=1_000, nonce=n,
                                    signature=sign(self.keys[AI], "route", args, n, self.q.instance),
                                    allow_paid=True, depends_on=[a])
        self.assertTrue(self.q.verify_audit())

    def test_F3_reconnect_ignores_registry_pause(self):
        """Unit paused in registry, then quarantined (running job failures); reconnect -> connected although
        the registry says paused; it can take new work until the next plan."""
        js = [self.req_unit("media", f"p{i}", MEDIA)[0] for i in range(FAULT_LIMIT)]
        cs = [self.q.claim(self.w) for _ in js]
        self.link([{"id": "media", "status": "paused"}], version="v2")
        for c in cs:
            self.q.act(c, "fail", cost=0)
        self.assertEqual(self.state("media"), "quarantined")
        self.admin("reconnect", unit="media", registry_version="v2")
        self.assertEqual(self.state("media"), "paused")

    def test_F4_noop_plan_step_skips_retry_backoff(self):
        """HQ can include connected->connected steps (plan is not checked against plan_links/current
        'from'); each one resets due of the unit's retry_wait jobs to now."""
        j, _ = self.req_unit("media", "k", MEDIA)
        self.q.act(self.q.claim(self.w), "retry", cost=0)
        due = self.q.db.execute("SELECT due FROM jobs WHERE id=?", (j,)).fetchone()[0]
        for frm in ("bogus", "connected"):
            with self.assertRaises(ValueError):
                self.admin("link_plan", plan=[{"unit": "media", "to": "connected", "from": frm}],
                           registry_version="v9", base=links_digest(self.q.links()))
        self.assertEqual(self.q.db.execute("SELECT due FROM jobs WHERE id=?", (j,)).fetchone()[0], due)

    def test_F5_pause_with_running_job_freezes_unit_budget(self):
        """Pause refuses renew; a job running past one lease expires -> blocked -> reservation 'unknown'
        -> media budget frozen. Pausing should not force an HQ reconcile."""
        self.req_unit("media", "k", MEDIA)
        c = self.q.claim(self.w)
        self.link([{"id": "media", "status": "paused"}], version="v2")
        self.wait(20_000)
        self.assertTrue(self.q.act(c, "renew"))   # paused: no new work, but a running lease may finish
        self.wait(20_000)
        self.q.recover()
        frozen = self.q.db.execute("SELECT frozen FROM unit_budgets WHERE unit='media' AND frozen IS NOT NULL").fetchone()
        self.assertIsNone(frozen)

    @unittest.expectedFailure  # 운영 관문 G-P5-BLAME: 공용 자원 장애를 부서 장애와 구분하는 일은 실연결 전 설계
    def test_F6_shared_resource_failure_quarantines_every_unit(self):
        """Faults are charged to the unit even when the failing thing is the HQ resource/executor shared by
        all units: one broken resource quarantines all affiliates (inverse of isolation)."""
        for unit, who in (("media", MEDIA), ("securities", AI)):
            for i in range(FAULT_LIMIT):
                self.req_unit(unit, f"{unit}{i}", who)
                c = self.q.claim(self.w)
                self.assertIsNotNone(c)
                self.q.act(c, "fail", cost=0)
            self.wait(COOLDOWN_MS + 1_000)
        self.assertFalse(self.state("media") == "quarantined" and self.state("securities") == "quarantined")


if __name__ == "__main__":
    unittest.main()
