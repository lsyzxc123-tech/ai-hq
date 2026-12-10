"""Test-only helpers for hq_cost. The real Gate has no switch to turn approvals off and refuses unsigned human actions;
tests get a subclass that (a) can run without approvals and (b) signs with a fake pinned key unless a test passes its own."""
import hashlib

from hq_cost import costgate as cg

_AUTO = object()


def fake_sig(kind, *fields):
    return "sig:" + hashlib.sha256(cg.approval_message(kind, *fields)).hexdigest()


def VERIFY(message: bytes, signature: str) -> bool:
    return signature == "sig:" + hashlib.sha256(message).hexdigest()


class TGate(cg.Gate):
    def __init__(self, *a, require_approval=True, **kw):
        kw.setdefault("grant_verifier", VERIFY)
        super().__init__(*a, **kw)
        self.require_approval = require_approval          # instance attribute: only test code can do this

    def grant(self, approval_id, project, max_usd, max_calls, expires_ms, *, signature=_AUTO, **kw):
        if signature is _AUTO:
            signature = fake_sig("grant", approval_id, project, cg.to_micro(max_usd), max_calls, expires_ms)
        return super().grant(approval_id, project, max_usd, max_calls, expires_ms, signature=signature, **kw)

    def reconcile(self, call_id, actual_usd, *, signature=_AUTO, **kw):
        if signature is _AUTO:
            try:
                signature = fake_sig("reconcile", call_id, cg.to_micro(actual_usd, allow_zero=True))
            except cg.CostBlocked:
                signature = "x"
        return super().reconcile(call_id, actual_usd, signature=signature, **kw)

    def ack_overrun(self, project, *, signature=_AUTO, **kw):
        if signature is _AUTO:
            signature = fake_sig("ack_overrun", project)
        return super().ack_overrun(project, signature=signature, **kw)

    def seed_opening(self, project, period, usd, *, signature=_AUTO, **kw):
        if signature is _AUTO:
            signature = fake_sig("seed_opening", project, period, cg.to_micro(usd))
        return super().seed_opening(project, period, usd, signature=signature, **kw)
