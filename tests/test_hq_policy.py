"""Phase 2 통제 시험 (합성 데이터): 성공 기준 7개를 각각 시험으로 증명 (Claude, 2026-12-06)."""
import itertools
import sqlite3
import tempfile
import unittest

from hq_core.policy import Controller, sign
from hq_core.queue import Queue

OWNER, OWNER_KEY = "owner", b"o" * 32
SEC_LEAD, SEC_KEY = "seclead", b"s" * 32
AI, AI_KEY = "agent", b"a" * 32
MONTH_MS = 1_796_000_000_000  # 2026-11
PERIOD = "2026-11"


class Clocks:
    def __init__(self):
        self.wall, self.mono = MONTH_MS, 1_000

    def tick(self, ms):
        self.wall += ms
        self.mono += ms


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.c = Clocks()
        self.nonces = itertools.count()
        self.keys = {OWNER: OWNER_KEY, SEC_LEAD: SEC_KEY, AI: AI_KEY, "ytbot": b"y" * 32, "mint": b"m" * 32}
        self.q = self.open()
        self.q.bootstrap(OWNER, "hq")
        self.admin(OWNER, "principal", id=SEC_LEAD, kind="human", unit="securities")
        self.admin(OWNER, "principal", id=AI, kind="ai", unit="securities")
        self.admin(OWNER, "grant", principal=AI, unit="securities", action="research", max_cost=500)
        self.admin(OWNER, "budget", unit="securities", period=PERIOD, cap=1_000)
        self.admin(OWNER, "policy", approval_actions=["trade"], auto_limit=100)
        self.w = self.q.register("w", capacity=8)

    def open(self, keys=None):
        q = Controller(self.dir, keys=keys or self.keys, owner=OWNER, clock=lambda: self.c.wall, monotonic=lambda: self.c.mono,
                       boot=lambda: "b")
        self.addCleanup(q.close)
        return q

    def tmpdir(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        return d.name

    def nonce(self):
        return f"n{next(self.nonces)}"

    def admin(self, signer, op, q=None, key=None, **args):
        n = self.nonce()
        return (q or self.q).admin(signer, op, args, n, sign(key or self.keys[signer], op, args, n, (q or self.q).instance))

    def approve(self, signer, job, expires=None, key=None, q=None):
        q = q or self.q
        digest = q.db.execute("SELECT digest FROM authorizations WHERE job=?", (job,)).fetchone()[0]
        version = q.db.execute("SELECT policy_version FROM control_state").fetchone()[0]
        expires = self.c.wall + 60_000 if expires is None else expires
        args = {"job": job, "digest": digest, "policy_version": version, "expires": expires}
        n = self.nonce()
        return q.approve(signer, job, expires, n, sign(key or self.keys[signer], "approve", args, n, q.instance)), n, args

    def req(self, key="k", value=1, cost=10, action="research", unit="securities", requester=AI, q=None, skey=None):
        q = q or self.q
        n = self.nonce()
        args = Controller.request_args(key, {"value": value}, unit, action, cost)
        sig = sign(skey or self.keys.get(requester, b"z" * 32), "request", args, n, q.instance)
        return q.request(key, {"value": value}, requester=requester, unit=unit, action=action, cost=cost,
                         nonce=n, signature=sig)

    def resume(self, request, q=None):
        return self.admin(OWNER, "resume_clock", q=q, request=request)

    def state(self, job):
        return self.q.db.execute("SELECT state FROM jobs WHERE id=?", (job,)).fetchone()[0]

    def budget(self):
        return self.q.budget("securities", PERIOD)

    def denied(self, op):
        return [r[0] for r in self.q.db.execute("SELECT detail FROM audit WHERE op=? AND decision='deny'", (op,))]


class UnauthorizedExecution(Base):
    """성공 기준 1: 무단 실행 0."""

    def test_unknown_or_inactive_requester_denied(self):
        with self.assertRaises(PermissionError):
            self.req(requester="nobody")
        self.admin(OWNER, "principal", id=AI, kind="ai", unit="securities", active=False)
        with self.assertRaises(PermissionError):
            self.req()
        self.assertIsNone(self.q.claim(self.w))
        self.assertEqual(len(self.denied("request")), 2)

    def test_job_without_authorization_never_runs(self):
        with self.assertRaises(PermissionError):
            self.q.submit("raw0", {"value": 1})  # 통제 중엔 서명 없는 제출 불가
        self.q._admitting = True  # 서명 확인 뒤 인가 전에 멈춘 경우를 흉내 (인가 없는 작업)
        job = self.q.submit("raw", {"value": 1})
        self.q._admitting = False
        self.assertIsNone(self.q.claim(self.w))
        self.assertEqual(self.state(job), "blocked")


class ApprovalForgeryAndReuse(Base):
    """성공 기준 2: 승인 사칭·재사용 0."""

    def setUp(self):
        super().setUp()
        self.job, state = self.req(cost=300)  # auto_limit 초과 → 승인 필요
        self.assertEqual(state, "pending")

    def test_wrong_key_and_ai_signer_rejected(self):
        with self.assertRaises(PermissionError):
            self.approve(OWNER, self.job, key=b"x" * 32)
        with self.assertRaises(PermissionError):
            self.approve(AI, self.job)  # AI 는 키가 있어도 승인 못 함
        self.assertEqual(self.state(self.job), "blocked")
        self.assertIsNone(self.q.claim(self.w))

    def test_nonce_replay_rejected(self):
        ok, n, args = self.approve(OWNER, self.job)
        self.assertTrue(ok)
        with self.assertRaises(PermissionError):
            self.q.approve(OWNER, self.job, args["expires"], n, sign(OWNER_KEY, "approve", args, n, self.q.instance))

    def test_self_approval_rejected(self):
        self.admin(OWNER, "grant", principal=SEC_LEAD, unit="securities", action="research", max_cost=500)
        job, _ = self.req("own", cost=300, requester=SEC_LEAD)
        with self.assertRaises(PermissionError):
            self.approve(SEC_LEAD, job)
        self.assertIn("self-approval", self.denied("approve")[-1])

    def test_approval_not_reusable_after_lost_lease(self):
        self.approve(OWNER, self.job)
        claim = self.q.claim(self.w)
        self.c.tick(31_000)
        self.q.heartbeat(self.w)
        self.assertEqual(self.q.recover(), 1)
        self.assertEqual(self.state(self.job), "blocked")  # 자동 재실행 없음
        self.assertIsNone(self.q.claim(self.w))
        self.assertFalse(self.q.act(claim, "complete", 2, cost=1))

    def test_restored_signature_outside_expiry_is_useless(self):
        _, n, args = self.approve(OWNER, self.job, expires=self.c.wall + 5_000)
        self.c.tick(10_000)
        self.assertIsNone(self.q.claim(self.w))  # 만료 뒤에는 실행 안 됨
        self.assertIn("approval expired", self.q.db.execute(
            "SELECT reason FROM events WHERE job=? ORDER BY id DESC LIMIT 1", (self.job,)).fetchone()[0])


class OutOfScope(Base):
    """성공 기준 3: 승인 범위 밖 실행 0."""

    def test_policy_change_after_approval_requires_new_approval(self):
        job, _ = self.req(cost=300)
        self.approve(OWNER, job)
        self.admin(OWNER, "policy", approval_actions=["trade"], auto_limit=50)
        self.assertIsNone(self.q.claim(self.w))
        self.assertEqual(self.q.db.execute("SELECT state FROM authorizations WHERE job=?", (job,)).fetchone()[0],
                         "pending")
        self.approve(OWNER, job)
        self.assertEqual(self.q.claim(self.w)[0], job)

    def test_changed_target_is_denied(self):
        job, _ = self.req(cost=10)
        self.q.db.execute("UPDATE jobs SET payload='{\"value\":999}' WHERE id=?", (job,))
        self.assertIsNone(self.q.claim(self.w))
        self.assertEqual(self.q.db.execute("SELECT state FROM authorizations WHERE job=?", (job,)).fetchone()[0],
                         "denied")

    def test_cost_above_grant_and_withdrawn_grant(self):
        with self.assertRaises(PermissionError):
            self.req(cost=501)
        job, _ = self.req(cost=10)
        self.admin(OWNER, "grant", principal=AI, unit="securities", action="research", max_cost=-1)
        self.assertIsNone(self.q.claim(self.w))

    def test_action_requiring_approval(self):
        self.admin(OWNER, "grant", principal=AI, unit="securities", action="trade", max_cost=500)
        job, state = self.req("t", cost=0, action="trade")
        self.assertEqual((state, self.state(job)), ("pending", "blocked"))


class Budget(Base):
    """성공 기준 4: 승인되지 않은 예산 초과 0."""

    def test_reservations_never_exceed_cap_across_connections(self):
        other = self.open()
        jobs = [self.req(f"j{i}", value=i, cost=100)[0] for i in range(12)]
        claims = []
        for i in range(12):
            claims.append((self.q if i % 2 else other).claim(self.w))
        self.assertEqual(sum(1 for c in claims if c), 8)  # cap 1000 → 100 × 8 (w 용량 8)
        b = self.budget()
        self.assertLessEqual(b["reserved"] + b["spent"], b["cap"])

    def test_cap_boundary(self):
        self.admin(OWNER, "budget", unit="securities", period=PERIOD, cap=100)
        a, _ = self.req("a", cost=60)
        b, _ = self.req("b", value=2, cost=50)
        self.assertEqual(self.q.claim(self.w)[0], a)
        self.assertIsNone(self.q.claim(self.w))  # 60+50 > 100
        self.assertEqual(self.state(b), "blocked")

    def test_unknown_cost_freezes_unit_until_signed_reconcile(self):
        a, _ = self.req("a", cost=50)
        c = self.q.claim(self.w)
        self.assertTrue(self.q.act(c, "complete", 2, cost=None))
        self.assertEqual(self.budget()["frozen"], "unknown cost")
        self.assertEqual(self.budget()["reserved"], 50)  # 모름은 0원이 아님
        self.req("b", value=2, cost=10)
        self.assertIsNone(self.q.claim(self.w))
        with self.assertRaises(PermissionError):  # AI 는 정산 못 함
            self.admin(AI, "reconcile", job=a, generation=c[2], actual=40)
        self.admin(OWNER, "reconcile", job=a, generation=c[2], actual=40)
        self.assertEqual((self.budget()["frozen"], self.budget()["spent"], self.budget()["reserved"]), (None, 40, 0))

    def test_overrun_freezes(self):
        self.req("a", cost=50)
        c = self.q.claim(self.w)
        self.q.act(c, "complete", 2, cost=80)
        self.assertEqual(self.budget()["frozen"], "overrun")

    def test_settled_cost(self):
        self.req("a", cost=50)
        c = self.q.claim(self.w)
        self.q.act(c, "complete", 2, cost=30)
        b = self.budget()
        self.assertEqual((b["reserved"], b["spent"], b["frozen"]), (0, 30, None))

    def test_paid_work_needs_a_budget(self):
        self.admin(OWNER, "grant", principal=AI, unit="securities", action="research", max_cost=500)
        self.q.db.execute("DELETE FROM unit_budgets")
        self.req("a", cost=10)
        self.assertIsNone(self.q.claim(self.w))


class Bypass(Base):
    """성공 기준 5: 정책 검사 우회 0."""

    def test_plain_queue_cannot_act_on_enforced_db(self):
        job, _ = self.req(cost=10)
        plain = Queue(self.dir, clock=lambda: self.c.wall, monotonic=lambda: self.c.mono, boot=lambda: "b")
        self.addCleanup(plain.close)
        w = plain.register("p")
        self.assertIsNone(plain.claim(w))
        claim = self.q.claim(self.w)
        self.assertFalse(plain.act(claim, "complete", 2))
        self.c.tick(31_000)
        self.assertEqual(plain.recover(), 0)
        self.assertFalse(plain.resume("r", job, 1))
        with self.assertRaises(ValueError):
            plain.issue_approval("r", job, 1, self.c.wall + 1)

    def test_controller_rejects_unsigned_resume(self):
        job, _ = self.req(cost=300)
        with self.assertRaises(PermissionError):
            self.q.resume("r", job, 0)

    def test_second_bootstrap_rejected(self):
        with self.assertRaises(PermissionError):
            self.q.bootstrap(OWNER, "hq")


class EmergencyStop(Base):
    """성공 기준 6: 긴급 중단 무시 0."""

    def test_kill_blocks_claims_requests_and_renewals(self):
        self.req("a", cost=10)
        self.req("b", value=2, cost=10)
        c = self.q.claim(self.w)
        self.assertTrue(self.q.kill(AI, "suspicious"))  # AI 도 멈출 수는 있음
        self.assertIsNone(self.q.claim(self.w))
        self.assertFalse(self.q.act(c, "renew"))
        with self.assertRaises(PermissionError):
            self.req("c", value=3, cost=10)
        self.assertTrue(self.q.act(c, "complete", 2, cost=10))  # 결과·비용 기록은 받음
        with self.assertRaises(PermissionError):
            self.admin(SEC_LEAD, "release_kill")  # 계열사 사람은 못 풂
        with self.assertRaises(PermissionError):
            self.admin(AI, "release_kill")
        self.assertIsNone(self.q.claim(self.w))
        self.admin(OWNER, "release_kill")
        self.assertIsNotNone(self.q.claim(self.w))

    def test_unknown_principal_cannot_toggle(self):
        self.assertFalse(self.q.kill("ghost", "x"))


class CrossUnit(Base):
    """성공 기준 7: 계열사 간 무단 접근 0."""

    def test_ai_cannot_request_other_unit(self):
        with self.assertRaises(PermissionError):
            self.req(unit="youtube")

    def test_unit_human_cannot_administer_or_approve_other_unit(self):
        with self.assertRaises(PermissionError):
            self.admin(SEC_LEAD, "grant", principal=AI, unit="youtube", action="research", max_cost=10)
        with self.assertRaises(PermissionError):
            self.admin(SEC_LEAD, "policy", approval_actions=[], auto_limit=10_000)
        self.admin(OWNER, "principal", id="ytbot", kind="ai", unit="youtube")
        self.admin(OWNER, "grant", principal="ytbot", unit="youtube", action="render", max_cost=500)
        self.admin(OWNER, "budget", unit="youtube", period=PERIOD, cap=1_000)
        job, _ = self.req("y", cost=300, unit="youtube", action="render", requester="ytbot")
        with self.assertRaises(PermissionError):
            self.approve(SEC_LEAD, job)
        self.assertIsNone(self.q.claim(self.w))

    def test_unit_human_needs_explicit_approve_grant_in_own_unit(self):
        job, _ = self.req(cost=300)
        with self.assertRaises(PermissionError):
            self.approve(SEC_LEAD, job)
        self.admin(OWNER, "grant", principal=SEC_LEAD, unit="securities", action="approve", max_cost=1_000)
        self.approve(SEC_LEAD, job)
        self.assertEqual(self.q.claim(self.w)[0], job)

    def test_signer_cannot_raise_own_rights(self):
        with self.assertRaises(PermissionError):
            self.admin(SEC_LEAD, "grant", principal=SEC_LEAD, unit="securities", action="approve", max_cost=10**9)


class Audit(Base):
    def test_chain_verifies_and_is_append_only(self):
        self.req("a", cost=10)
        self.assertTrue(self.q.verify_audit())
        with self.assertRaises(sqlite3.DatabaseError):
            self.q.db.execute("UPDATE audit SET decision='x'")
        with self.assertRaises(sqlite3.DatabaseError):
            self.q.db.execute("DELETE FROM audit")

    def test_tampering_and_truncation_detected(self):
        self.req("a", cost=10)
        db = self.q.db
        db.execute("DROP TRIGGER audit_append_only_u")
        db.execute("UPDATE audit SET actor='someone' WHERE id=2")
        self.assertFalse(self.q.verify_audit())

    def test_truncated_tail_detected(self):
        self.req("a", cost=10)
        self.q.db.execute("DROP TRIGGER audit_append_only_d")
        self.q.db.execute("DELETE FROM audit WHERE id=(SELECT max(id) FROM audit)")
        self.assertFalse(self.q.verify_audit())

    def test_denials_are_recorded(self):
        with self.assertRaises(PermissionError):
            self.req(unit="youtube")
        with self.assertRaises(PermissionError):
            self.admin(OWNER, "policy", key=b"z" * 32, approval_actions=[], auto_limit=0)
        ops = [r[0] for r in self.q.db.execute("SELECT op FROM audit WHERE decision='deny'")]
        self.assertEqual(ops, ["request", "policy"])
        self.assertTrue(self.q.verify_audit())


class ClockAndControl(Base):
    def test_clock_reconcile_holds_reservation_as_unknown(self):
        job, _ = self.req("a", cost=50)
        self.q.claim(self.w)
        self.q.clock_status()
        self.c.wall += 3_600_000
        self.q.clock_status()
        self.c.tick(1_000)
        self.q.clock_status()
        self.c.tick(6_000)
        self.assertTrue(self.resume("r"))
        self.assertEqual(self.state(job), "blocked")
        self.assertEqual(self.budget()["frozen"], "unknown cost")


class VerifierFindings(Base):
    """독립 검증(별도 에이전트)에서 찾은 결함의 회귀 시험."""

    def test_unit_human_cannot_touch_hq_or_other_unit_principals(self):
        self.admin(OWNER, "principal", id="ytbot", kind="ai", unit="youtube")
        for args in ({"id": OWNER, "kind": "human", "unit": "securities", "active": False},
                     {"id": "ytbot", "kind": "ai", "unit": "securities"},
                     {"id": AI, "kind": "human", "unit": "securities"},
                     {"id": "newhuman", "kind": "human", "unit": "securities"}):
            with self.subTest(args=args), self.assertRaises(PermissionError):
                self.admin(SEC_LEAD, "principal", **args)
        self.q.kill(AI, "stop")
        self.admin(OWNER, "release_kill")  # 본사 주인은 그대로 살아 있음

    def test_kind_never_changes(self):
        with self.assertRaises(PermissionError):
            self.admin(OWNER, "principal", id=AI, kind="human", unit="securities")

    def test_clock_reconcile_resets_approvals(self):
        job, _ = self.req(cost=300)
        self.approve(OWNER, job, expires=self.c.wall + 5_000)
        self.c.tick(10_000)
        self.q.clock_status()
        self.c.wall -= 3_600_000
        self.q.clock_status()
        self.c.tick(1_000)
        self.q.clock_status()
        self.c.tick(6_000)
        self.assertTrue(self.resume("r1"))
        self.assertIsNone(self.q.claim(self.w))
        self.assertEqual(self.q.db.execute("SELECT state FROM authorizations WHERE job=?", (job,)).fetchone()[0],
                         "pending")

    def test_no_approval_while_halted_and_lifetime_capped(self):
        job, _ = self.req(cost=300)
        with self.assertRaises(PermissionError):
            self.approve(OWNER, job, expires=self.c.wall + 8 * 86_400_000)
        self.q.halt_clock("restore")
        with self.assertRaises(PermissionError):
            self.approve(OWNER, job)

    def test_approval_dies_with_approver(self):
        self.admin(OWNER, "grant", principal=SEC_LEAD, unit="securities", action="approve", max_cost=1_000)
        job, _ = self.req(cost=300)
        self.approve(SEC_LEAD, job)
        self.admin(OWNER, "principal", id=SEC_LEAD, kind="human", unit="securities", active=False)
        self.assertIsNone(self.q.claim(self.w))

    def test_unit_human_cannot_grant_approve_or_set_budget_or_reconcile(self):
        self.admin(OWNER, "principal", id="sec2", kind="human", unit="securities")
        with self.assertRaises(PermissionError):
            self.admin(SEC_LEAD, "grant", principal="sec2", unit="securities", action="approve", max_cost=1)
        with self.assertRaises(PermissionError):
            self.admin(SEC_LEAD, "budget", unit="securities", period=PERIOD, cap=10**6)
        job, _ = self.req("a", cost=50)
        c = self.q.claim(self.w)
        self.q.act(c, "complete", 2, cost=None)
        with self.assertRaises(PermissionError):
            self.admin(SEC_LEAD, "reconcile", job=job, generation=c[2], actual=0)

    def test_freeze_carries_into_next_month(self):
        self.req("a", cost=50)
        c = self.q.claim(self.w)
        self.q.act(c, "complete", 2, cost=None)
        self.c.tick(31 * 86_400_000)
        self.q.heartbeat(self.w) or setattr(self, "w", self.q.register("w2", capacity=8))
        self.admin(OWNER, "budget", unit="securities", period="2026-12", cap=1_000)
        self.req("b", value=2, cost=10)
        self.assertIsNone(self.q.claim(self.w))

    def test_overrun_without_budget_row_freezes(self):
        self.q.db.execute("DELETE FROM unit_budgets")
        self.req("a", cost=0)
        c = self.q.claim(self.w)
        self.q.act(c, "complete", 2, cost=400)
        self.req("b", value=2, cost=0)
        self.assertIsNone(self.q.claim(self.w))
        self.assertEqual(self.budget()["frozen"], "overrun")

    def test_invalid_signed_op_is_audited_and_nonce_burnt(self):
        args = {"principal": "ghost", "unit": "securities", "action": "x", "max_cost": 1}
        sig = sign(OWNER_KEY, "grant", args, "late", self.q.instance)
        with self.assertRaises(ValueError):
            self.q.admin(OWNER, "grant", args, "late", sig)
        self.admin(OWNER, "principal", id="ghost", kind="ai", unit="securities")
        with self.assertRaises(PermissionError):
            self.q.admin(OWNER, "grant", args, "late", sig)  # 같은 서명 재사용 불가
        self.assertTrue(self.q.verify_audit())

    def test_cancel_paths_need_signed_revoke(self):
        job, _ = self.req(cost=10)
        for call in (lambda: self.q.cancel(job), lambda: self.q.request_cancel(job),
                     lambda: self.q.add_dependency(job, job)):
            with self.assertRaises(PermissionError):
                call()
        plain = Queue(self.dir, clock=lambda: self.c.wall, monotonic=lambda: self.c.mono, boot=lambda: "b")
        self.addCleanup(plain.close)
        self.assertFalse(plain.cancel(job))
        self.assertFalse(plain.request_cancel(job))
        self.admin(OWNER, "revoke", job=job)
        self.assertEqual(self.state(job), "cancelled")

    def test_policy_change_before_approval_still_approvable(self):
        job, _ = self.req(cost=300)
        self.admin(OWNER, "policy", approval_actions=["trade"], auto_limit=200)
        self.approve(OWNER, job)
        self.assertEqual(self.q.claim(self.w)[0], job)

    def test_held_jobs_requeue_after_cap_raise_and_orphan_request(self):
        self.admin(OWNER, "budget", unit="securities", period=PERIOD, cap=50)
        a, _ = self.req("a", cost=60)
        self.assertIsNone(self.q.claim(self.w))
        self.admin(OWNER, "budget", unit="securities", period=PERIOD, cap=100)
        self.assertEqual(self.q.claim(self.w)[0], a)
        self.q._admitting = True  # 제출 뒤 인가 전 중단 흉내
        orphan = self.q.submit("o", {"value": 5})
        self.q._admitting = False
        self.assertIsNone(self.q.claim(self.w))
        self.assertEqual(self.req("o", value=5, cost=0), (orphan, "authorized"))
        self.assertEqual(self.q.claim(self.w)[0], orphan)

    def test_renew_stops_when_rights_withdrawn(self):
        self.req(cost=10)
        c = self.q.claim(self.w)
        self.admin(OWNER, "grant", principal=AI, unit="securities", action="research", max_cost=-1)
        self.assertFalse(self.q.act(c, "renew"))


if __name__ == "__main__":
    unittest.main()


class Round2Findings(Base):
    """독립 검증 2차 결함·설계 위험 재발 방지 (2026-12-06)."""

    def test_guardless_controller_refused(self):
        with self.assertRaises(ValueError):
            Controller(self.dir, keys=self.keys, owner=OWNER, clock=lambda: self.c.wall)

    def test_guardless_plain_queue_honours_shared_halt(self):
        d = self.tmpdir()  # Windows: DB 를 닫은 뒤 지워야 함 (정리 순서)
        guarded = Queue(d, clock=lambda: self.c.wall, monotonic=lambda: self.c.mono, boot=lambda: "b")
        self.addCleanup(guarded.close)
        guarded.submit("x", {"value": 1})
        guarded.halt_clock("restore")
        loose = Queue(d, clock=lambda: self.c.wall + 10**9)  # 감시 없는 연결, 시계는 크게 앞섬
        self.addCleanup(loose.close)
        floor = loose.db.execute("SELECT last_ms FROM clock_floor").fetchone()[0]
        self.assertIsNone(loose.claim(loose.register("lw")))
        self.assertEqual(loose.db.execute("SELECT last_ms FROM clock_floor").fetchone()[0], floor)

    def test_job_run_before_enforcement_needs_human_approval(self):
        d = self.tmpdir()  # Windows: DB 를 닫은 뒤 지워야 함 (정리 순서)
        plain = Queue(d, clock=lambda: self.c.wall, monotonic=lambda: self.c.mono, boot=lambda: "b")
        self.addCleanup(plain.close)
        job = plain.submit("legacy", {"value": 1})
        claim = plain.claim(plain.register("pw"))
        plain.act(claim, "block")
        q = Controller(d, keys=self.keys, owner=OWNER, clock=lambda: self.c.wall, monotonic=lambda: self.c.mono,
                       boot=lambda: "b")
        self.addCleanup(q.close)
        q.bootstrap(OWNER, "hq")
        self.admin(OWNER, "principal", q=q, id=AI, kind="ai", unit="securities")
        self.admin(OWNER, "grant", q=q, principal=AI, unit="securities", action="research", max_cost=500)
        self.admin(OWNER, "policy", q=q, approval_actions=[], auto_limit=100)
        j, state = self.req("legacy", cost=10, q=q)
        self.assertEqual((j, state), (job, "pending"))
        self.admin(OWNER, "budget", q=q, unit="securities", period=PERIOD, cap=1_000)  # 재대기열 유발
        self.assertIsNone(q.claim(q.register("w2")))
        self.assertEqual(q.db.execute("SELECT state FROM jobs WHERE id=?", (job,)).fetchone()[0], "blocked")

    def test_budget_requeue_only_releases_budget_holds(self):
        self.admin(OWNER, "budget", unit="securities", period=PERIOD, cap=5)
        job, _ = self.req(cost=10)
        self.assertIsNone(self.q.claim(self.w))  # 예산 초과로 보류
        self.admin(OWNER, "budget", unit="securities", period=PERIOD, cap=1_000)
        self.assertEqual(self.q.claim(self.w)[0], job)

    def test_requester_must_sign(self):
        with self.assertRaises(PermissionError):
            self.req(skey=b"x" * 32)  # 다른 키로 AI 사칭
        with self.assertRaises(PermissionError):
            self.req(requester=SEC_LEAD, skey=AI_KEY)
        n = self.nonce()
        args = Controller.request_args("k2", {"value": 1}, "securities", "research", 10)
        sig = sign(AI_KEY, "request", args, n, self.q.instance)
        self.q.request("k2", {"value": 1}, requester=AI, unit="securities", action="research", cost=10,
                       nonce=n, signature=sig)
        with self.assertRaises(PermissionError):  # 같은 서명 재사용
            self.q.request("k2", {"value": 1}, requester=AI, unit="securities", action="research", cost=10,
                           nonce=n, signature=sig)
        self.assertGreaterEqual(len([r for r in self.q.db.execute(
            "SELECT 1 FROM audit WHERE op='request' AND decision='deny'")]), 3)

    def test_unit_approver_cannot_approve_its_own_minted_ai(self):
        self.admin(OWNER, "grant", principal=SEC_LEAD, unit="securities", action="approve", max_cost=1_000)
        self.admin(SEC_LEAD, "principal", id="mint", kind="ai", unit="securities")
        self.admin(SEC_LEAD, "grant", principal="mint", unit="securities", action="research", max_cost=900)
        job, state = self.req("m", cost=300, requester="mint")
        self.assertEqual(state, "pending")
        with self.assertRaises(PermissionError):
            self.approve(SEC_LEAD, job)
        self.assertIsNone(self.q.claim(self.w))
        self.approve(OWNER, job)  # 다른 사람(HQ)은 가능
        self.assertEqual(self.q.claim(self.w)[0], job)

    def test_unit_cannot_undo_hq_decisions(self):
        self.admin(OWNER, "principal", id=AI, kind="ai", unit="securities", active=False)
        with self.assertRaises(PermissionError):
            self.admin(SEC_LEAD, "principal", id=AI, kind="ai", unit="securities", active=True)
        self.admin(OWNER, "principal", id=AI, kind="ai", unit="securities", active=True)
        self.admin(OWNER, "grant", principal=AI, unit="securities", action="research", max_cost=-1)
        with self.assertRaises(PermissionError):
            self.admin(SEC_LEAD, "grant", principal=AI, unit="securities", action="research", max_cost=500)
        with self.assertRaises(PermissionError):
            self.req()
        self.admin(OWNER, "grant", principal=AI, unit="securities", action="research", max_cost=500)
        self.admin(SEC_LEAD, "grant", principal=AI, unit="securities", action="research", max_cost=5)  # 낮추기는 됨
        with self.assertRaises(PermissionError):
            self.req(cost=10)

    def test_unit_cannot_grant_other_unit_principal_and_moves_drop_grants(self):
        self.admin(OWNER, "principal", id="ytbot", kind="ai", unit="youtube")
        with self.assertRaises(PermissionError):
            self.admin(SEC_LEAD, "grant", principal="ytbot", unit="securities", action="research", max_cost=10)
        self.admin(OWNER, "principal", id=AI, kind="ai", unit="youtube")
        self.assertEqual(self.q.db.execute("SELECT count(*) FROM grants WHERE principal=?", (AI,)).fetchone()[0], 0)
        with self.assertRaises(PermissionError):
            self.req()

    def test_renew_refused_after_approval_expiry(self):
        job, _ = self.req(cost=300)
        self.approve(OWNER, job, expires=self.c.wall + 1_000)
        c = self.q.claim(self.w)
        self.assertEqual(c[0], job)
        self.c.tick(2_000)
        self.assertFalse(self.q.act(c, "renew"))

    def test_policy_change_keeps_auto_jobs_running(self):
        job, state = self.req(cost=10)
        self.assertEqual(state, "authorized")
        self.admin(OWNER, "policy", approval_actions=["trade", "deploy"], auto_limit=100)
        self.assertEqual(self.q.claim(self.w)[0], job)

    def test_signature_from_other_instance_rejected(self):
        d = self.tmpdir()  # Windows: DB 를 닫은 뒤 지워야 함 (정리 순서)
        other = Controller(d, keys=self.keys, owner=OWNER, clock=lambda: self.c.wall, monotonic=lambda: self.c.mono,
                           boot=lambda: "b")
        self.addCleanup(other.close)
        other.bootstrap(OWNER, "hq")
        self.assertNotEqual(other.instance, self.q.instance)
        args = {"approval_actions": [], "auto_limit": 10**6}
        sig = sign(OWNER_KEY, "policy", args, "x1", other.instance)
        with self.assertRaises(PermissionError):
            self.q.admin(OWNER, "policy", args, "x1", sig)

    def test_oversized_signer_not_audited(self):
        before = self.q.db.execute("SELECT count(*) FROM audit").fetchone()[0]
        with self.assertRaises(ValueError):
            self.q.admin("x" * 100_000, "policy", {}, "n", "sig")
        self.assertEqual(self.q.db.execute("SELECT count(*) FROM audit").fetchone()[0], before)

    def test_resume_clock_needs_hq_signature(self):
        self.q.halt_clock("restore")
        self.c.tick(10_000)
        self.q.clock_status()
        self.c.tick(10_000)
        with self.assertRaises(PermissionError):
            self.q.resume_clock("r")
        with self.assertRaises(PermissionError):
            self.admin(SEC_LEAD, "resume_clock", request="r0")  # 부서 사람은 못 함
        self.assertTrue(self.resume("r"))


class Round3Findings(Base):
    """독립 검증 3차 결함·설계 위험 재발 방지 (2026-12-06)."""

    def test_guardless_connection_cannot_move_queue_time(self):
        floor = self.q.db.execute("SELECT last_ms FROM clock_floor").fetchone()[0]
        loose = Queue(self.dir, clock=lambda: self.c.wall + 40 * 86_400_000)
        self.addCleanup(loose.close)
        loose.clock_status()
        with self.assertRaises(PermissionError):
            loose.submit("raw", {"value": 1})
        self.assertEqual(self.q.db.execute("SELECT last_ms FROM clock_floor").fetchone()[0], floor)

    def _legacy_running(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        plain = Queue(d.name, clock=lambda: self.c.wall, monotonic=lambda: self.c.mono, boot=lambda: "b")
        self.addCleanup(plain.close)
        job = plain.submit("legacy", {"value": 1})
        claim = plain.claim(plain.register("pw"))
        q = Controller(d.name, keys=self.keys, owner=OWNER, clock=lambda: self.c.wall,
                       monotonic=lambda: self.c.mono, boot=lambda: "b")
        self.addCleanup(q.close)
        q.bootstrap(OWNER, "hq")
        self.admin(OWNER, "principal", q=q, id=AI, kind="ai", unit="securities")
        self.admin(OWNER, "grant", q=q, principal=AI, unit="securities", action="research", max_cost=500)
        self.admin(OWNER, "budget", q=q, unit="securities", period=PERIOD, cap=1_000)
        return q, job, claim

    def test_legacy_running_lease_not_blessed_or_extended(self):
        q, job, claim = self._legacy_running()
        self.assertFalse(q.act(claim, "renew"))  # 인가 없는 옛 임대는 연장 안 됨
        j, state = self.req("legacy", cost=10, q=q)
        self.assertEqual(state, "pending")
        with self.assertRaises(PermissionError):
            self.approve(OWNER, job, q=q)  # 옛 임대로 도는 중엔 승인 불가

    def test_legacy_running_cost_freezes_unit(self):
        q, job, claim = self._legacy_running()
        self.req("legacy", cost=10, q=q)
        q.act(claim, "complete", 2, cost=5_000)
        self.assertTrue(q.budget("securities", PERIOD)["frozen"])

    def test_hq_lowering_keeps_grant_provenance(self):
        self.admin(OWNER, "grant", principal=SEC_LEAD, unit="securities", action="approve", max_cost=1_000)
        self.admin(SEC_LEAD, "grant", principal=AI, unit="securities", action="scan", max_cost=900)
        self.admin(OWNER, "grant", principal=AI, unit="securities", action="scan", max_cost=800)
        job, _ = self.req("s", cost=300, action="scan")
        with self.assertRaises(PermissionError):
            self.approve(SEC_LEAD, job)

    def test_only_configured_owner_bootstraps(self):
        d = self.tmpdir()  # Windows: DB 를 닫은 뒤 지워야 함 (정리 순서)
        q = Controller(d, keys=self.keys, owner=OWNER, clock=lambda: self.c.wall,
                       monotonic=lambda: self.c.mono, boot=lambda: "b")
        self.addCleanup(q.close)
        with self.assertRaises(PermissionError):
            q.bootstrap(AI, "hq")
        q.bootstrap(OWNER, "hq")

    def test_request_options_are_signed(self):
        n = self.nonce()
        args = Controller.request_args("o", {"value": 1}, "securities", "research", 10)
        sig = sign(AI_KEY, "request", args, n, self.q.instance)
        with self.assertRaises(PermissionError):
            self.q.request("o", {"value": 1}, requester=AI, unit="securities", action="research", cost=10,
                           nonce=n, signature=sig, priority=9)

    def test_nonce_namespace_is_per_signer(self):
        n = "hq-op-1"
        args = Controller.request_args("p", {"value": 1}, "securities", "research", 10)
        self.q.request("p", {"value": 1}, requester=AI, unit="securities", action="research", cost=10,
                       nonce=n, signature=sign(AI_KEY, "request", args, n, self.q.instance))
        pol = {"approval_actions": ["trade"], "auto_limit": 50}
        self.q.admin(OWNER, "policy", pol, n, sign(OWNER_KEY, "policy", pol, n, self.q.instance))
