"""Phase 3 모델 라우터 시험 (합성·모의 실행): 성공 기준 8개를 시험으로 증명 (Claude, 2026-12-06)."""
import itertools
import json
import tempfile
import unittest

from hq_core.policy import Controller, sign
from hq_core.router import Router, COOLDOWN_MS, MAX_REROUTES

OWNER, OWNER_KEY = "owner", b"o" * 32
AI, AI_KEY = "agent", b"a" * 32
AI2, AI2_KEY = "agent2", b"b" * 32
EXEC, EXEC_KEY = "exec", b"e" * 32
START = 1_796_000_000_000  # 2026-11
PERIOD = "2026-11"


def task(kind="summarize", difficulty=1, risk=1, quality=3, sensitivity=0):
    return {"kind": kind, "difficulty": difficulty, "risk": risk, "quality": quality, "sensitivity": sensitivity}


class Clocks:
    def __init__(self):
        self.wall, self.mono = START, 1_000

    def tick(self, ms):
        self.wall += ms
        self.mono += ms


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = self.tmpdir()
        self.c = Clocks()
        self.nonces = itertools.count()
        self.keys = {OWNER: OWNER_KEY, AI: AI_KEY, AI2: AI2_KEY, EXEC: EXEC_KEY}
        self.q = self.open()
        self.q.bootstrap(OWNER, "hq")
        for who in (AI, AI2):
            self.admin("principal", id=who, kind="ai", unit="securities")
            self.admin("grant", principal=who, unit="securities", action="research", max_cost=10_000)
        self.admin("budget", unit="securities", period=PERIOD, cap=100_000)
        self.admin("principal", id=EXEC, kind="service", unit="hq")
        self.admin("policy", approval_actions=["trade"], auto_limit=100)
        self.admin("data_floor", unit="securities", action="research", sensitivity=0, risk=1)
        self.admin("budget", unit="_all", period=PERIOD, cap=1_000_000)
        self.admin("task_kind", kind="summarize", capabilities=["text"], deterministic_ok=False, base_calls=2)
        self.admin("task_kind", kind="tally", capabilities=["arith"], deterministic_ok=True, base_calls=1)
        self.resource("calc", kind="deterministic", caps=["arith"], quality=5, risk=3, data=2, cost=0)
        self.resource("sub", kind="subscription", caps=["text", "arith"], quality=3, risk=2, data=1, cost=0)
        self.resource("api", kind="api", caps=["text", "arith"], quality=5, risk=3, data=1, cost=20)
        self.w = self.worker()

    def worker(self, principal=EXEC, label="w", q=None):
        q = q or self.q
        n = self.nonce()
        args = {"label": label, "capacity": 8}
        return q.register_worker(principal, label, 8, n, sign(self.keys[principal], "worker", args, n, q.instance))

    def tmpdir(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        return d.name

    def open(self):
        q = Router(self.dir, keys=self.keys, owner=OWNER, clock=lambda: self.c.wall, monotonic=lambda: self.c.mono,
                   boot=lambda: "b")
        self.addCleanup(q.close)
        return q

    def wait(self, ms):
        while ms > 0:  # 워커 생존 신호를 보내며 시간을 보냄
            step = min(ms, 5_000)
            self.c.tick(step)
            self.q.heartbeat(self.w)
            ms -= step

    def nonce(self):
        return f"n{next(self.nonces)}"

    def admin(self, op, signer=OWNER, **args):
        n = self.nonce()
        return self.q.admin(signer, op, args, n, sign(self.keys[signer], op, args, n, self.q.instance))

    def resource(self, id, *, kind, caps, quality, risk, data, cost, window_ms=60_000, calls=100,
                 needs_approval=False, approved=True, model=None):
        self.admin("resource", id=id, kind=kind, provider="local" if kind == "deterministic" else "anthropic",
                   model=model or id, capabilities=caps, quality=quality, max_risk=risk, data_max=data,
                   cost_per_call=cost, window_ms=window_ms, calls_per_window=calls,
                   needs_approval=needs_approval, approved=approved)
        self.admin("bind", principal=EXEC, resource=id, bound=True)  # 시험 실행기는 모든 자원을 돌림

    def req(self, key="k", t=None, max_cost=1_000, requester=AI, action="research", value=1, q=None,
            allow_paid=True, **options):
        q = q or self.q
        t = t or task()
        n = self.nonce()
        args = Router.route_args(key, {"value": value}, "securities", action, t, max_cost, allow_paid, **options)
        sig = sign(self.keys[requester], "route", args, n, q.instance)
        return q.request_model(key, {"value": value}, requester=requester, unit="securities", action=action,
                               task=t, max_cost=max_cost, nonce=n, signature=sig, allow_paid=allow_paid, **options)

    def reroute(self, job, requester=AI):
        n = self.nonce()
        return self.q.reroute(job, requester=requester, nonce=n,
                              signature=sign(self.keys[requester], "reroute", {"job": job}, n, self.q.instance))

    def approve(self, job):
        a = self.q.db.execute("SELECT digest FROM authorizations WHERE job=?", (job,)).fetchone()
        version = self.q.db.execute("SELECT policy_version FROM control_state").fetchone()[0]
        expires = self.c.wall + 60_000
        args = {"job": job, "digest": a[0], "policy_version": version, "expires": expires}
        n = self.nonce()
        return self.q.approve(OWNER, job, expires, n, sign(OWNER_KEY, "approve", args, n, self.q.instance))

    def route(self, job):
        return self.q.explain(job)["resource"]

    def state(self, job):
        return self.q.db.execute("SELECT state FROM jobs WHERE id=?", (job,)).fetchone()[0]


class UnapprovedModel(Base):
    """성공 기준 1: 승인되지 않은 모델 실행 0."""

    def test_unapproved_resource_never_selected(self):
        self.resource("new", kind="subscription", caps=["text"], quality=5, risk=3, data=2, cost=0, approved=False)
        job, _ = self.req()
        self.assertNotEqual(self.route(job), "new")
        reasons = {c["id"]: c for c in self.q.explain(job)["reasons"]["candidates"]}
        self.assertEqual(reasons["new"]["excluded"], "not approved")

    def test_withdrawn_resource_not_run_or_renewed(self):
        job, _ = self.req()
        self.assertEqual(self.route(job), "sub")
        self.resource("sub", kind="subscription", caps=["text", "arith"], quality=3, risk=2, data=1, cost=0,
                      approved=False)
        self.assertIsNone(self.q.claim(self.w))
        self.assertEqual(self.state(job), "blocked")
        job2, _ = self.req("k2")  # 새 요청은 다른 자원으로
        self.assertEqual(self.route(job2), "api")

    def test_renew_stops_when_resource_withdrawn(self):
        job, _ = self.req()
        c = self.q.claim(self.w)
        self.assertEqual(c[0], job)
        self.resource("sub", kind="subscription", caps=["text", "arith"], quality=3, risk=2, data=1, cost=0,
                      approved=False)
        self.assertFalse(self.q.act(c, "renew"))

    def test_no_eligible_resource_is_denied_and_audited(self):
        with self.assertRaises(PermissionError):
            self.req(t=task(kind="unknown"))
        with self.assertRaises(PermissionError):
            self.req(t=task(quality=5, risk=3, sensitivity=2))  # 비밀 자료 + 고품질 → 받을 모델 없음
        denied = [json.loads(r[0])["reason"] for r in self.q.db.execute(
            "SELECT detail FROM audit WHERE op='request' AND decision='deny'")]
        self.assertIn("unknown task kind", denied)
        self.assertIn("no eligible resource", denied)


class ModelSwitchBypass(Base):
    """성공 기준 2: 모델 전환을 통한 정책 우회 0."""

    def test_route_swapped_in_db_is_denied(self):
        job, _ = self.req(t=task(quality=5, difficulty=5), max_cost=1_000)  # 200 > 자동 한도 → 사람 승인
        self.approve(job)
        self.q.db.execute("UPDATE routes SET resource='sub' WHERE job=?", (job,))  # 승인 뒤 모델 바꿔치기
        self.assertIsNone(self.q.claim(self.w))
        self.assertIn(self.q.db.execute("SELECT state FROM authorizations WHERE job=?", (job,)).fetchone()[0],
                      ("pending", "denied"))  # 맞지 않는 자원이면 pending, 맞는 자원이면 digest 불일치로 denied
        self.resource("api2", kind="api", caps=["text"], quality=5, risk=3, data=1, cost=1)
        job2, state = self.req("k2", t=task(quality=5, difficulty=5), max_cost=1_000)
        self.assertEqual((self.route(job2), state), ("api2", "authorized"))  # 1x10=10, 자동
        v = self.q.db.execute("SELECT version FROM resources WHERE id='api'").fetchone()[0]
        self.q.db.execute("UPDATE routes SET resource='api',resource_version=? WHERE job=?", (v, job2))  # 맞는 자원으로 바꿔치기
        self.assertIsNone(self.q.claim(self.w))
        self.assertEqual(self.q.db.execute("SELECT state FROM authorizations WHERE job=?", (job2,)).fetchone()[0],
                         "denied")

    def test_resource_change_after_route_needs_new_decision(self):
        job, _ = self.req()
        self.resource("sub", kind="subscription", caps=["text", "arith"], quality=3, risk=2, data=1, cost=0,
                      calls=50)  # 같은 자원이라도 줄이 바뀌면 버전이 오름
        self.assertIsNone(self.q.claim(self.w))
        self.assertEqual(self.q.db.execute("SELECT state FROM authorizations WHERE job=?", (job,)).fetchone()[0],
                         "pending")

    def test_reroute_drops_human_approval_and_rejudges(self):
        job, state = self.req(t=task(quality=5))  # api, 20x2=40 ≤ auto 100 → 자동
        self.assertEqual(state, "authorized")
        self.resource("api", kind="api", caps=["text", "arith"], quality=5, risk=3, data=1, cost=20,
                      needs_approval=True)
        self.assertIsNone(self.q.claim(self.w))  # 자원 줄이 바뀜 → pending
        self.resource("api2", kind="api", caps=["text"], quality=5, risk=3, data=1, cost=80)
        resource, state = self.reroute(job)
        self.assertEqual((resource, state), ("api", "pending"))  # 새 api 줄은 사람 승인 필요
        self.approve(job)
        self.assertEqual(self.q.claim(self.w)[0], job)

    def test_only_requester_reroutes_and_limit_holds(self):
        job, _ = self.req()
        with self.assertRaises(PermissionError):
            self.reroute(job, requester=AI2)  # 다른 AI 는 못 함
        for _ in range(MAX_REROUTES):
            self.reroute(job)
        with self.assertRaises(PermissionError):
            self.reroute(job)

    def test_requester_signature_covers_task_and_max_cost(self):
        t = task()
        n = self.nonce()
        args = Router.route_args("s", {"value": 1}, "securities", "research", t, 1_000, True)
        sig = sign(AI_KEY, "route", args, n, self.q.instance)
        with self.assertRaises(PermissionError):
            self.q.request_model("s", {"value": 1}, requester=AI, unit="securities", action="research",
                                 task=task(quality=5), max_cost=1_000, nonce=n, signature=sig, allow_paid=True)


class ApiCost(Base):
    """성공 기준 3: 승인되지 않은 API 비용 0."""

    def test_estimate_above_max_cost_denied(self):
        with self.assertRaises(PermissionError):
            self.req(t=task(quality=5), max_cost=39)  # api 20x2=40
        self.assertEqual(self.req("ok", t=task(quality=5), max_cost=40)[1], "authorized")

    def test_estimate_above_auto_limit_needs_human(self):
        job, state = self.req(t=task(quality=5, difficulty=5), max_cost=1_000)  # 20x10=200 > 100
        self.assertEqual(state, "pending")
        self.assertIsNone(self.q.claim(self.w))
        self.approve(job)
        self.assertEqual(self.q.claim(self.w)[0], job)
        self.assertEqual(self.q.budget("securities", PERIOD)["reserved"], 200)

    def test_resource_flag_and_high_risk_need_human(self):
        self.resource("api", kind="api", caps=["text", "arith"], quality=5, risk=3, data=1, cost=1,
                      needs_approval=True)
        self.assertEqual(self.req("a", t=task(quality=5))[1], "pending")
        self.assertEqual(self.req("b", t=task(risk=3))[1], "pending")

    def test_grant_limit_applies_to_estimate(self):
        self.admin("grant", principal=AI, unit="securities", action="research", max_cost=30)
        with self.assertRaises(PermissionError):
            self.req(t=task(quality=5))  # 40 > 권한 30

    def test_hq_total_budget_caps_all_units(self):
        self.admin("budget", unit="_all", period=PERIOD, cap=50)
        a, _ = self.req("a", t=task(quality=5))
        b, _ = self.req("b", t=task(quality=5))
        self.assertEqual(self.q.claim(self.w)[0], a)
        self.assertIsNone(self.q.claim(self.w))  # 40+40 > 50
        self.admin("budget", unit="_all", period=PERIOD, cap=100)
        self.assertEqual(self.q.claim(self.w)[0], b)


class Sensitivity(Base):
    """성공 기준 4: 민감정보 무단 전송 0."""

    def test_no_floor_means_secret(self):
        self.q.db.execute("DELETE FROM data_floor")
        with self.assertRaises(PermissionError):
            self.req()  # 비밀 취급 → 모델(data_max 1)은 못 받음
        job, _ = self.req("t", t=task(kind="tally"))
        self.assertEqual(self.route(job), "calc")  # 로컬 정형 코드는 받음

    def test_floor_overrides_lower_declaration(self):
        self.admin("data_floor", unit="securities", action="research", sensitivity=2, risk=1)
        with self.assertRaises(PermissionError):
            self.req(t=task(sensitivity=0))

    def test_declared_sensitivity_kept_above_floor(self):
        with self.assertRaises(PermissionError):
            self.req(t=task(sensitivity=2))


class Duplicates(Base):
    """성공 기준 5: 중복 실행·중복 비용 예약 0."""

    def test_same_key_same_job_and_route(self):
        a = self.req(t=task(quality=5))
        self.resource("api", kind="api", caps=["text", "arith"], quality=5, risk=3, data=1, cost=1)
        self.assertEqual(self.req(t=task(quality=5)), a)  # 자원 줄이 바뀌어도 같은 키는 첫 경로 그대로
        self.assertEqual(self.q.db.execute("SELECT count(*) FROM routes").fetchone()[0], 1)

    def test_two_connections_claim_once_and_reserve_once(self):
        job, _ = self.req(t=task(quality=5))
        other = self.open()
        w2 = self.worker(label="w2", q=other)
        first, second = self.q.claim(self.w), other.claim(w2)
        self.assertEqual([c for c in (first, second) if c], [first or second])
        self.assertEqual(self.q.db.execute("SELECT count(*) FROM reservations WHERE job=?", (job,)).fetchone()[0], 1)
        self.assertEqual(self.q.budget("securities", PERIOD)["reserved"], 40)


class NoInfiniteRetry(Base):
    """성공 기준 6: 무한 재시도 0."""

    def test_circuit_opens_and_defers_without_spending_attempts(self):
        jobs = [self.req(f"f{i}")[0] for i in range(4)]
        for _ in range(3):
            c = self.q.claim(self.w)
            self.q.act(c, "fail", cost=0)
            self.c.tick(10)
        before = self.q.db.execute("SELECT attempt FROM jobs WHERE id=?", (jobs[3],)).fetchone()[0]
        self.assertIsNone(self.q.claim(self.w))  # 회로 열림 → 미룸
        self.assertEqual(self.q.db.execute("SELECT attempt FROM jobs WHERE id=?", (jobs[3],)).fetchone()[0], before)
        self.wait(COOLDOWN_MS + 1)
        self.assertEqual(self.q.claim(self.w)[0], jobs[3])

    def test_retries_bounded_by_attempt_budget(self):
        job, _ = self.req(max_attempts=2)
        for _ in range(2):
            c = self.q.claim(self.w)
            self.assertEqual(c[0], job)
            self.q.act(c, "retry", cost=0)
            self.c.tick(5_000)  # 재시도 대기 시간
        self.assertEqual(self.state(job), "failed")
        self.assertIsNone(self.q.claim(self.w))

    def test_window_defers_and_other_work_proceeds(self):
        self.resource("sub", kind="subscription", caps=["text", "arith"], quality=3, risk=2, data=1, cost=0,
                      calls=2)
        a, _ = self.req("a")
        b, _ = self.req("b")  # 같은 창에서 2회 다 씀 → b 는 미룸 (요청 시점엔 아직 안 씀 → 같은 sub)
        t, _ = self.req("t", t=task(kind="tally"))
        self.assertEqual(self.q.claim(self.w)[0], a)
        self.assertEqual(self.q.claim(self.w)[0], t)  # b 가 줄 앞을 막지 않음
        self.assertIsNone(self.q.claim(self.w))
        self.wait(60_000)
        self.assertEqual(self.q.claim(self.w)[0], b)


class Traceable(Base):
    """성공 기준 7: 모델 선택 근거 추적 가능 + 선택 규칙."""

    def test_explain_lists_every_candidate(self):
        job, _ = self.req()
        info = self.q.explain(job)
        ids = {c["id"] for c in info["reasons"]["candidates"]}
        self.assertEqual(ids, {"calc", "sub", "api"})
        self.assertEqual(info["reasons"]["chosen"], "sub")
        self.assertTrue(self.q.db.execute("SELECT 1 FROM audit WHERE op='route' AND job=?", (job,)).fetchone())

    def test_deterministic_code_preferred_when_possible(self):
        job, _ = self.req(t=task(kind="tally", quality=1))
        self.assertEqual(self.route(job), "calc")
        reasons = {c["id"]: c for c in self.q.explain(job)["reasons"]["candidates"]}
        self.assertEqual(reasons["sub"]["excluded"], "deterministic code preferred")

    def test_quality_and_success_rate_steer_choice(self):
        self.assertEqual(self.route(self.req("q", t=task(quality=5))[0]), "api")
        self.resource("sub2", kind="subscription", caps=["text"], quality=3, risk=2, data=1, cost=0)
        for i in range(3):  # sub 은 실패, 같은 값의 sub2 가 다음에 뽑힘
            job, _ = self.req(f"x{i}")
            c = self.q.claim(self.w)
            self.q.act(c, "fail", cost=0)
            self.c.tick(10)
        self.assertEqual(self.route(self.req("y")[0]), "sub2")
        stats = {(s["resource"], s["kind"]): s for s in self.q.evaluate()}
        self.assertEqual(stats[("sub", "summarize")]["success_pm"], 0)

    def test_only_hq_registers_resources(self):
        self.admin("principal", id="lead", kind="human", unit="securities")
        self.keys["lead"] = b"l" * 32
        self.q._keys["lead"] = b"l" * 32
        with self.assertRaises(PermissionError):
            n = self.nonce()
            args = {"id": "rogue", "kind": "api", "provider": "x", "model": "m", "capabilities": ["text"],
                    "quality": 5, "max_risk": 3, "data_max": 2, "cost_per_call": 0, "window_ms": 1,
                    "calls_per_window": 1, "needs_approval": False, "approved": True}
            self.q.admin("lead", "resource", args, n, sign(b"l" * 32, "resource", args, n, self.q.instance))


class Regression(Base):
    """성공 기준 8: Phase 1·2 회귀 — 라우터 아닌 요청과 긴급 중단·멈춤도 그대로."""

    def test_kill_stops_routed_work(self):
        self.req()
        self.q.kill(AI, "stop")
        self.assertIsNone(self.q.claim(self.w))
        with self.assertRaises(PermissionError):
            self.req("k2")

    def test_complete_settles_cost(self):
        job, _ = self.req(t=task(quality=5))
        c = self.q.claim(self.w)
        self.q.act(c, "complete", 7, cost=30, calls=2)
        b = self.q.budget("securities", PERIOD)
        self.assertEqual((b["reserved"], b["spent"]), (0, 30))
        self.assertTrue(self.q.verify_audit())



class VerifierRound1(Base):
    """독립 검증 1차 결함 재발 방지 (2026-12-06)."""

    def test_reroute_cannot_release_unknown_cost_hold(self):
        job, _ = self.req()
        c = self.q.claim(self.w)
        self.q.act(c, "retry")  # 비용 모름 → 보류
        self.assertEqual(self.reroute(job)[1], "pending")
        self.assertIsNone(self.q.claim(self.w))

    def test_reroute_respects_signed_max_cost(self):
        job, _ = self.req(max_cost=0)
        self.assertEqual(self.route(job), "sub")
        self.resource("sub", kind="subscription", caps=["text", "arith"], quality=3, risk=2, data=1, cost=0,
                      approved=False)
        with self.assertRaises(PermissionError):
            self.reroute(job)  # api 는 40 > 0

    def test_router_refuses_unrouted_requests(self):
        with self.assertRaises(PermissionError):
            self.q.request("raw", {"value": 1}, requester=AI, unit="securities", action="research", cost=0,
                           nonce="x", signature="y")

    def test_raised_floor_enforced_at_claim(self):
        job, _ = self.req()
        self.admin("data_floor", unit="securities", action="research", sensitivity=2, risk=1)
        self.assertIsNone(self.q.claim(self.w))
        self.assertEqual(self.state(job), "blocked")

    def test_same_key_different_task_or_max_cost_conflicts(self):
        self.req()
        with self.assertRaises(PermissionError):
            self.req(t=task(sensitivity=2))
        with self.assertRaises(PermissionError):
            self.req(max_cost=5)

    def test_many_failures_do_not_break_selection(self):
        self.q.db.execute("INSERT INTO resource_stats VALUES('sub','summarize',100000,0,0)")
        self.q.db.execute("INSERT INTO resource_stats VALUES('api','summarize',100000,0,0)")
        self.req()

    def test_risk_floor_applies(self):
        self.admin("data_floor", unit="securities", action="research", sensitivity=0, risk=3)
        self.assertEqual(self.req(t=task(risk=1))[1], "pending")  # 위험 3 하한 → 사람 승인

    def test_paid_route_needs_hq_total_budget(self):
        self.q.db.execute("DELETE FROM unit_budgets WHERE unit='_all'")
        job, _ = self.req(t=task(quality=5))
        self.assertIsNone(self.q.claim(self.w))
        self.admin("budget", unit="_all", period=PERIOD, cap=1_000)
        self.assertEqual(self.q.claim(self.w)[0], job)

    def test_identical_resource_registration_keeps_version(self):
        job, _ = self.req()
        self.resource("sub", kind="subscription", caps=["text", "arith"], quality=3, risk=2, data=1, cost=0)
        self.assertEqual(self.q.claim(self.w)[0], job)



class VerifierRound2(Base):
    """독립 검증 2차 결함 재발 방지 (2026-12-06)."""

    def bump_sub(self, calls):
        self.resource("sub", kind="subscription", caps=["text", "arith"], quality=3, risk=2, data=1, cost=0,
                      calls=calls)

    def test_phase2_controller_cannot_use_router_db(self):
        job, _ = self.req()
        ctl = Controller(self.dir, keys=self.keys, owner=OWNER, clock=lambda: self.c.wall,
                         monotonic=lambda: self.c.mono, boot=lambda: "b")
        self.addCleanup(ctl.close)
        self.assertIsNone(ctl.claim(ctl.register("old")))
        with self.assertRaises(PermissionError):
            ctl.request("raw", {"value": 1}, requester=AI, unit="securities", action="research", cost=0,
                        nonce="z1", signature="x")
        self.assertEqual(self.q.claim(self.w)[0], job)  # 라우터 작업은 멀쩡함

    def test_hq_edits_do_not_strand_work(self):
        job, _ = self.req()
        for calls in range(50, 50 + MAX_REROUTES + 2):
            self.bump_sub(calls)
            self.reroute(job)  # HQ 편집 때문에 강제된 다시 고르기는 횟수에 안 셈
        self.assertEqual(self.q.claim(self.w)[0], job)

    def test_approve_refused_while_route_invalid_and_hq_can_reroute(self):
        job, _ = self.req(t=task(quality=5, difficulty=5))  # 200 → 사람 승인
        self.resource("api", kind="api", caps=["text", "arith"], quality=5, risk=3, data=1, cost=20, calls=99)
        with self.assertRaises(PermissionError):
            self.approve(job)
        self.reroute(job, requester=OWNER)  # 요청자가 없어도 본사가 고칠 수 있음
        self.approve(job)
        self.assertEqual(self.q.claim(self.w)[0], job)

    def test_hq_adopts_pre_router_job(self):
        self.q._admitting = True  # 라우터 이전 Phase 2 요청을 흉내: 인가만 있고 경로 없음
        job = self.q.submit("old", {"value": 1})
        self.q._admitting = False
        self.q.db.execute("""INSERT INTO authorizations(job,requester,unit,action,cost,digest,policy_version,state)
            VALUES(?,?,?,?,?,?,?,'authorized')""", (job, AI, "securities", "research", 0, "x", 1))
        self.assertIsNone(self.q.claim(self.w))  # 경로 없음 → 실행 안 함
        resource, state = self.admin("adopt", job=job, task=task(), max_cost=100, allow_paid=True)
        self.assertEqual((resource, state), ("sub", "authorized"))
        self.assertEqual(self.q.claim(self.w)[0], job)

    def test_task_kind_change_rechecked(self):
        job, _ = self.req()
        self.admin("task_kind", kind="summarize", capabilities=["text"], deterministic_ok=False, base_calls=50)
        self.assertIsNone(self.q.claim(self.w))
        self.reroute(job)
        self.assertEqual(self.q.explain(job)["calls"], 50)

    def test_reroute_keeps_human_for_rerun_after_unknown_cost(self):
        self.resource("api2", kind="api", caps=["text"], quality=5, risk=3, data=1, cost=21)
        job, _ = self.req(t=task(quality=5))
        c = self.q.claim(self.w)
        self.q.act(c, "retry")  # 비용 모름
        g = self.q.db.execute("SELECT generation FROM reservations WHERE job=? AND state='unknown'", (job,)).fetchone()[0]
        self.admin("reconcile", job=job, generation=g, actual=40)
        self.approve(job)
        self.resource("api", kind="api", caps=["text", "arith"], quality=5, risk=3, data=1, cost=20, approved=False)
        self.assertEqual(self.reroute(job)[1], "pending")

    def test_clock_reconcile_clamps_circuit(self):
        for i in range(3):
            self.req(f"f{i}")
        for _ in range(3):
            c = self.q.claim(self.w)
            self.q.act(c, "fail", cost=0)
            self.c.tick(10)
        self.c.wall -= 10 * 86_400_000  # 벽시계가 10일 뒤로
        self.q.clock_status()  # 멈춤
        self.c.tick(1_000)
        self.q.clock_status()  # 안정 시작
        self.c.tick(6_000)
        self.assertTrue(self.admin("resume_clock", request="r1"))
        until = self.q.db.execute("SELECT open_until FROM resource_health WHERE resource='sub'").fetchone()[0]
        self.assertLessEqual(until, self.c.wall + COOLDOWN_MS)

    def test_unsigned_submit_refused_and_conflict_audited(self):
        with self.assertRaises(PermissionError):
            self.q.submit("squat", {"value": 9})
        self.req("k")
        with self.assertRaises(PermissionError):
            self.req("k", max_cost=5)
        self.assertTrue(self.q.db.execute("""SELECT 1 FROM audit WHERE op='request' AND decision='deny'
            AND json_extract(detail,'$.reason')='idempotency key conflict'""").fetchone())


if __name__ == "__main__":
    unittest.main()
