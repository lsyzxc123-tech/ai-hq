"""Gemini 공급자 × 기존 모델 라우터 호환성 시험 (합성, 2026-12-30).

기존 hq_core/router.py 를 한 줄도 고치지 않고, 서명된 resource·task_kind 줄만으로 Gemini 를 등록해 선택·승인·장애·비용
동작을 시험한다. 호출은 Mock 공급자 + 격리 어댑터. 출처: SIMULATED. 라우터 기존 시험(tests/test_hq_router.py)은 따로 돈다.
"""
import unittest

from hq_core.router import COOLDOWN_MS
from prototype.gemini.adapter import Approval, GeminiAdapter, GeminiConfig, GeminiRequest, OK
from prototype.gemini.cost_policy import CostPolicy, Limits, estimate_micro, video_input_tokens
from prototype.gemini.mock_provider import MockProvider
from tests.test_hq_router import AI, Base, EXEC, PERIOD, task

FLASH, PRO = "gemini_flash", "gemini_pro"
FLASH_MODEL, PRO_MODEL = "gemini-3.1-flash-lite", "gemini-3.1-pro-preview"


class GeminiBase(Base):
    def setUp(self):
        super().setUp()
        self.admin("task_kind", kind="video_review", capabilities=["video"], deterministic_ok=False, base_calls=1)
        self.admin("task_kind", kind="cross_check", capabilities=["text"], deterministic_ok=False, base_calls=1)

    def gem(self, rid=FLASH, model=FLASH_MODEL, *, cost=30, approved=True, data=0, risk=2, quality=3,
            caps=("text", "image", "audio", "video"), needs_approval=True):
        # 비용 칸은 micro-USD 와 같은 정수 단위라는 가정(UNKNOWN 이면 0 이 아니라 등록 안 함). api 줄에 0 은 라우터가 거부한다.
        self.admin("resource", id=rid, kind="api", provider="google", model=model, capabilities=list(caps),
                   quality=quality, max_risk=risk, data_max=data, cost_per_call=cost, window_ms=60_000,
                   calls_per_window=100, needs_approval=needs_approval, approved=approved)
        self.admin("bind", principal=EXEC, resource=rid, bound=True)

    def vtask(self, **kw):
        return task(kind="video_review", quality=kw.pop("quality", 2), **kw)

    def run_via_adapter(self, claim, provider, *, usage=20):
        """실행기 흉내: 라우터가 정한 자원 정보로 어댑터를 부르고 결과를 라우터에 보고한다."""
        route = self.q.explain(claim[0])
        res = self.q.db.execute("SELECT model FROM resources WHERE id=?", (route["resource"],)).fetchone()
        cfg = GeminiConfig(enabled=True, approved_models=(res["model"],), allow_external_upload=True)
        pol = CostPolicy(Limits(allow_free_tier=True, free_calls_remaining=5))
        ad = GeminiAdapter(provider, cfg, pol, clock=lambda: 1000.0)
        rq = GeminiRequest(f"job{claim[0]}", f"t{claim[0]}", "video", 0, res["model"], mime="video/mp4",
                           input_bytes=1000, input_tokens=video_input_tokens(30), max_output_tokens=500,
                           approval=Approval("a", res["model"], 5000.0, f"t{claim[0]}"), capabilities=("video",))
        return route, ad.invoke(rq)

    def open_circuit(self, resource_hint=None, n=3):
        for i in range(n):
            j, _ = self.req(f"x{i}", t=self.vtask())
            self.approve(j) if self.state(j) == "blocked" else None
            c = self.q.claim(self.w)
            self.q.act(c, "fail", cost=0)
            self.c.tick(10)


class Registration(GeminiBase):
    def test_signed_rows_only_gemini_takes_video(self):
        self.gem()
        job, state = self.req(t=self.vtask(), max_cost=100)
        self.assertEqual(self.route(job), FLASH)
        self.assertEqual(state, "pending")          # needs_approval=True 라 사람 승인 전엔 안 돈다
        self.assertIsNone(self.q.claim(self.w))
        self.approve(job)
        claim = self.q.claim(self.w)
        route, resp = self.run_via_adapter(claim, MockProvider(usage_micro=20))
        self.assertEqual(resp.response_status, OK)
        self.assertTrue(self.q.act(claim, "complete", 1, cost=route["estimate"], calls=route["calls"]))
        self.assertEqual(self.state(job), "succeeded")

    def test_unapproved_gemini_never_selected(self):
        self.gem(approved=False)
        with self.assertRaises(PermissionError):
            self.req(t=self.vtask())

    def test_data_above_floor_excluded(self):
        self.gem(data=0)
        with self.assertRaises(PermissionError):
            self.req(t=self.vtask(sensitivity=1))     # 내부 자료는 data_max 0 인 Gemini 에 못 간다

    def test_no_data_floor_means_secret(self):
        self.gem()
        self.admin("grant", principal=AI, unit="securities", action="unfloored", max_cost=1000)
        with self.assertRaises(PermissionError):
            self.req(t=self.vtask(), action="unfloored")   # 하한 없음 = 비밀로 취급 → Gemini 제외

    def test_paid_not_allowed_excludes_gemini(self):
        self.gem()
        with self.assertRaises(PermissionError):
            self.req(t=self.vtask(), allow_paid=False)

    def test_unverified_price_row_rejected(self):
        self.gem(cost=0)                                 # 가격 미확인 줄 = 'cost unverified'
        with self.assertRaises(PermissionError):
            self.req(t=self.vtask())

    def test_capability_and_quality_limits(self):
        self.gem(caps=("text",))                         # 영상 능력 없음
        with self.assertRaises(PermissionError):
            self.req(t=self.vtask())
        self.gem(caps=("text", "video"), quality=2)
        with self.assertRaises(PermissionError):
            self.req(t=self.vtask(quality=4))


class T14_ProviderOutage(GeminiBase):
    def test_outage_reroutes_to_other_gemini_model(self):
        self.gem(FLASH, FLASH_MODEL, cost=30)
        job, _ = self.req("job", t=self.vtask(), max_cost=100)
        self.assertEqual(self.route(job), FLASH)
        self.gem(PRO, PRO_MODEL, cost=60, quality=5)
        self.gem(FLASH, FLASH_MODEL, cost=30, approved=False)  # 대표/본사가 flash 를 끔(공급자 장애 대응)
        self.assertIsNone(self.q.claim(self.w))           # 경로 무효 → 안 돌고 막힘
        self.assertEqual(self.state(job), "blocked")
        res = self.reroute(job)
        self.assertEqual(res[0], PRO)
        self.assertEqual(res[1], "pending")               # 승인은 이어지지 않는다


class T15_BothDown(GeminiBase):
    def test_claude_and_gemini_both_open_defer_without_attempts(self):
        self.gem(caps=("text", "video"), cost=5, needs_approval=False, risk=3)
        for i in range(3):   # Claude 구독 경로(sub)만 쓰는 실패 3회 → sub 회로 열림
            self.req(f"s{i}", t=task(kind="cross_check", quality=2), allow_paid=False, max_cost=100)
        for i in range(3):   # Gemini 만 영상을 하므로 영상 실패 3회 → gemini 회로 열림
            self.req(f"g{i}", t=self.vtask(), max_cost=100)
        for _ in range(6):
            self.q.act(self.q.claim(self.w), "fail", cost=0)
            self.c.tick(10)
        # 남은 Claude 종량 API 줄도 내려서 '둘 다 장애'를 만든다(안 내리면 라우터가 사람 승인이 필요한 유료 경로로 넘어간다 — 그것도 올바른 동작).
        self.resource("api", kind="api", caps=["text", "arith"], quality=5, risk=3, data=1, cost=20, approved=False)
        job, _ = self.req("both", t=task(kind="cross_check", quality=2), max_cost=200)
        attempt = self.q.db.execute("SELECT attempt FROM jobs WHERE id=?", (job,)).fetchone()[0]
        self.assertIsNone(self.q.claim(self.w))          # 둘 다 막힘 → 미룸, 아무도 안 돎
        self.assertEqual(self.q.db.execute("SELECT attempt FROM jobs WHERE id=?", (job,)).fetchone()[0], attempt)
        trace = {c["id"]: c for c in self.q.explain(job)["reasons"]["candidates"] if "available" in c}
        self.assertFalse(trace["sub"]["available"] or trace[FLASH]["available"])
        self.wait(COOLDOWN_MS + 1)
        self.assertEqual(self.q.claim(self.w)[0], job)   # 식으면 돌아옴

    def test_both_withdrawn_fails_closed(self):
        self.gem(caps=("text",), approved=False)
        self.resource("sub", kind="subscription", caps=["text", "arith"], quality=3, risk=2, data=1, cost=0,
                      approved=False)
        self.resource("api", kind="api", caps=["text", "arith"], quality=5, risk=3, data=1, cost=20, approved=False)
        with self.assertRaises(PermissionError):
            self.req(t=task(kind="cross_check", quality=2))


class T16_Circuit(GeminiBase):
    def test_three_failures_open_gemini_circuit_then_recover(self):
        self.gem(needs_approval=False, risk=3, cost=5)
        jobs = []
        for i in range(4):
            jobs.append(self.req(f"v{i}", t=self.vtask(), max_cost=100)[0])
        for _ in range(3):
            c = self.q.claim(self.w)
            self.q.act(c, "fail", cost=0)
            self.c.tick(10)
        self.assertIsNone(self.q.claim(self.w))          # 회로 열림
        self.wait(COOLDOWN_MS + 1)
        self.assertEqual(self.q.claim(self.w)[0], jobs[3])


class T17_RerouteKeepsCostCap(GeminiBase):
    def test_reroute_cannot_exceed_original_max_cost(self):
        self.gem(FLASH, FLASH_MODEL, cost=30)
        job, _ = self.req("cap", t=self.vtask(), max_cost=40)
        self.gem(PRO, PRO_MODEL, cost=60, quality=5)
        self.gem(FLASH, FLASH_MODEL, cost=30, approved=False)
        with self.assertRaises(PermissionError) as ctx:
            self.reroute(job)
        self.assertIn("max_cost", str(ctx.exception))    # 처음 서명한 상한 40 을 넘는 60 으로는 못 감
        self.assertEqual(self.route(job), FLASH)


class T18_ModelChangeReapproval(GeminiBase):
    def test_model_swap_invalidates_approval(self):
        self.gem(FLASH, FLASH_MODEL, cost=30)
        job, _ = self.req("m", t=self.vtask(), max_cost=100)
        self.approve(job)
        self.gem(FLASH, PRO_MODEL, cost=30)              # 같은 자원 줄의 모델 이름만 바뀜 → 버전 올라감
        self.assertIsNone(self.q.claim(self.w))          # 승인 뒤 모델 바꿔치기 거부
        with self.assertRaises(PermissionError) as ctx:
            self.approve(job)
        self.assertIn("reroute first", str(ctx.exception))
        res = self.reroute(job)
        self.assertEqual(res[1], "pending")              # 다시 사람 승인 필요


class UnknownCost(GeminiBase):
    def test_unknown_cost_report_freezes_unit(self):
        """비용을 못 확정하면(0 으로 쓰지 않고 None) 라우터가 그 계열사를 얼린다."""
        self.gem(needs_approval=False, risk=3, cost=5)
        j1, _ = self.req("u1", t=self.vtask(), max_cost=100)
        j2, _ = self.req("u2", t=self.vtask(), max_cost=100)
        c = self.q.claim(self.w)
        route = self.q.explain(c[0])
        self.q.act(c, "complete", 1, cost=None, calls=route["calls"])
        self.assertIsNone(self.q.claim(self.w))          # 같은 계열사의 다음 호출이 막힘
        frozen = self.q.db.execute("SELECT frozen FROM unit_budgets WHERE unit='securities' AND period=?",
                                   (PERIOD,)).fetchone()[0]
        self.assertTrue(frozen)


class T19_Kill(GeminiBase):
    def test_router_kill_stops_gemini_work(self):
        self.gem(needs_approval=False, risk=3, cost=5)
        job, _ = self.req("k", t=self.vtask(), max_cost=100)
        self.q.kill(AI, "stop")
        self.assertIsNone(self.q.claim(self.w))


if __name__ == "__main__":
    unittest.main()
