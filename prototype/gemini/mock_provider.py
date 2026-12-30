"""Gemini Mock Provider: 네트워크를 쓰지 않는 합성 공급자 (2026-12-30).

실제 Gemini 의 영상 이해 성능을 검증하지 않는다. 응답은 시험이 정한 대본(script)대로만 나온다.
uses_network 는 항상 False, network_calls 는 항상 0 이다.
"""
from __future__ import annotations

from .adapter import ProviderError, ProviderReply, ProviderTimeout
from .cost_policy import UNKNOWN


class MockProvider:
    uses_network = False
    network_calls = 0

    def __init__(self, script=None, *, usage_micro=1_000, latency=0.5, responder=None):
        """script: 호출마다 하나씩 쓰는 동작 목록. 항목: 'ok' | 'timeout' | 'error' | 'rate_limit' | 'invalid'
        | 'no_usage' | ('output', 값) | ('usage', 값). 비면 'ok'."""
        self.script = list(script or [])
        self.usage_micro, self.latency = usage_micro, latency
        self.responder = responder or (lambda req: '{"summary": "SIMULATED", "findings": []}')
        self.calls = []

    def generate(self, request):
        self.calls.append(request.request_id)
        step = self.script.pop(0) if self.script else "ok"
        if step == "timeout":
            raise ProviderTimeout()
        if step == "error":
            raise ProviderError("server_error")
        if step == "rate_limit":
            raise ProviderError("rate_limited")
        if step == "invalid":
            return ProviderReply("", self.usage_micro, self.latency, "mock-invalid")
        if step == "no_usage":
            return ProviderReply(self.responder(request), UNKNOWN, self.latency, "mock-nousage")
        if isinstance(step, tuple) and step[0] == "output":
            return ProviderReply(step[1], self.usage_micro, self.latency, "mock-out")
        if isinstance(step, tuple) and step[0] == "usage":
            return ProviderReply(self.responder(request), step[1], self.latency, "mock-usage")
        return ProviderReply(self.responder(request), self.usage_micro, self.latency, "mock-ok")
