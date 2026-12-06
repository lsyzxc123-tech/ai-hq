"""Phase 5 전체 프로젝트 연결 시험 (합성): 명부 연결·접근·장애 격리·데이터 계약·중복 방지·연결 해제 (Claude, 2026-12-07)."""
import json
import sys
import unittest
from pathlib import Path

from hq_core.connect import FAULT_LIMIT, Hub, links_digest, plan_links, unit_key, validate_report
from hq_core.router import COOLDOWN_MS
from hq_core.console import Console, view_args
from hq_core.policy import sign
from hq_core.router import Router

from test_hq_router import AI, AI2, Base, EXEC, OWNER, PERIOD, task

MEDIA, MEDIA_KEY = "media-ai", b"m" * 32
LEAD, LEAD_KEY = "sec-lead", b"l" * 32


def report(unit="securities", run_id="r1", **over):
    body = {"contract": "hq.report.v1", "unit": unit, "run_id": run_id, "at": 1, "state": "정상",
            "done": "한 일", "todo": "남은 일", "blocked": "없음", "cost_usd": 0.5, "evidence": ["ai-hq#1"]}
    body.update(over)
    return body


class HubBase(Base):
    def open(self):
        q = Hub(self.dir, keys=self.keys, owner=OWNER, clock=lambda: self.c.wall, monotonic=lambda: self.c.mono,
                boot=lambda: "b")
        self.addCleanup(q.close)
        return q

    def setUp(self):
        super().setUp()
        for k, v in ((MEDIA, MEDIA_KEY), (LEAD, LEAD_KEY)):
            self.keys[k] = v
            self.q._keys[k] = v
        self.admin("principal", id=MEDIA, kind="ai", unit="media")
        self.admin("principal", id=LEAD, kind="human", unit="securities")
        self.admin("grant", principal=MEDIA, unit="media", action="research", max_cost=10_000)
        self.admin("budget", unit="media", period=PERIOD, cap=100_000)
        self.admin("data_floor", unit="media", action="research", sensitivity=0, risk=1)
        self.link([{"id": "securities", "status": "active"}, {"id": "media", "status": "active"}])

    def link(self, units, version="v1", signer=OWNER):
        plan = plan_links(units, self.q.links())
        self.admin("link_plan", signer=signer, plan=plan, registry_version=version, base=links_digest(self.q.links()))
        return plan

    def prove_healthy(self, key="healthy"):
        """Evidence that the shared resource and the executor work: a securities job succeeds on them.
        Without it a failure is UNKNOWN (G-P5-BLAME) and never counts against a unit."""
        self.req_unit("securities", key, AI)
        c = self.q.claim(self.w)
        self.assertIsNotNone(c)
        self.q.act(c, "complete", 1, cost=0, calls=2)

    def req_unit(self, unit, key, requester):
        n = self.nonce()
        args = Router.route_args(key, {"value": 1}, unit, "research", task(), 1_000, True)
        return self.q.request_model(key, {"value": 1}, requester=requester, unit=unit, action="research", task=task(),
                                    max_cost=1_000, nonce=n, signature=sign(self.keys[requester], "route", args, n,
                                                                            self.q.instance), allow_paid=True)

    def send(self, body, signer=AI):
        n = self.nonce()
        return self.q.report(signer, body, n, sign(self.keys[signer], "report", body, n, self.q.instance))

    def state(self, unit):
        return self.q.links().get(unit)

    def job_state(self, job):
        return self.q.db.execute("SELECT state FROM jobs WHERE id=?", (job,)).fetchone()[0]


class RegistryConnection(HubBase):
    def test_real_registry_plans_every_affiliate_and_is_idempotent(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dashboard"))
        import registry
        units = [{"id": u["id"], "status": u["status"]} for u in registry.units(registry.load())]
        plan = plan_links(units, {})
        ids = {p["unit"] for p in plan}
        self.assertNotIn("hq", ids)
        self.assertEqual(ids, {unit_key(u["id"]) for u in units if u["id"] != "hq"})
        self.assertEqual(len(ids), len(units) - 1)  # 이름 바꾸기가 겹치지 않음
        for p in plan:
            st = next(u["status"] for u in units if unit_key(u["id"]) == p["unit"])
            self.assertEqual(p["to"], {"active": "connected", "paused": "paused"}.get(st, "disconnected"))
        current = {p["unit"]: p["to"] for p in plan}
        self.assertEqual(plan_links(units, current), [])
        self.assertEqual(plan, plan_links(list(reversed(units)), {}))  # 순서와 무관

    def test_no_link_no_work(self):
        self.assertRaisesRegex(PermissionError, "not connected", self.req_unit, "other", "k0", AI)

    def test_connected_unit_works(self):
        job, state = self.req_unit("media", "k1", MEDIA)
        self.assertEqual(state, "authorized")

    def test_stale_plan_refused(self):
        old = links_digest(self.q.links())
        self.link([{"id": "media", "status": "paused"}])
        plan = plan_links([{"id": "media", "status": "active"}], {})
        with self.assertRaisesRegex(PermissionError, "plan again"):
            self.admin("link_plan", plan=plan, registry_version="v2", base=old)
        self.assertEqual(self.state("media"), "paused")

    def test_plan_only_by_hq_human(self):
        plan = plan_links([{"id": "media", "status": "paused"}], self.q.links())
        with self.assertRaises(PermissionError):
            self.admin("link_plan", signer=LEAD, plan=plan, registry_version="v2", base=links_digest(self.q.links()))
        self.assertEqual(self.state("media"), "connected")

    def test_missing_unit_keeps_link(self):
        self.link([{"id": "media", "status": "active"}], version="v2")
        self.assertEqual(self.state("securities"), "connected")

    def test_plan_cannot_quarantine_or_lift(self):
        base = links_digest(self.q.links())
        bad = [{"unit": "media", "to": "quarantined", "from": "connected"}]
        with self.assertRaises(ValueError):
            self.admin("link_plan", plan=bad, registry_version="v2", base=base)

    def test_plain_router_cannot_use_hub_db(self):
        r = Router(self.dir, keys=self.keys, owner=OWNER, clock=lambda: self.c.wall, monotonic=lambda: self.c.mono,
                   boot=lambda: "b")
        self.addCleanup(r.close)
        n = self.nonce()
        args = Router.route_args("kx", {"value": 1}, "media", "research", task(), 1_000, True)
        with self.assertRaises(PermissionError):
            r.request_model("kx", {"value": 1}, requester=MEDIA, unit="media", action="research", task=task(),
                            max_cost=1_000, nonce=n, signature=sign(MEDIA_KEY, "route", args, n, r.instance),
                            allow_paid=True)


class PauseAndDisconnect(HubBase):
    def test_paused_unit_takes_no_new_work_and_waits(self):
        job, _ = self.req_unit("media", "k1", MEDIA)
        self.link([{"id": "media", "status": "paused"}], version="v2")
        self.assertRaisesRegex(PermissionError, "paused", self.req_unit, "media", "k2", MEDIA)
        self.assertIsNone(self.q.claim(self.w))
        self.assertEqual(self.job_state(job), "queued")
        self.link([{"id": "media", "status": "active"}], version="v3")
        self.assertEqual(self.q.claim(self.w)[0], job)

    def test_disconnect_drains_waiting_work_and_keeps_records(self):
        j1, _ = self.req_unit("media", "k1", MEDIA)
        j2, _ = self.req_unit("media", "k2", MEDIA)
        c = self.q.claim(self.w)
        self.assertEqual(c[0], j1)
        self.send(report("media"), signer=MEDIA)
        self.link([{"id": "media", "status": "archived"}], version="v2")
        self.assertEqual(self.state("media"), "disconnected")
        self.assertEqual(self.job_state(j2), "cancelled")
        self.assertEqual(self.q.db.execute("SELECT state FROM authorizations WHERE job=?", (j2,)).fetchone()[0], "revoked")
        self.assertFalse(self.q.act(c, "renew"))                       # 실행 중은 연장 안 됨
        self.assertTrue(self.q.act(c, "complete", 1, cost=0, calls=2))  # 한 일은 보고 가능
        self.assertRaises(PermissionError, self.req_unit, "media", "k3", MEDIA)
        self.assertRaisesRegex(PermissionError, "disconnected", self.send, report("media", "r2"), MEDIA)
        self.assertEqual(len(self.q.reports("media")), 1)            # 기록은 지우지 않음
        self.assertTrue(self.q.verify_audit())

    def test_other_unit_unaffected_by_disconnect(self):
        self.link([{"id": "media", "status": "archived"}], version="v2")
        job, state = self.req_unit("securities", "k9", AI)
        self.assertEqual(state, "authorized")


class FailureIsolation(HubBase):
    def fail_jobs(self, unit, requester, n, tag="f"):
        for i in range(n):
            self.req_unit(unit, f"{tag}{unit}{i}", requester)
            c = self.q.claim(self.w)
            self.assertIsNotNone(c, i)
            self.q.act(c, "fail", cost=0)
        self.wait(COOLDOWN_MS + 1_000)  # 자원 회로 차단(Phase 3)이 닫히게 — 부서 격리와 별개

    def test_repeated_failures_quarantine_only_that_unit(self):
        self.prove_healthy()
        self.fail_jobs("media", MEDIA, FAULT_LIMIT)
        self.assertEqual(self.state("media"), "quarantined")
        self.assertEqual(self.state("securities"), "connected")
        self.assertRaisesRegex(PermissionError, "quarantined", self.req_unit, "media", "x", MEDIA)
        self.assertEqual(self.req_unit("securities", "s1", AI)[1], "authorized")
        snap_hq = self.view(OWNER)
        self.assertTrue(any("unit quarantined: media" in b for b in snap_hq["banners"]))
        snap_lead = self.view(LEAD)
        self.assertFalse(any("media" in b for b in snap_lead["banners"]))  # 다른 계열사에는 안 보임
        self.assertEqual([l["unit"] for l in snap_lead["links"]], ["securities"])

    def test_success_resets_streak(self):
        self.prove_healthy()
        self.fail_jobs("media", MEDIA, FAULT_LIMIT - 1)
        self.req_unit("media", "ok", MEDIA)
        ok = self.q.claim(self.w)
        self.assertIsNotNone(ok)
        self.q.act(ok, "complete", 1, cost=0, calls=2)
        self.fail_jobs("media", MEDIA, FAULT_LIMIT - 1, tag="g")
        self.assertEqual(self.state("media"), "connected")

    def test_reconnect_only_by_hq_and_registry_plan_cannot_lift(self):
        self.prove_healthy()
        self.fail_jobs("media", MEDIA, FAULT_LIMIT)
        self.link([{"id": "media", "status": "active"}], version="v2")  # 계획에 바뀔 것 없음
        self.assertEqual(self.state("media"), "quarantined")
        with self.assertRaises(PermissionError):
            self.admin("reconnect", signer=LEAD, unit="media", registry_version="v2")
        self.admin("reconnect", unit="media", registry_version="v2")
        self.assertEqual(self.state("media"), "connected")
        self.assertEqual(self.req_unit("media", "after", MEDIA)[1], "authorized")

    def view(self, viewer):
        console = Console(self.dir, keys=self.keys)
        at = self.q.db.execute("SELECT last_ms FROM clock_floor").fetchone()[0]
        return console.snapshot(viewer, at, sign(self.keys[viewer], "view", view_args(viewer, at), "view",
                                                 self.q.instance))


class DataContract(HubBase):
    def test_valid_report_stored_and_unknown_cost_kept_unknown(self):
        self.assertEqual(self.send(report(cost_usd=None)), "stored")
        self.assertIsNone(self.q.reports("securities")[0]["cost_usd"])

    def test_resend_is_noop_and_conflict_refused(self):
        self.assertEqual(self.send(report()), "stored")
        self.assertEqual(self.send(report()), "duplicate")
        self.assertEqual(len(self.q.reports("securities")), 1)
        with self.assertRaisesRegex(PermissionError, "different report"):
            self.send(report(done="다른 내용"))
        self.assertEqual(self.q.reports("securities")[0]["done"], "한 일")

    def test_contract_errors(self):
        bad = [
            {k: v for k, v in report().items() if k != "cost_usd"},  # 빠진 칸
            dict(report(), extra=1),                                   # 모르는 칸
            report(contract="hq.report.v0"),
            report(at=True), report(at=-1), report(state="좋음"),
            report(done="x" * 161), report(done="줄\n바꿈"),
            report(cost_usd=-1), report(cost_usd=float("nan")), report(cost_usd="0"), report(cost_usd=True),
            report(evidence=["not a ref"]), report(evidence=["a#1"] * 11),
            report(run_id="../x"),
        ]
        for body in bad:
            self.assertTrue(validate_report(body), body)
        self.assertEqual(validate_report(report()), [])
        self.assertTrue(validate_report("text"))

    def test_signer_must_belong_to_unit(self):
        with self.assertRaisesRegex(PermissionError, "belong"):
            self.send(report("media"), signer=AI)
        with self.assertRaises(PermissionError):
            self.send(report(), signer=OWNER)  # 사람은 보고 주체가 아님 (서명 거부)

    def test_bad_reports_quarantine_signers_unit_only(self):
        for i in range(FAULT_LIMIT):
            with self.assertRaises(PermissionError):
                self.send(report(run_id=f"b{i}", state="??"), signer=MEDIA if False else AI)
        self.assertEqual(self.state("securities"), "quarantined")
        self.assertEqual(self.state("media"), "connected")

    def test_forged_unit_in_report_does_not_fault_victim(self):
        for i in range(FAULT_LIMIT + 1):
            with self.assertRaises(PermissionError):
                self.send(report("media", run_id=f"x{i}"), signer=AI)
        self.assertEqual(self.state("media"), "connected")

    def test_replayed_signature_refused(self):
        body = report()
        n = self.nonce()
        sig = sign(self.keys[AI], "report", body, n, self.q.instance)
        self.q.report(AI, body, n, sig)
        with self.assertRaises(PermissionError):
            self.q.report(AI, body, n, sig)

    def test_report_not_json_refused(self):
        with self.assertRaises(PermissionError):
            n = self.nonce()
            self.q.report(AI, {"a": {1, 2}}, n, "x")


if __name__ == "__main__":
    unittest.main()
