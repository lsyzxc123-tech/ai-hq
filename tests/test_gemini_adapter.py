"""Gemini 격리 어댑터·비용 통제 시험 (합성·Mock 전용, 2026-12-30). 실제 네트워크·실제 비용 0.

출처 표시: 전부 SIMULATED(가상 응답). 실제 Gemini 성능·실제 단가 적용 결과를 검증하지 않는다.
필수 합성 시험 20개 중 01~13·16·19·20 이 여기, 14·15·17·18 은 test_gemini_router_integration.py(실제 Router 사용).
"""
import socket
import threading
import unittest
from unittest import mock

from prototype.gemini.adapter import (
    Approval, GeminiAdapter, GeminiConfig, GeminiRequest, GeminiSdkProvider, OK, DISABLED, KILLED, NETWORK_DISABLED,
    MODEL_NOT_APPROVED, APPROVAL_REQUIRED, APPROVAL_EXPIRED, DATA_BLOCKED, UNSUPPORTED_INPUT, INPUT_TOO_LARGE,
    COST_BLOCKED, DUPLICATE, CIRCUIT_OPEN, TIMEOUT, PROVIDER_ERROR, INVALID_OUTPUT, PENDING_COST, STATUSES)
from prototype.gemini.cost_policy import (CostDenied, CostPolicy, Limits, UNKNOWN, estimate_micro, video_input_tokens,
                                          COMMITTED, PENDING, RELEASED)
from prototype.gemini.mock_provider import MockProvider

MODEL = "gemini-3.1-flash-lite"


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def open_cfg(**kw):
    base = dict(enabled=True, approved_models=(MODEL,), allow_external_upload=True)
    base.update(kw)
    return GeminiConfig(**base)


def req(rid="r1", *, model=MODEL, cls=0, itype="video", mime="video/mp4", size=1_000_000, tier=None,
        approval="ok", clock=None, seconds=60):
    tid = "t-" + rid
    ap = Approval("a1", model, (clock() if clock else 1000.0) + 3600, tid) if approval == "ok" else approval
    return GeminiRequest(request_id=rid, task_id=tid, input_type=itype, data_classification=cls, model=model,
                         mime=mime, input_bytes=size, input_tokens=video_input_tokens(seconds),
                         max_output_tokens=2000, approval=ap, tier_hint=tier, capabilities=(itype,))


def free_policy(n=5, **kw):
    return CostPolicy(Limits(allow_free_tier=True, free_calls_remaining=n, **kw))


def credit_policy(balance, cap_usd=1, **kw):
    return CostPolicy(Limits(allow_paid_api=True, max_credit_usage_usd=cap_usd, credit_balance_micro=balance, **kw))


def paid_cfg(**kw):
    return open_cfg(allow_paid_api=True, max_credit_usage_usd=5, **kw)


def adapter(provider=None, cfg=None, policy=None, clock=None, **kw):
    return GeminiAdapter(provider or MockProvider(), cfg or open_cfg(), policy or free_policy(), clock=clock or Clock(),
                         **kw)


class Defaults(unittest.TestCase):
    def test_defaults_all_closed(self):
        c = GeminiConfig()
        self.assertFalse(any([c.enabled, c.allow_network, c.allow_paid_api, c.allow_private_data,
                              c.allow_external_upload, c.allow_automatic_fallback]))
        self.assertEqual((c.max_cash_cost_usd, c.max_credit_usage_usd), (0, 0))
        lim = Limits()
        self.assertEqual(lim.credit_balance_micro, UNKNOWN)
        self.assertEqual(lim.max_cash_micro, 0)

    def test_sdk_provider_never_runs(self):
        a = GeminiAdapter(GeminiSdkProvider(), open_cfg(), free_policy(), clock=Clock())
        self.assertEqual(a.invoke(req()).response_status, NETWORK_DISABLED)  # allow_network 꺼짐
        with self.assertRaises(NotImplementedError):
            GeminiSdkProvider().generate(req())

    def test_response_has_all_contract_fields(self):
        r = adapter().invoke(req())
        d = r.to_dict()
        for k in ("request_id task_id provider model capabilities input_type data_classification estimated_cost "
                  "actual_cost credit_usage latency response_status output error_type retry_count approval_status "
                  "evidence_reference").split():
            self.assertIn(k, d)
        self.assertIn(r.response_status, STATUSES)


class T01_Disabled(unittest.TestCase):
    def test_disabled_rejects_without_touching_provider(self):
        p = MockProvider()
        a = adapter(p, GeminiConfig())  # 기본값: enabled False
        r = a.invoke(req())
        self.assertEqual(r.response_status, DISABLED)
        self.assertEqual(p.calls, [])
        self.assertEqual(a.provider_calls, 0)


class T02_Normal(unittest.TestCase):
    def test_synthetic_video_request(self):
        p = MockProvider(usage_micro=2_000, latency=1.2)
        a = adapter(p)
        r = a.invoke(req())
        self.assertEqual(r.response_status, OK)
        self.assertEqual(r.cost_path, "free")
        self.assertEqual(r.actual_cost, 0)  # 무료 경로: 현금·크레딧 0
        self.assertEqual(r.credit_usage, 0)
        self.assertEqual(r.latency, 1.2)
        self.assertEqual(r.approval_status, "approved")
        self.assertTrue(r.evidence_reference.startswith("sha256:"))
        self.assertEqual(r.source, "SIMULATED")
        self.assertEqual(len(p.calls), 1)


class CreditPath(unittest.TestCase):
    def test_credit_usage_recorded_separately_from_cash(self):
        pol = credit_policy(5_000_000)
        r = adapter(MockProvider(usage_micro=3_000), paid_cfg(), policy=pol).invoke(req())
        self.assertEqual((r.response_status, r.cost_path, r.credit_usage, r.actual_cost), (OK, "credit", 3_000, 3_000))
        snap = pol.snapshot()
        self.assertEqual((snap["credit_spent_micro"], snap["cash_spent_micro"]), (3_000, 0))


class T03_FreeExhausted(unittest.TestCase):
    def test_no_automatic_switch_to_paid(self):
        pol = CostPolicy(Limits(allow_free_tier=True, free_calls_remaining=1, allow_paid_api=True,
                                max_credit_usage_usd=5, credit_balance_micro=5_000_000))
        a = adapter(policy=pol)
        self.assertEqual(a.invoke(req("r1", tier="free")).response_status, OK)
        r = a.invoke(req("r2", tier="free"))
        self.assertEqual(r.response_status, COST_BLOCKED)
        self.assertIn("free quota exhausted", r.error_type)
        self.assertEqual(pol.snapshot()["credit_spent_micro"], 0)


class T04_CreditShort(unittest.TestCase):
    def test_credit_balance_insufficient(self):
        est = estimate_micro(MODEL, video_input_tokens(60), 2000)
        a = adapter(policy=credit_policy(est - 1))
        r = a.invoke(req())
        self.assertEqual(r.response_status, COST_BLOCKED)

    def test_credit_balance_unverified_blocks_paid(self):
        a = adapter(policy=CostPolicy(Limits(allow_paid_api=True, max_credit_usage_usd=5)))  # 잔액 UNKNOWN
        r = a.invoke(req())
        self.assertEqual(r.response_status, COST_BLOCKED)
        self.assertEqual(a.provider_calls, 0)

    def test_credit_never_exceeds_monthly_cap(self):
        pol = credit_policy(10_000_000, cap_usd=0.005)  # $0.005 = 5,000 micro
        a = adapter(policy=pol)
        est = estimate_micro(MODEL, video_input_tokens(60), 2000)
        self.assertGreater(est, 5_000)
        self.assertEqual(a.invoke(req()).response_status, COST_BLOCKED)


class T05_CostUnknown(unittest.TestCase):
    def test_unknown_price_model_blocked(self):
        cfg = open_cfg(approved_models=("gemini-future-x",))
        a = adapter(cfg=cfg, policy=credit_policy(5_000_000))
        r = a.invoke(req(model="gemini-future-x"))
        self.assertEqual(r.response_status, COST_BLOCKED)
        self.assertEqual(r.estimated_cost, UNKNOWN)

    def test_usage_missing_is_pending_not_zero(self):
        p = MockProvider(["no_usage"])
        pol = free_policy()
        a = adapter(p, policy=pol)
        r = a.invoke(req())
        self.assertEqual(r.response_status, PENDING_COST)
        self.assertEqual(r.actual_cost, UNKNOWN)
        self.assertEqual(pol.state_of("r1"), PENDING)
        # 같은 요청 재호출 금지
        r2 = a.invoke(req())
        self.assertEqual(r2.response_status, DUPLICATE)
        self.assertEqual(len(p.calls), 1)
        self.assertEqual(r2.error_type, "duplicate_of_pending_cost")


class T06_Timeout(unittest.TestCase):
    def test_timeout_is_pending_and_no_auto_retry(self):
        p = MockProvider(["timeout", "ok"])
        pol = credit_policy(5_000_000)
        a = adapter(p, paid_cfg(), policy=pol)
        r = a.invoke(req())
        self.assertEqual(r.response_status, TIMEOUT)
        self.assertEqual(r.actual_cost, UNKNOWN)
        self.assertEqual(r.retry_count, 0)
        self.assertEqual(pol.state_of("r1"), PENDING)
        a.invoke(req())  # 재시도해도 공급자에 안 간다
        self.assertEqual(len(p.calls), 1)
        self.assertGreater(pol.snapshot()["credit_held_micro"], 0)  # 예약액은 풀리지 않고 계속 센다

    def test_reconcile_requires_evidence(self):
        pol = credit_policy(5_000_000)
        a = adapter(MockProvider(["timeout"]), paid_cfg(), policy=pol)
        a.invoke(req())
        with self.assertRaises(ValueError):
            pol.reconcile("r1", 1_000, evidence=" ")
        pol.reconcile("r1", 1_000, evidence="billing line 2026-12")
        self.assertEqual(pol.state_of("r1"), COMMITTED)
        self.assertEqual(pol.snapshot()["credit_spent_micro"], 1_000)


class T07_InvalidOutput(unittest.TestCase):
    def test_garbage_response_rejected_but_cost_recorded(self):
        pol = free_policy()
        r = adapter(MockProvider(["invalid"]), policy=pol).invoke(req())
        self.assertEqual(r.response_status, INVALID_OUTPUT)
        self.assertIsNone(r.output)
        self.assertEqual(pol.state_of("r1"), COMMITTED)

    def test_custom_validator(self):
        import json

        def ok(out):
            try:
                return isinstance(json.loads(out), dict)
            except Exception:
                return False
        a = adapter(MockProvider([("output", "not json")]), output_validator=ok)
        self.assertEqual(a.invoke(req()).response_status, INVALID_OUTPUT)

    def test_validator_exception_means_invalid(self):
        def boom(out):
            raise RuntimeError("x")
        self.assertEqual(adapter(output_validator=boom).invoke(req()).response_status, INVALID_OUTPUT)


class T08_T09_Input(unittest.TestCase):
    def test_unsupported_mime(self):
        p = MockProvider()
        r = adapter(p).invoke(req(mime="video/x-matroska-fake"))
        self.assertEqual(r.response_status, UNSUPPORTED_INPUT)
        self.assertEqual(p.calls, [])

    def test_unsupported_type(self):
        self.assertEqual(adapter().invoke(req(itype="pdf", mime="application/pdf")).response_status,
                         UNSUPPORTED_INPUT)

    def test_input_too_large(self):
        p = MockProvider()
        r = adapter(p).invoke(req(size=25 * 1024 * 1024))
        self.assertEqual(r.response_status, INPUT_TOO_LARGE)
        self.assertEqual(p.calls, [])

    def test_config_limit_lower_than_inline(self):
        a = adapter(cfg=open_cfg(max_input_bytes=1000))
        self.assertEqual(a.invoke(req(size=1001)).response_status, INPUT_TOO_LARGE)


class T10_Duplicate(unittest.TestCase):
    def test_same_request_id_calls_once(self):
        p = MockProvider()
        a = adapter(p)
        self.assertEqual(a.invoke(req()).response_status, OK)
        self.assertEqual(a.invoke(req()).response_status, DUPLICATE)
        self.assertEqual(len(p.calls), 1)

    def test_concurrent_reservations_do_not_double_spend(self):
        """병렬 호출이 같은 크레딧을 두 번 쓰지 못한다: 예산이 1건분이면 정확히 1건만 예약된다."""
        est = estimate_micro(MODEL, video_input_tokens(60), 2000)
        pol = credit_policy(est, cap_usd=1)
        pol.limits.max_credit_micro = est  # 한 건분
        results, barrier = [], threading.Barrier(8)

        def work(i):
            barrier.wait()
            try:
                pol.reserve(f"p{i}", MODEL, est, data_classification=0, tier_hint="credit")
                results.append("ok")
            except CostDenied:
                results.append("denied")
        ts = [threading.Thread(target=work, args=(i,)) for i in range(8)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(results.count("ok"), 1)


class T11_Data(unittest.TestCase):
    def test_secret_never_sent_even_with_flags(self):
        p = MockProvider()
        a = adapter(p, open_cfg(allow_private_data=True))
        self.assertEqual(a.invoke(req(cls=2)).response_status, DATA_BLOCKED)
        self.assertEqual(p.calls, [])

    def test_internal_blocked_by_default(self):
        self.assertEqual(adapter().invoke(req(cls=1)).response_status, DATA_BLOCKED)

    def test_unclassified_blocked(self):
        p = MockProvider()
        self.assertEqual(adapter(p).invoke(req(cls=None)).error_type, "unclassified")
        self.assertEqual(p.calls, [])

    def test_upload_off_blocks_video(self):
        p = MockProvider()
        a = adapter(p, open_cfg(allow_external_upload=False))
        self.assertEqual(a.invoke(req()).response_status, DATA_BLOCKED)
        self.assertEqual(p.calls, [])

    def test_free_tier_refuses_internal_data(self):
        pol = free_policy()
        with self.assertRaises(CostDenied):
            pol.reserve("x", MODEL, 0, data_classification=1)


class T12_ModelChange(unittest.TestCase):
    def test_model_not_in_approved_list(self):
        p = MockProvider()
        r = adapter(p).invoke(req(model="gemini-3.1-pro-preview"))
        self.assertEqual(r.response_status, MODEL_NOT_APPROVED)
        self.assertEqual(p.calls, [])

    def test_approval_for_other_model_is_void(self):
        clock = Clock()
        cfg = open_cfg(approved_models=(MODEL, "gemini-3.1-pro-preview"))
        other = Approval("a1", MODEL, clock() + 3600, "t-r1")
        r = adapter(cfg=cfg, clock=clock).invoke(req(model="gemini-3.1-pro-preview", approval=other))
        self.assertEqual((r.response_status, r.error_type), (MODEL_NOT_APPROVED, "approval_for_other_model"))

    def test_no_approval(self):
        self.assertEqual(adapter().invoke(req(approval=None)).response_status, APPROVAL_REQUIRED)


class T13_ApprovalExpiry(unittest.TestCase):
    def test_expired_before_send(self):
        clock = Clock()
        r = req(clock=clock)
        clock.t += 7200
        p = MockProvider()
        self.assertEqual(adapter(p, clock=clock).invoke(r).response_status, APPROVAL_EXPIRED)
        self.assertEqual(p.calls, [])

    def test_expired_mid_request_discards_output_keeps_cost(self):
        clock = Clock()

        class Slow(MockProvider):
            def generate(self, request):
                clock.t += 7200  # 호출 도중 승인 만료
                return super().generate(request)
        pol = free_policy()
        r = adapter(Slow(), policy=pol, clock=clock).invoke(req(clock=clock))
        self.assertEqual(r.response_status, APPROVAL_EXPIRED)
        self.assertIsNone(r.output)
        self.assertEqual(pol.state_of("r1"), COMMITTED)  # 보낸 호출의 비용은 기록된다


class T16_Circuit(unittest.TestCase):
    def test_repeated_errors_open_circuit_and_recover(self):
        clock = Clock()
        p = MockProvider(["error", "error", "error", "ok"])
        a = adapter(p, clock=clock)
        for i in range(3):
            self.assertEqual(a.invoke(req(f"e{i}", clock=clock)).response_status, PROVIDER_ERROR)
        r = a.invoke(req("e3", clock=clock))
        self.assertEqual(r.response_status, CIRCUIT_OPEN)
        self.assertEqual(len(p.calls), 3)
        clock.t += 61
        self.assertEqual(a.invoke(req("e4", clock=clock)).response_status, OK)


class T19_Kill(unittest.TestCase):
    def test_kill_switch_blocks_everything(self):
        p = MockProvider()
        a = adapter(p)
        a.kill()
        self.assertEqual(a.invoke(req()).response_status, KILLED)
        self.assertEqual(p.calls, [])
        with self.assertRaises(CostDenied):
            a.policy.reserve("z", MODEL, 0, data_classification=0)


class T20_NoNetwork(unittest.TestCase):
    def test_zero_socket_activity_across_all_paths(self):
        """모든 주요 경로를 돌리는 동안 소켓 생성 시도가 0건이어야 한다 (생성 시 시험 실패)."""
        with mock.patch.object(socket, "socket", side_effect=AssertionError("network used")), \
                mock.patch.object(socket, "create_connection", side_effect=AssertionError("network used")), \
                mock.patch.object(socket, "getaddrinfo", side_effect=AssertionError("dns used")):
            a = adapter(MockProvider(["ok", "timeout", "error", "invalid", "no_usage"]), policy=free_policy(10))
            for i in range(5):
                a.invoke(req(f"n{i}"))
            adapter(cfg=GeminiConfig()).invoke(req())
        self.assertEqual(MockProvider.network_calls, 0)
        self.assertFalse(MockProvider.uses_network)


class Review1230(unittest.TestCase):
    """Fable 독립 검토(2026-12-30)가 재현한 우회들의 회귀 시험."""

    def test_free_exhausted_does_not_fall_to_cash(self):
        pol = CostPolicy(Limits(allow_free_tier=True, free_calls_remaining=1, allow_paid_api=True,
                                max_cash_cost_usd=5))
        a = adapter(cfg=open_cfg(allow_paid_api=True, max_cash_cost_usd=5), policy=pol)
        self.assertEqual(a.invoke(req("r1")).cost_path, "free")
        r = a.invoke(req("r2"))                       # tier_hint 없음 → 자동 전환 금지
        self.assertEqual(r.response_status, COST_BLOCKED)
        self.assertEqual(pol.snapshot()["cash_spent_micro"], 0)

    def test_credit_unverified_does_not_fall_to_cash(self):
        pol = CostPolicy(Limits(allow_paid_api=True, max_credit_usage_usd=5, max_cash_cost_usd=5))
        a = adapter(cfg=open_cfg(allow_paid_api=True, max_credit_usage_usd=5, max_cash_cost_usd=5), policy=pol)
        self.assertEqual(a.invoke(req()).response_status, COST_BLOCKED)

    def test_open_policy_cannot_override_closed_config(self):
        pol = CostPolicy(Limits(allow_paid_api=True, max_cash_cost_usd=5))
        r = adapter(cfg=open_cfg(), policy=pol).invoke(req())   # 설정은 닫힘
        self.assertEqual(r.response_status, COST_BLOCKED)

    def test_route_max_cost_binds_estimate(self):
        a = adapter(cfg=paid_cfg(), policy=credit_policy(5_000_000))
        q = req()
        q.route_max_cost = 30                                   # 라우터가 서명한 30 vs 어댑터 추정 수천 micro
        self.assertEqual(a.invoke(q).response_status, COST_BLOCKED)
        self.assertEqual(a.provider_calls, 0)

    def test_route_disallows_paid(self):
        a = adapter(cfg=paid_cfg(), policy=credit_policy(5_000_000))
        q = req()
        q.route_allow_paid = False
        self.assertEqual(a.invoke(q).response_status, COST_BLOCKED)
        self.assertEqual(a.provider_calls, 0)

    def test_approval_bound_to_task_and_finite(self):
        a = adapter()
        q = req("r1")
        q.task_id = "other-task"
        self.assertEqual(a.invoke(q).response_status, APPROVAL_REQUIRED)
        q = req("r2")
        q.approval.expires_at = float("nan")
        self.assertEqual(a.invoke(q).error_type, "approval_bad_expiry")
        q = req("r3")
        q.approval.task_id = None
        self.assertEqual(a.invoke(q).response_status, APPROVAL_REQUIRED)

    def test_self_declared_fields_are_checked(self):
        p = MockProvider()
        a = adapter(p)
        for i, cls in enumerate((False, 0.0, "0")):
            self.assertEqual(a.invoke(req(f"c{i}", cls=cls)).response_status, DATA_BLOCKED)
        q = req("b1", itype="text", mime="text/plain")
        q.payload = b"x" * 100
        self.assertEqual(a.invoke(q).response_status, UNSUPPORTED_INPUT)       # 텍스트라 신고한 바이너리
        q = req("b2", itype="text", mime="text/plain", size=-5)
        self.assertEqual(a.invoke(q).response_status, UNSUPPORTED_INPUT)
        q = req("b3", itype="text", mime="text/plain", size=10)
        q.payload = "x" * (25 * 1024 * 1024)
        self.assertEqual(a.invoke(q).response_status, INPUT_TOO_LARGE)         # 신고 10바이트, 실제 25MB
        self.assertEqual(p.calls, [])

    def test_provider_without_uses_network_attr_is_treated_as_network(self):
        class Bare:
            def generate(self, request):
                raise AssertionError("must not run")
        self.assertEqual(adapter(Bare()).invoke(req()).response_status, NETWORK_DISABLED)

    def test_zero_tokens_cannot_dodge_paid_cap(self):
        a = adapter(cfg=paid_cfg(), policy=credit_policy(5_000_000))
        q = req()
        q.input_tokens, q.max_output_tokens = 0, 0
        self.assertEqual(a.invoke(q).response_status, COST_BLOCKED)

    def test_unexpected_exception_and_bad_usage_stay_pending(self):
        class Boom(MockProvider):
            def generate(self, request):
                raise ConnectionError("x")
        pol = free_policy()
        a = adapter(Boom(), policy=pol)
        self.assertEqual(a.invoke(req("r1")).response_status, PROVIDER_ERROR)
        self.assertEqual(pol.state_of("r1"), PENDING)           # 환불되지 않는다
        for i, bad in enumerate((12.5, -1, True, "7")):
            q = req(f"u{i}")
            r = adapter(MockProvider([("usage", bad)]), policy=free_policy()).invoke(q)
            self.assertEqual(r.response_status, PENDING_COST)

    def test_new_request_id_for_same_task_blocked_while_pending(self):
        p = MockProvider(["timeout", "ok"])
        a = adapter(p)
        first = req("r1")
        self.assertEqual(a.invoke(first).response_status, TIMEOUT)
        again = req("r2")
        again.task_id = first.task_id
        again.approval.task_id = first.task_id
        self.assertEqual(a.invoke(again).response_status, DUPLICATE)
        self.assertEqual(len(p.calls), 1)

    def test_freeze_released_only_by_exact_id(self):
        pol = credit_policy(5_000_000)
        pol.reserve("r1", MODEL, 100, data_classification=0)
        pol.commit("r1", 101)                                    # 초과 → 동결
        self.assertEqual(pol.snapshot()["frozen_by"], "r1")
        pol.reserve  # r1 이 아닌 id 의 대조는 동결을 풀지 못한다 (frozen_by 정확 일치)
        with self.assertRaises(CostDenied):
            pol.reconcile("r12", 1, evidence="eight chars ok")   # r12 는 존재하지 않는 요청
        self.assertEqual(pol.snapshot()["frozen"], "overrun")


class CostPolicyUnits(unittest.TestCase):
    def test_cash_cap_zero_blocks(self):
        pol = CostPolicy(Limits(allow_paid_api=True))
        with self.assertRaises(CostDenied):
            pol.reserve("x", MODEL, 100, data_classification=0)

    def test_overrun_freezes_further_paid_calls(self):
        pol = credit_policy(5_000_000)
        pol.reserve("a", MODEL, 100, data_classification=0)
        pol.commit("a", 101)
        with self.assertRaises(CostDenied):
            pol.reserve("b", MODEL, 100, data_classification=0)

    def test_unsent_release_returns_free_call(self):
        pol = free_policy(1)
        pol.reserve("a", MODEL, 0, data_classification=0)
        pol.release_unsent("a")
        self.assertEqual(pol.state_of("a"), RELEASED)
        pol.reserve("b", MODEL, 0, data_classification=0)

    def test_money_rejects_bad_values(self):
        for bad in (True, -1, 1.5, "3", float("nan")):
            with self.assertRaises(ValueError):
                from prototype.gemini.cost_policy import micro
                micro(bad)
        with self.assertRaises(ValueError):
            Limits(max_cash_cost_usd=float("nan"))

    def test_subscription_not_metered_here(self):
        self.assertEqual(CostPolicy().snapshot()["subscription_app"], "NOT_METERED_HERE")


if __name__ == "__main__":
    unittest.main()
