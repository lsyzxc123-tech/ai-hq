"""Thin adapter so a caller that thinks in `unit` / `token` terms (the Venture patch, 2026-12-11) can use the cost gate without a
second contract. One contract only: costgate.Gate. (DRAFT, not connected.)

Differences from the first Venture shape, on purpose (GPT review C-10, C-12):
  * the reservation is computed by the gate from `input_tokens` and `max_output_tokens`; `max_usd`, if given, is only a
    cross-check and is refused when it is below the computed worst case. A caller-typed amount never sets the reservation.
  * the booked cost is the gate's price of the reply the SDK returned (review C-17), never a caller figure or object.
  * an error or unreadable reply leaves the whole reservation PENDING. Nothing here releases money.
Since review C-18 there is one entry point, `call(...)`: the old reserve/commit pair marked a call sent without opening the
gate client's transmission context, so a caller could only send with a raw SDK client (around the gate). Both now refuse.
"""
from __future__ import annotations

import itertools
import os
import time
from decimal import Decimal

from .costgate import MICRO, CostBlocked, Gate, _guarded, _ref_of, _require_gated_client, to_micro, usage_cost_micro, worst_case_micro


class UnitGate:
    def __init__(self, gate: Gate, approval: str, *, client, project: str | None = None):
        _require_gated_client(client)          # the caller's SDK client must be the gate's own (no hidden retries)
        self.gate, self.approval, self.project, self.client = gate, approval, project, client
        self._seq = itertools.count(1)
        self._boot = f"{os.getpid()}-{time.time_ns() // 1_000_000}"

    def call(self, *, unit: str, model: str, input_tokens: int, max_output_tokens: int, send, max_usd=None):
        """One paid call for a unit, through the same protocol as guarded_call (review C-18): the reservation is computed by the
        gate, `send(client)` runs inside the transmission context so the gate's client can send exactly one request, and the
        reply the SDK returned (not what `send` hands back) is priced and booked. Anything unknown stays PENDING."""
        if not callable(send):
            raise CostBlocked("send must be callable")
        worst = worst_case_micro(model, input_tokens, max_output_tokens)
        if max_usd is not None and to_micro(max_usd, name="max_usd") < worst:
            raise CostBlocked("max_usd is below the computed worst case; the gate reserves the computed amount only")
        token = f"{unit}:{self._boot}:{next(self._seq)}"
        project = self.project or unit
        return _guarded(self.gate, reserve=lambda: self.gate.reserve_call(token, project, model, input_tokens, max_output_tokens,
                                                                          self.approval),
                        call_id=token, model=model, max_output=max_output_tokens, send=lambda: send(self.client),
                        cost_of=lambda r: Decimal(usage_cost_micro(model, r)) / Decimal(MICRO), client=self.client,
                        provider_ref_of=_ref_of, input_tokens=input_tokens)

    def reserve(self, *a, **k):
        raise CostBlocked("UnitGate.reserve/commit was removed (review C-18): it opened no transmission context, so the only way to "
                          "send was around the gate. Use UnitGate.call(unit=..., send=lambda client: client.messages.create(...)).")

    commit = reserve
