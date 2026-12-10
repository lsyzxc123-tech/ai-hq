"""Thin adapter so a caller that thinks in `unit` / `token` terms (the Venture patch, 2026-12-11) can use the cost gate without a
second contract. One contract only: costgate.Gate. (DRAFT, not connected.)

Differences from the first Venture shape, on purpose (GPT review C-10, C-12):
  * the reservation is computed by the gate from `input_tokens` and `max_output_tokens`; `max_usd`, if given, is only a
    cross-check and is refused when it is below the computed worst case. A caller-typed amount never sets the reservation.
  * `commit` takes the reply (`response=`), not a dollar figure: the gate prices the reply's own usage.
  * `commit(token)` with nothing means the outcome is unknown: the whole reservation stays PENDING. Nothing here releases money.
`reserve` also marks the call sent, because the caller sends right after it. A failure between the two therefore stays PENDING
(human reconcile) instead of being released.
"""
from __future__ import annotations

import itertools
import os
import time
from decimal import Decimal

from .costgate import MICRO, CostBlocked, Gate, _ref_of, _require_gated_client, to_micro, usage_cost_micro, worst_case_micro


class UnitGate:
    def __init__(self, gate: Gate, approval: str, *, client, project: str | None = None):
        _require_gated_client(client)          # the caller's SDK client must be the gate's own (no hidden retries)
        self.gate, self.approval, self.project, self.client = gate, approval, project, client
        self._seq = itertools.count(1)
        self._boot = f"{os.getpid()}-{time.time_ns() // 1_000_000}"
        self._models: dict = {}

    def reserve(self, *, unit: str, model: str, input_tokens: int, max_output_tokens: int, max_usd=None) -> str:
        worst = worst_case_micro(model, input_tokens, max_output_tokens)
        if max_usd is not None and to_micro(max_usd, name="max_usd") < worst:
            raise CostBlocked("max_usd is below the computed worst case; the gate reserves the computed amount only")
        token = f"{unit}:{self._boot}:{next(self._seq)}"
        self.gate.reserve_call(token, self.project or unit, model, input_tokens, max_output_tokens, self.approval)
        self._models[token] = model
        self.gate.mark_sent(token)
        return token

    def commit(self, token: str, *, actual_usd=None, response=None) -> None:
        if actual_usd is not None:
            raise CostBlocked("pass the reply (response=...): the gate prices the reply's own usage, not a caller-typed amount")
        if response is None:
            self.gate.hold(token, "outcome unknown")
            return
        model = self._models.get(token)
        if model is None:
            raise CostBlocked("unknown token")
        try:
            usd = Decimal(usage_cost_micro(model, response)) / Decimal(MICRO)
        except CostBlocked:
            self.gate.hold(token, "usage unreadable")
            raise
        self.gate.commit(token, usd, _ref_of(response))
