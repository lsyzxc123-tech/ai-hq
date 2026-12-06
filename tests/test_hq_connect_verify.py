"""Phase 5 Hub 독립 검증 1차 (12-07) 재현 시험. test_fixed_* = 찾은 결함 7개의 회귀 시험, 나머지 = 지켜진 성질."""
import unittest

from hq_core.connect import FAULT_LIMIT, Hub, links_digest, plan_links, unit_key, validate_report
from hq_core.policy import sign

from test_hq_connect import HubBase, MEDIA, LEAD, report
from test_hq_router import AI, OWNER


class Verify(HubBase):
    def test_fixed_paused_unit_with_64_jobs_starves_other_units(self):
        for i in range(64):
            self.req_unit("media", f"m{i}", MEDIA)
        self.link([{"id": "media", "status": "paused"}], version="v2")
        sec, _ = self.req_unit("securities", "s0", AI)
        c = self.q.claim(self.w)
        self.assertIsNotNone(c, "securities job starved by 64 deferred paused-unit jobs")
        self.assertEqual(c[0], sec)

    def test_fixed_quarantined_unit_can_still_report(self):
        for i in range(FAULT_LIMIT):
            with self.assertRaises(PermissionError):
                self.send(report(run_id=f"b{i}", state="??"))
        self.assertEqual(self.state("securities"), "quarantined")
        with self.assertRaises(PermissionError):
            self.send(report(run_id="after"))

    def test_fixed_two_plans_lift_quarantine_without_reconnect(self):
        for i in range(FAULT_LIMIT):
            with self.assertRaises(PermissionError):
                self.send(report(run_id=f"b{i}", state="??"))
        self.assertEqual(self.state("securities"), "quarantined")
        self.link([{"id": "securities", "status": "archived"}], version="v2")
        self.link([{"id": "securities", "status": "active"}], version="v3")
        self.assertNotEqual(self.state("securities"), "connected", "quarantine lifted by registry plans")

    def test_fixed_running_job_retry_after_disconnect_left_waiting(self):
        j, _ = self.req_unit("media", "k1", MEDIA)
        c = self.q.claim(self.w)
        self.link([{"id": "media", "status": "archived"}], version="v2")
        self.assertTrue(self.q.act(c, "retry", cost=0))
        self.assertNotIn(self.job_state(j), ("retry_wait", "queued", "blocked"), "disconnected unit kept waiting work")

    def test_fixed_report_at_overflow_uncaught(self):
        try:
            self.send(report(at=2 ** 70))
        except PermissionError:
            return
        except OverflowError:
            self.fail("OverflowError escapes report(): no audit, no clean refusal")

    def test_fixed_evidence_trailing_newline_accepted(self):
        self.assertTrue(validate_report(report(evidence=["ai-hq#1\n"])))

    def test_fixed_reconnect_registry_version_unvalidated(self):
        for i in range(FAULT_LIMIT):
            with self.assertRaises(PermissionError):
                self.send(report(run_id=f"b{i}", state="??"))
        with self.assertRaises((ValueError, PermissionError)):
            self.admin("reconnect", unit="securities", registry_version="x" * 100_000)

    # ---- properties that hold (regression guards) ----
    def test_unit_key_injective_and_reserved(self):
        self.assertNotEqual(unit_key("a.b"), unit_key("a-b"))
        for bad in ("A", "_x", "a_b", "", "a" * 65, "a'b", None):
            self.assertRaises(ValueError, unit_key, bad)
        self.assertRaises(ValueError, plan_links, [{"id": "a.b", "status": "active"}, {"id": "a.b", "status": "x"}], {})

    def test_sql_injection_unit_names_rejected(self):
        base = links_digest(self.q.links())
        for u in ("x' OR 1=1--", "hq", "_all"):
            with self.assertRaises(ValueError):
                self.admin("link_plan", plan=[{"unit": u, "to": "connected", "from": None}],
                           registry_version="v2", base=base)

    def test_ai_principal_cannot_link(self):
        plan = plan_links([{"id": "media", "status": "paused"}], self.q.links())
        with self.assertRaises(PermissionError):
            self.admin("link_plan", signer=AI, plan=plan, registry_version="v2", base=links_digest(self.q.links()))

    def test_cross_unit_report_faults_nobody_and_audit_ok(self):
        for i in range(5):
            with self.assertRaises(PermissionError):
                self.send(report("media", run_id=f"x{i}"), signer=AI)
        self.assertEqual(self.state("securities"), "connected")
        self.assertTrue(self.q.verify_audit())

    def test_plain_controller_refused_on_hub_db(self):
        from hq_core.policy import Controller
        from hq_core.queue import Queue
        c = Controller(self.dir, keys=self.keys, owner=OWNER, clock=lambda: self.c.wall,
                       monotonic=lambda: self.c.mono, boot=lambda: "b")
        self.addCleanup(c.close)
        self.assertIsNone(c.claim(self.w))
        q = Queue(self.dir, clock=lambda: self.c.wall, monotonic=lambda: self.c.mono, boot=lambda: "b")
        self.addCleanup(q.close)
        self.assertIsNone(q.claim(self.w))
        self.assertEqual(q.recover(), 0)


if __name__ == "__main__":
    unittest.main()


class Migration(HubBase):
    def test_v7_to_v9(self):
        import sqlite3
        self.q.close()
        db = sqlite3.connect(self.dir + "/synthetic-queue.sqlite3", isolation_level=None)
        for t in ("unit_links", "unit_reports", "unit_faults", "unit_outcomes"):
            db.execute("DROP TABLE " + t)
        db.execute("PRAGMA user_version=7")
        db.close()
        self.q = self.open()
        self.assertEqual(self.q.db.execute("PRAGMA user_version").fetchone()[0], 9)
        self.assertEqual(self.q.links(), {})
        self.assertRaisesRegex(PermissionError, "no units connected", self.req_unit, "media", "z", MEDIA)
        self.assertTrue(self.q.verify_audit())
