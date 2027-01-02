"""Gemini 공급자 격리 어댑터 (합성·Mock 전용, 2026-12-30). 운영 등록·실제 호출 없음.

기존 모델 라우터(hq_core/router.py)는 수정하지 않는다. 라우터는 '무엇을 어느 자원에 보낼지'만 정하고(서명된 resource 줄 하나로
공급자 등록 가능), 이 어댑터는 '자원이 정해진 뒤 실제로 호출해도 되는지'를 호출 직전에 다시 검사한다(이중 방어).

공통 응답 형식 = GeminiResponse (대표 지침 6절). 비용을 모르면 0 이 아니라 UNKNOWN. G2(영상 검수)도 이 형식을 쓴다.
"""
from __future__ import annotations

import hashlib
import json
import math
import time
from dataclasses import dataclass, field, asdict
from typing import Any, Callable

from .cost_policy import (UNKNOWN, CostDenied, CostPolicy, Limits, estimate_micro, FREE, CREDIT, CASH)

# 응답 상태 (response_status)
OK = "OK"
DISABLED = "DISABLED"
KILLED = "KILLED"
NETWORK_DISABLED = "NETWORK_DISABLED"
MODEL_NOT_APPROVED = "MODEL_NOT_APPROVED"
APPROVAL_REQUIRED = "APPROVAL_REQUIRED"
APPROVAL_EXPIRED = "APPROVAL_EXPIRED"
DATA_BLOCKED = "DATA_BLOCKED"
UNSUPPORTED_INPUT = "UNSUPPORTED_INPUT"
INPUT_TOO_LARGE = "INPUT_TOO_LARGE"
COST_BLOCKED = "COST_BLOCKED"
DUPLICATE = "DUPLICATE_SUPPRESSED"
CIRCUIT_OPEN = "CIRCUIT_OPEN"
TIMEOUT = "TIMEOUT"
PROVIDER_ERROR = "PROVIDER_ERROR"
INVALID_OUTPUT = "INVALID_OUTPUT"
PENDING_COST = "PENDING_COST"
STATUSES = frozenset({OK, DISABLED, KILLED, NETWORK_DISABLED, MODEL_NOT_APPROVED, APPROVAL_REQUIRED, APPROVAL_EXPIRED,
                      DATA_BLOCKED, UNSUPPORTED_INPUT, INPUT_TOO_LARGE, COST_BLOCKED, DUPLICATE, CIRCUIT_OPEN,
                      TIMEOUT, PROVIDER_ERROR, INVALID_OUTPUT, PENDING_COST})

INPUT_TYPES = ("text", "image", "audio", "video")
# 데이터 등급은 라우터 data_floor 와 같은 숫자: 0 공개 / 1 내부 / 2 비밀. None(미분류)은 외부 호출 차단.
PUBLIC, INTERNAL, SECRET = 0, 1, 2

# 공식 문서(https://ai.google.dev/gemini-api/docs/video-understanding, 조사일 2026-12-30)의 영상 형식. 이미지·오디오는 확인 전이라 UNKNOWN 대신 보수적 최소 집합.
MIME_ALLOWED = {
    "video": frozenset({"video/mp4", "video/mpeg", "video/mov", "video/avi", "video/x-flv", "video/mpg", "video/webm",
                        "video/wmv", "video/3gpp"}),
    "image": frozenset({"image/png", "image/jpeg", "image/webp"}),
    "audio": frozenset({"audio/wav", "audio/mp3", "audio/mpeg", "audio/aac", "audio/flac"}),
    "text": frozenset({"text/plain", "application/json"}),
}
INLINE_LIMIT_BYTES = 20 * 1024 * 1024  # 공식: 인라인 요청 합계 20MB 미만. 더 큰 파일은 Files API 업로드(=외부 업로드)라 별도 승인.


@dataclass(frozen=True)
class GeminiConfig:
    """기본값은 전부 닫힘 (대표 지침 5절)."""
    enabled: bool = False
    allow_network: bool = False
    allow_paid_api: bool = False
    allow_private_data: bool = False
    allow_external_upload: bool = False
    allow_automatic_fallback: bool = False
    max_cash_cost_usd: float = 0
    max_credit_usage_usd: float = 0
    approved_models: tuple = ()
    max_input_bytes: int = INLINE_LIMIT_BYTES
    timeout_s: float = 60.0
    failures_to_open: int = 3
    cooldown_s: float = 60.0
    max_retries: int = 0   # 자동 재시도는 보내기 전 실패에만 의미가 있다. 보낸 뒤에는 항상 0.


@dataclass
class Approval:
    """사람 승인 한 건. 모델이 바뀌면(model 불일치) 무효, 만료되면 무효."""
    approval_id: str
    model: str
    expires_at: float   # 어댑터 시계 기준 초 (유한한 수만)
    task_id: str | None = None   # 승인은 한 업무에 묶인다. None 이면 묶이지 않은 승인 = 무효
    status: str = "approved"


@dataclass
class GeminiRequest:
    request_id: str
    task_id: str
    input_type: str
    data_classification: int | None
    model: str
    mime: str = ""
    input_bytes: int = 0
    input_tokens: int = 0            # 호출 전 어림(영상은 초×300)
    max_output_tokens: int = 1024
    payload: Any = None              # Mock 은 전송하지 않는다. 실제 SDK 는 승인된 자료만.
    approval: Approval | None = None
    tier_hint: str | None = None     # None=정책이 고름(free>credit>cash), 아니면 그 경로만 시도
    capabilities: tuple = ()
    route_max_cost: int | None = None   # 라우터 경로에 서명된 최대 비용(micro-USD 와 같은 단위여야 한다). 있으면 어댑터 추정이 넘지 못한다
    route_allow_paid: bool | None = None  # 라우터 경로의 allow_paid. False 면 무료 경로만


@dataclass
class GeminiResponse:
    """공통 응답 형식. 금액은 micro-USD 정수 또는 'UNKNOWN'."""
    request_id: str
    task_id: str
    provider: str = "google"
    model: str = ""
    capabilities: tuple = ()
    input_type: str = ""
    data_classification: int | None = None
    estimated_cost: Any = UNKNOWN
    actual_cost: Any = UNKNOWN
    credit_usage: Any = 0
    latency: float | None = None
    response_status: str = DISABLED
    output: Any = None
    error_type: str | None = None
    retry_count: int = 0
    approval_status: str = "none"
    evidence_reference: str = ""
    cost_path: str | None = None     # free / credit / cash / None (확장 칸)
    source: str = "SIMULATED"        # REAL / MEASURED / SIMULATED / ESTIMATED / NOT_RUN / UNKNOWN

    def to_dict(self):
        d = asdict(self)
        d["capabilities"] = list(self.capabilities)
        return d


class ProviderTimeout(Exception):
    pass


class ProviderError(Exception):
    def __init__(self, kind="provider_error"):
        super().__init__(kind)
        self.kind = kind


class ProviderReply:
    def __init__(self, output, usage_micro, latency, response_id="mock"):
        self.output, self.usage_micro, self.latency, self.response_id = output, usage_micro, latency, response_id


class GeminiSdkProvider:
    """실제 Gemini 호출 자리. 이번 회차는 인터페이스만: 생성해도 켜지지 않고, 호출하면 항상 거부한다.
    실제 연결 시 이 클래스에서 google-genai 를 늦게 import 하고(import 시점에 네트워크·키 없음), 키는 환경 시크릿에서만 읽는다."""
    uses_network = True

    def generate(self, request):  # pragma: no cover - 의도적으로 구현하지 않음
        raise NotImplementedError("real Gemini call is not enabled (needs owner approval)")


def _evidence(request, response_id, status):
    meta = {"request_id": request.request_id, "task_id": request.task_id, "model": request.model,
            "input_type": request.input_type, "bytes": request.input_bytes, "response_id": response_id,
            "status": status}
    return "sha256:" + hashlib.sha256(json.dumps(meta, sort_keys=True).encode()).hexdigest()


class GeminiAdapter:
    def __init__(self, provider, config=None, policy=None, *, clock=time.monotonic,
                 output_validator: Callable[[Any], bool] | None = None):
        self.cfg = config or GeminiConfig()
        self.provider = provider
        self.clock = clock
        self.policy = policy or CostPolicy(Limits(allow_paid_api=self.cfg.allow_paid_api,
                                                  max_cash_cost_usd=self.cfg.max_cash_cost_usd,
                                                  max_credit_usage_usd=self.cfg.max_credit_usage_usd),
                                           allow_fallback=self.cfg.allow_automatic_fallback)
        # 설정과 주입된 정책 중 더 엄격한 쪽 (설정이 닫혀 있는데 정책만 열려 있어도 열리지 않는다)
        lim = self.policy.limits
        lim.allow_paid_api = lim.allow_paid_api and self.cfg.allow_paid_api
        lim.max_cash_micro = min(lim.max_cash_micro, int(round(self.cfg.max_cash_cost_usd * 1_000_000)))
        lim.max_credit_micro = min(lim.max_credit_micro, int(round(self.cfg.max_credit_usage_usd * 1_000_000)))
        self.policy.allow_fallback = self.policy.allow_fallback and self.cfg.allow_automatic_fallback
        self._pending_tasks = set()
        self.validator = output_validator or (lambda out: isinstance(out, str) and bool(out.strip()))
        self.killed = False
        self._seen = {}            # request_id -> 최초 응답 (중복 요청은 두 번째부터 호출 없이 그 응답을 가리킴)
        self._failures = 0
        self._open_until = 0.0
        self.provider_calls = 0    # 공급자 쪽으로 실제 넘긴 횟수

    def kill(self):
        self.killed = True
        self.policy.killed = True

    # ---- 호출 전 검사 (공급자에 닿기 전에 모두 끝난다) ----
    def _base(self, req):
        return GeminiResponse(request_id=req.request_id, task_id=req.task_id, model=req.model,
                              capabilities=tuple(req.capabilities), input_type=req.input_type,
                              data_classification=req.data_classification)

    def _deny(self, req, status, error):
        r = self._base(req)
        r.response_status, r.error_type = status, error
        r.actual_cost = 0                       # 보내지 않았으니 실제 비용 0 이 사실(UNKNOWN 아님)
        r.credit_usage = 0
        r.approval_status = self._approval_label(req)
        r.evidence_reference = _evidence(req, "", status)
        return r

    def _approval_label(self, req):
        a = req.approval
        if a is None:
            return "none"
        return "expired" if self.clock() >= a.expires_at else a.status

    def _precheck(self, req):
        c = self.cfg
        if self.killed:
            return KILLED, "kill_switch"
        if not c.enabled:
            return DISABLED, "disabled"
        if getattr(self.provider, "uses_network", True) and not c.allow_network:
            return NETWORK_DISABLED, "network_off"
        if req.model not in c.approved_models:
            return MODEL_NOT_APPROVED, "model_not_in_approved_list"
        a = req.approval
        if a is None or a.status != "approved":
            return APPROVAL_REQUIRED, "no_approval"
        if not (type(a.expires_at) in (int, float) and math.isfinite(a.expires_at)):
            return APPROVAL_REQUIRED, "approval_bad_expiry"
        if a.task_id is None or a.task_id != req.task_id:
            return APPROVAL_REQUIRED, "approval_not_bound_to_task"
        if a.model != req.model:
            return MODEL_NOT_APPROVED, "approval_for_other_model"   # 모델 변경 = 이전 승인 무효
        if self.clock() >= a.expires_at:
            return APPROVAL_EXPIRED, "approval_expired"
        cls = req.data_classification
        if type(cls) is not int or cls not in (PUBLIC, INTERNAL, SECRET):
            return DATA_BLOCKED, "unclassified"                       # 미분류는 외부 호출 차단
        if cls == SECRET or (cls == INTERNAL and not c.allow_private_data):
            return DATA_BLOCKED, "classification_not_allowed"
        if req.input_type not in INPUT_TYPES:
            return UNSUPPORTED_INPUT, "input_type"
        measured = len(req.payload) if isinstance(req.payload, (bytes, bytearray, str)) else 0
        if type(req.input_bytes) is not int or req.input_bytes < 0 or type(req.input_tokens) is not int \
                or req.input_tokens < 0:
            return UNSUPPORTED_INPUT, "bad_size_fields"
        size = max(req.input_bytes, measured)   # 신고값과 실제 크기 중 큰 쪽
        if req.input_type == "text" and isinstance(req.payload, (bytes, bytearray)):
            return UNSUPPORTED_INPUT, "binary_payload_declared_as_text"
        if req.mime not in MIME_ALLOWED[req.input_type]:
            return UNSUPPORTED_INPUT, "mime"
        if req.input_type != "text" and not c.allow_external_upload:
            return DATA_BLOCKED, "external_upload_off"                # 이미지·음성·영상 = 외부 업로드
        if size > c.max_input_bytes or size > INLINE_LIMIT_BYTES:
            return INPUT_TOO_LARGE, "input_bytes"
        if self.clock() < self._open_until:
            return CIRCUIT_OPEN, "circuit_open"
        return None, None

    def invoke(self, req: GeminiRequest) -> GeminiResponse:
        prior = self._seen.get(req.request_id)
        if prior is not None:
            r = self._deny(req, DUPLICATE, "duplicate_request")
            r.estimated_cost = prior.estimated_cost
            r.output = None
            if prior.response_status == PENDING_COST:
                r.error_type = "duplicate_of_pending_cost"
            return r
        if req.task_id in self._pending_tasks:   # 같은 업무에서 비용 미확정이 남아 있으면 새 request_id 로도 재호출 못 한다
            return self._deny(req, DUPLICATE, "task_has_pending_cost")
        status, error = self._precheck(req)
        if status:
            return self._deny(req, status, error)
        audio = req.input_type == "audio"
        est = estimate_micro(req.model, req.input_tokens, req.max_output_tokens, audio=audio)
        if req.route_max_cost is not None and (est == UNKNOWN or est > req.route_max_cost):
            r = self._deny(req, COST_BLOCKED, "estimate above route max_cost or unknown")
            r.estimated_cost = est
            return r
        try:
            res = self.policy.reserve(req.request_id, req.model, est, data_classification=req.data_classification,
                                      tier_hint=req.tier_hint)
        except CostDenied as e:
            r = self._deny(req, COST_BLOCKED, e.reason)
            r.estimated_cost = est
            return r
        if req.route_allow_paid is False and res.path != FREE:
            self.policy.release_unsent(req.request_id)
            r = self._deny(req, COST_BLOCKED, "route does not allow paid")
            r.estimated_cost = est
            return r
        # 여기부터 '보냈을 수 있음'. 이 요청은 두 번 호출하지 않는다.
        resp = self._base(req)
        resp.estimated_cost, resp.cost_path = est, res.path
        resp.approval_status = self._approval_label(req)
        resp.evidence_reference = _evidence(req, "", "sent")
        self._seen[req.request_id] = resp
        self.provider_calls += 1
        t0 = self.clock()
        try:
            reply = self.provider.generate(req)
        except ProviderTimeout:
            return self._failed(req, resp, res, TIMEOUT, "timeout", t0)
        except ProviderError as e:
            return self._failed(req, resp, res, PROVIDER_ERROR, e.kind, t0)
        except Exception:   # 알 수 없는 예외도 '보냈을 수 있음' → PENDING (환불하지 않는다)
            return self._failed(req, resp, res, PROVIDER_ERROR, "unexpected_exception", t0)
        resp.latency = reply.latency if reply.latency is not None else self.clock() - t0
        usage = reply.usage_micro
        if type(usage) is not int or usage < 0:               # UNKNOWN·None·실수·음수·불리언 = 비용 모름
            self.policy.commit(req.request_id, UNKNOWN)       # 비용 모름 → PENDING
            self._pending_tasks.add(req.task_id)
            resp.actual_cost, resp.response_status, resp.error_type = UNKNOWN, PENDING_COST, "usage_missing"
            self._strike()
            return resp
        self.policy.commit(req.request_id, usage)
        resp.actual_cost = 0 if res.path == FREE else usage   # 무료 등급 호출은 현금·크레딧 0
        resp.credit_usage = usage if res.path == CREDIT else 0
        resp.evidence_reference = _evidence(req, reply.response_id, "replied")
        # 응답이 왔을 때 승인이 이미 만료돼 있으면 결과를 쓰지 않는다 (비용은 이미 났으니 기록은 남김).
        if self.clock() >= req.approval.expires_at:
            resp.response_status, resp.error_type = APPROVAL_EXPIRED, "approval_expired_midflight"
            resp.approval_status = "expired"
            return resp
        if not self._valid(reply.output):
            resp.response_status, resp.error_type = INVALID_OUTPUT, "invalid_output"
            self._strike()
            return resp
        resp.output, resp.response_status = reply.output, OK
        self._failures = 0
        return resp

    def _valid(self, output):
        try:
            return bool(self.validator(output))
        except Exception:   # 검증 함수가 예외를 던져도 '무효'로 처리한다 (응답은 외부 입력)
            return False

    def _failed(self, req, resp, res, status, error, t0):
        self.policy.hold_pending(req.request_id)             # 보냈고 결과를 모른다 → 자동 재호출 없음
        self._pending_tasks.add(req.task_id)
        resp.response_status, resp.error_type = status, error
        resp.actual_cost = UNKNOWN
        resp.latency = self.clock() - t0
        self._strike()
        return resp

    def _strike(self):
        self._failures += 1
        if self._failures >= self.cfg.failures_to_open:
            self._open_until = self.clock() + self.cfg.cooldown_s
            self._failures = 0
