"""Gemini 비용 통제 (격리 시제품, 합성 전용, 2026-12-30).

원칙 (대표 12-30 지침 7절):
- Claude 비용 장부(hq_cost)와 섞지 않는다. 이 장부는 Gemini 공급자 전용이다.
- 비용 칸을 나눈다: 구독(앱, 여기서 계량 안 함) / 무료 API 호출 수 / 크레딧 / 현금 / 미확정(PENDING).
- 모르는 비용은 0 이 아니라 UNKNOWN. UNKNOWN 이면 유료 경로는 막는다.
- 무료 한도가 차면 자동으로 유료로 넘어가지 않는다. 크레딧 잔액을 확인하지 못했으면 크레딧 경로는 닫힌다.
- 호출 전 최악 비용을 예약(RESERVED)하고, 병렬 호출은 같은 예산을 두 번 쓰지 못한다(락 아래 검사+예약).
- 보냈는데 응답이 없으면 PENDING 으로 남기고 사람 대조(reconcile) 전에는 풀지 않는다. 같은 요청의 자동 재호출 없음.
- 예비비 자동 사용 없음(예비 칸 자체가 없다). Google Cloud 예산 알림은 차단 장치로 보지 않는다(여기 코드가 차단 장치).

돈은 정수 micro-USD(1e-6 달러). 비어 있거나 음수·불리언·NaN 은 돈으로 받지 않는다.
영속 저장은 없다(시제품). 운영 연결 시 hq_cost.costgate 의 원장 규약(RESERVED/COMMITTED/PENDING/RELEASED)을 재사용한다.
단가표는 공식 문서(조사일 2026-12-30, 문서 자체의 날짜 불명)를 옮긴 ESTIMATED 값이며 바뀌므로 호출 직전 재확인 대상이다.
"""
from __future__ import annotations

import threading

MICRO = 1_000_000
UNKNOWN = "UNKNOWN"

RESERVED, COMMITTED, PENDING, RELEASED = "RESERVED", "COMMITTED", "PENDING", "RELEASED"
FREE, CREDIT, CASH = "free", "credit", "cash"

# 모델별 단가(1M 토큰당 micro-USD). out = 출력. ESTIMATED: ai.google.dev 가격 페이지 (aistudio.google.com/docs/pricing),
# 조사일 2026-12-30, 사본 날짜 불명. free = 무료 등급 제공 여부(문서 표시). audio 입력은 별도 단가.
PRICE_TABLE = {
    "gemini-3.1-flash-lite": {"in": 250_000, "in_audio": 500_000, "out": 1_500_000, "free": True},
    "gemini-2.5-flash-lite": {"in": 100_000, "in_audio": 300_000, "out": 400_000, "free": True},
    "gemini-3-flash-preview": {"in": 500_000, "in_audio": 1_000_000, "out": 3_000_000, "free": True},
    "gemini-3.1-pro-preview": {"in": 2_000_000, "in_audio": 2_000_000, "out": 12_000_000, "free": False},
}
# 영상 입력 토큰 어림: 문서상 낮은 해상도 약 100/s, 높은 해상도 약 300/s. 최악 예약은 높은 쪽.
VIDEO_TOKENS_PER_SEC_HIGH = 300


class CostDenied(RuntimeError):
    """유료/무료 어느 경로도 허용되지 않음. 보내면 안 된다."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def micro(value, name="usd"):
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} must be a non-negative integer (micro-USD)")
    return value


def estimate_micro(model, input_tokens, max_output_tokens, audio=False):
    """호출 전 최악 비용(micro-USD). 단가를 모르는 모델은 UNKNOWN (0 이 아님)."""
    price = PRICE_TABLE.get(model)
    if price is None or type(input_tokens) is not int or type(max_output_tokens) is not int \
            or input_tokens < 0 or max_output_tokens < 0:
        return UNKNOWN
    rate_in = price["in_audio"] if audio else price["in"]
    total = input_tokens * rate_in + max_output_tokens * price["out"]
    return -(-total // MICRO)  # 올림


def video_input_tokens(seconds):
    return int(seconds * VIDEO_TOKENS_PER_SEC_HIGH)


class Limits:
    """기본값은 전부 0/닫힘 (대표 지침 5절). 값을 올리는 것은 대표 승인 뒤 설정 변경이다."""

    def __init__(self, *, allow_paid_api=False, max_cash_cost_usd=0, max_credit_usage_usd=0,
                 credit_balance_micro=UNKNOWN, free_calls_remaining=0, max_per_call_micro=0,
                 allow_free_tier=False):
        self.allow_paid_api = allow_paid_api
        self.max_cash_micro = _usd_to_micro(max_cash_cost_usd)
        self.max_credit_micro = _usd_to_micro(max_credit_usage_usd)
        self.credit_balance_micro = credit_balance_micro   # UNKNOWN 이면 실제 계정에서 확인되기 전 — 예산 아님
        self.free_calls_remaining = free_calls_remaining   # 무료 호출 잔여(공식 한도는 계정별, UNKNOWN 이면 0 으로 둔다)
        self.max_per_call_micro = max_per_call_micro        # 업무별 최대 비용
        self.allow_free_tier = allow_free_tier


def _usd_to_micro(usd):
    if isinstance(usd, bool) or not isinstance(usd, (int, float)) or usd != usd or usd < 0 or usd == float("inf"):
        raise ValueError("usd must be a finite non-negative number")
    return int(round(usd * MICRO))


class Reservation:
    __slots__ = ("request_id", "path", "estimate", "state", "actual", "overrun")

    def __init__(self, request_id, path, estimate):
        self.request_id, self.path, self.estimate = request_id, path, estimate
        self.state, self.actual, self.overrun = RESERVED, None, False


class CostPolicy:
    def __init__(self, limits=None, *, allow_fallback=False):
        self.allow_fallback = allow_fallback   # 경로 간 자동 넘어가기(무료→크레딧→현금). 기본 금지.
        self.limits = limits or Limits()
        self._lock = threading.Lock()
        self._res = {}                # request_id -> Reservation
        self.cash_spent = self.credit_spent = 0
        self.free_calls_used = 0
        self.frozen = None            # 초과 사용 등으로 얼린 이유
        self.frozen_by = None         # 얼린 요청 id (정확 일치로만 풀린다)
        self.killed = False

    # ---- 예약 ----
    def reserve(self, request_id, model, estimate, *, data_classification, tier_hint=None):
        """경로(free > credit > cash)를 정해 예약한다. 허용 안 되면 CostDenied. 락 아래 검사+예약 = 동시 중복 사용 없음."""
        lim = self.limits
        with self._lock:
            if self.killed:
                raise CostDenied("kill switch")
            if self.frozen:
                raise CostDenied("frozen: " + self.frozen)
            if request_id in self._res:
                raise CostDenied("duplicate reservation")
            price = PRICE_TABLE.get(model)
            if price is None:
                raise CostDenied("cost unknown: model has no verified price")
            if lim.max_per_call_micro and estimate != UNKNOWN and estimate > lim.max_per_call_micro:
                raise CostDenied("estimate above per-call limit")
            fb = self.allow_fallback
            # 1) 무료 경로: 무료 등급 모델 + 허용. 무료 약관은 학습·검토에 쓰일 수 있어 공개 자료(0)만.
            #    무료 허용 모델이 무료를 다 썼으면, 자동 전환이 꺼져 있는 한 거기서 멈춘다(유료는 명시 tier_hint 로만).
            if lim.allow_free_tier and price["free"] and tier_hint in (None, FREE):
                if lim.free_calls_remaining > 0:
                    if data_classification != 0:
                        raise CostDenied("free tier data terms: public data only")
                    lim.free_calls_remaining -= 1
                    return self._hold(request_id, FREE, 0)
                if tier_hint == FREE or not fb:
                    raise CostDenied("free quota exhausted (no automatic switch to paid)")
            if tier_hint == FREE:
                raise CostDenied("free quota exhausted or not allowed (no automatic switch to paid)")
            if not lim.allow_paid_api:
                raise CostDenied("paid api not allowed")
            if estimate == UNKNOWN:
                raise CostDenied("cost unknown")
            if estimate <= 0:
                raise CostDenied("paid call needs a positive estimate")   # 토큰 0 신고로 상한을 피하지 못하게
            # 2) 크레딧: 잔액이 확인된 경우만. 경로 간 넘어가기는 fallback 이 켜졌을 때만.
            if tier_hint in (None, CREDIT) and lim.max_credit_micro > 0:
                if lim.credit_balance_micro == UNKNOWN:
                    if tier_hint == CREDIT or not fb:
                        raise CostDenied("credit balance unverified")
                else:
                    held = self._held(CREDIT)
                    tot = self.credit_spent + held + estimate
                    if tot <= lim.max_credit_micro and tot <= lim.credit_balance_micro:
                        return self._hold(request_id, CREDIT, estimate)
                    if tier_hint == CREDIT or not fb:
                        raise CostDenied("credit insufficient")
            # 3) 현금: 한도가 0 이면 닫힘.
            if lim.max_cash_micro > 0 and (tier_hint == CASH or (tier_hint is None and (fb or lim.max_credit_micro == 0))):
                if self.cash_spent + self._held(CASH) + estimate <= lim.max_cash_micro:
                    return self._hold(request_id, CASH, estimate)
                raise CostDenied("cash cap would be exceeded")
            raise CostDenied("no payment path allowed (credit unverified or zero, cash cap zero)")

    def _hold(self, request_id, path, estimate):
        r = Reservation(request_id, path, estimate)
        self._res[request_id] = r
        return r

    def _held(self, path):
        return sum(r.estimate for r in self._res.values()
                   if r.path == path and r.state in (RESERVED, PENDING) and r.estimate != UNKNOWN)

    # ---- 결과 ----
    def commit(self, request_id, actual):
        """응답의 실제 사용량으로 확정. actual 이 UNKNOWN 이면 PENDING (예약액 전부 계속 계산)."""
        with self._lock:
            r = self._res[request_id]
            if r.state != RESERVED:
                raise CostDenied("not reserved")
            if actual == UNKNOWN:
                r.state = PENDING
                return r
            micro(actual, "actual")
            if r.path == FREE:
                actual = 0   # 무료 경로의 실제 현금·크레딧 비용은 0 (사용량은 호출 수로만 센다)
            r.actual, r.state = actual, COMMITTED
            if r.path == CREDIT:
                self.credit_spent += actual
            elif r.path == CASH:
                self.cash_spent += actual
            else:
                self.free_calls_used += 1
            if actual > r.estimate:
                r.overrun = True
                self.frozen, self.frozen_by = "overrun", request_id   # 예약보다 더 쓰였다 — 사람이 볼 때까지 유료 얼림
            return r

    def hold_pending(self, request_id):
        """보낸 뒤 응답이 없거나 비용을 모름."""
        with self._lock:
            r = self._res[request_id]
            if r.state == RESERVED:
                r.state = PENDING
            return r

    def release_unsent(self, request_id):
        """아무것도 보내지 않았을 때만 예약을 돌려준다."""
        with self._lock:
            r = self._res.get(request_id)
            if r is None or r.state != RESERVED:
                return
            r.state = RELEASED
            if r.path == FREE:
                self.limits.free_calls_remaining += 1

    def reconcile(self, request_id, actual, *, evidence):
        """사람이 청구 근거로 PENDING 을 확정/해제. 근거가 비면 거부."""
        if not isinstance(evidence, str) or len(evidence.strip()) < 8:
            raise ValueError("evidence required")
        with self._lock:
            r = self._res.get(request_id)
            if r is None or r.state != PENDING:
                raise CostDenied("not pending")
            micro(actual, "actual")
            if actual > 10**12:
                raise ValueError("actual unreasonably large")
            r.actual, r.state = actual, COMMITTED
            if r.path == CREDIT:
                self.credit_spent += actual
            elif r.path == CASH:
                self.cash_spent += actual
            if self.frozen_by == request_id:   # 정확히 그 요청일 때만 (부분 문자열 X)
                if actual > r.estimate:
                    return                      # 대조 값이 예약보다 크면 계속 얼림
                self.frozen = self.frozen_by = None

    def state_of(self, request_id):
        r = self._res.get(request_id)
        return None if r is None else r.state

    def pending_ids(self):
        return sorted(k for k, r in self._res.items() if r.state == PENDING)

    def snapshot(self):
        """칸별 사용량. 구독(앱)은 계량하지 않는다고 명시 — API 사용량과 섞지 않기 위해."""
        with self._lock:
            return {"subscription_app": "NOT_METERED_HERE", "free_calls_used": self.free_calls_used,
                    "credit_spent_micro": self.credit_spent, "cash_spent_micro": self.cash_spent,
                    "credit_held_micro": self._held(CREDIT), "cash_held_micro": self._held(CASH),
                    "pending": [k for k, r in self._res.items() if r.state == PENDING],
                    "credit_balance_micro": self.limits.credit_balance_micro, "frozen": self.frozen, "frozen_by": self.frozen_by}
