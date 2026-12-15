"""Synthetic project handlers for adapter tests and conformance (no I/O, no network, no real project data)."""
from .adapter import Handler


def handlers(fail=False, leak=False):
    def read(params):
        return {"summary": "상태 조회 %s" % params.get("topic", "-"), "evidence": ["ai-hq#1"]}

    def edit(params):
        return {"summary": "문서 수정 모의"}

    def ai_call(params):
        if params.get("cost") == "unknown":
            return {"summary": "AI 호출 모의", "cost_micro": None}
        return {"summary": "AI 호출 모의", "cost_micro": params.get("cost", 20_000)}

    def boom(params):
        raise RuntimeError("secret ghp_" + "A" * 30)

    def leaky(params):
        return {"summary": "key ghp_" + "B" * 30}

    def order(params):
        return {"summary": "must never run"}

    return {"status": Handler("read", read), "edit": Handler("write", edit), "ai": Handler("spend", ai_call, 50_000),
            "boom": Handler("read", boom), "leaky": Handler("read", leaky), "order": Handler("trade", order),
            "sell": Handler("monetize", order)}
