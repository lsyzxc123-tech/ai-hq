"""Thin adapter so callers that speak `reserve(unit, model, max_usd) -> token` / `commit(token, actual_usd)` (the Venture
patch, 2026-12-11) can use the cost gate without a second contract. One contract only: costgate.Gate. (DRAFT, not connected.)

Conservative on purpose: `reserve` also does `mark_sent`, because the caller sends right after it. A failure between the two
therefore stays PENDING (human reconcile) instead of being released. `commit(token, actual_usd=None)` means the outcome is
unknown: the whole reservation stays held as PENDING. Nothing here releases money.
"""
from __future__ import annotations

import itertools
import os
import time

from .costgate import CostBlocked, Gate, _require_gated_client


class UnitGate:
    def __init__(self, gate: Gate, approval: str, *, client, project: str | None = None):
        _require_gated_client(client)          # the caller's SDK client must be the gate's own (no hidden retries)
        self.gate, self.approval, self.project = gate, approval, project
        self._seq = itertools.count(1)
        self._boot = f"{os.getpid()}-{time.time_ns() // 1_000_000}"

    def reserve(self, *, unit: str, model: str, max_usd) -> str:
        token = f"{unit}:{self._boot}:{next(self._seq)}"
        self.gate.reserve(token, self.project or unit, model, max_usd, self.approval)
        self.gate.mark_sent(token)
        return token

    def commit(self, token: str, *, actual_usd=None) -> None:
        if actual_usd is None:
            self.gate.hold(token, "outcome unknown")
        else:
            self.gate.commit(token, actual_usd)
