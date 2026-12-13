"""Test-only helpers for hq_cost. The real Gate has no switch to turn approvals off and refuses unsigned human actions;
tests get a subclass that (a) can run without approvals and (b) signs with a fake pinned key unless a test passes its own."""
import hashlib

from hq_cost import costgate as cg

_AUTO = object()


def fake_sig(ledger_id, kind, *fields):
    return "sig:" + hashlib.sha256(cg.approval_message(kind, ledger_id, *fields)).hexdigest()


class TestClient:
    """Stands for gated_anthropic_client(): blessed, no SDK retries."""
    max_retries = 0


TEST_CLIENT = TestClient()
cg._BLESSED.add(TEST_CLIENT)


def guarded_call(gate, *, call_id, project, model, est_usd, send, cost_of, client=TEST_CLIENT, approval=None):
    """Test-only: manual estimate and caller-supplied cost, through the same protocol code (the real API takes neither)."""
    return cg._guarded(gate, reserve=lambda: gate._reserve(call_id, project, model, est_usd, approval), call_id=call_id, model=model,
                       max_output=10 ** 9, send=send, cost_of=cost_of, client=client)


def run_with_retries(gate, *, base_id, project, model, est_usd, send, cost_of, client=TEST_CLIENT, max_attempts=3,
                     retryable=lambda e: False, sleep=lambda s: None, backoff_s=1.0, approval=None):
    return cg._retrying(lambda cid: guarded_call(gate, call_id=cid, project=project, model=model, est_usd=est_usd, send=send,
                                                 cost_of=cost_of, client=client, approval=approval),
                        base_id, max_attempts, retryable, sleep, backoff_s)


def VERIFY(message: bytes, signature: str) -> bool:
    return signature == "sig:" + hashlib.sha256(message).hexdigest()


class AutoCaps:
    """Test convenience: a project without a cap chain gets one signed, ceiling-sized row (the real Gate denies it: K4)."""
    auto_caps = True

    def _reserve(self, call_id, project, *a, **k):
        if self.auto_caps and project and cg._ID.match(project):
            try:
                have = self._cap_chain(project)
            except Exception:
                have = True                               # a broken chain must stay broken: tests for it use auto_caps=False
            if not have:
                try:
                    self.set_project_cap(project, "2000-01", cg.MONTH_CEILING_MICRO // cg.MICRO)
                except cg.CostBlocked:
                    pass                                  # another writer made it first
        return super()._reserve(call_id, project, *a, **k)

    def set_project_cap(self, project, period, cap_usd, signature=_AUTO):
        if signature is _AUTO:
            signature = fake_sig(self.ledger_id, "project_cap", *self.cap_fields(project, period, cap_usd))
        return super().set_project_cap(project, period, cap_usd, signature)


class TGate(AutoCaps, cg.Gate):
    def __init__(self, *a, require_approval=True, auto_caps=True, **kw):
        kw.setdefault("grant_verifier", VERIFY)
        super().__init__(*a, **kw)
        self.require_approval = require_approval          # instance attribute: only test code can do this
        self.auto_caps = auto_caps

    def reserve(self, *a, **k):                           # manual estimates exist in tests only (the real Gate has no such method)
        return self._reserve(*a, **k)

    def grant(self, approval_id, project, max_usd, max_calls, expires_ms, *, signature=_AUTO, **kw):
        if signature is _AUTO:
            signature = fake_sig(self.ledger_id, "grant", approval_id, project, cg.to_micro(max_usd), max_calls, expires_ms)
        return super().grant(approval_id, project, max_usd, max_calls, expires_ms, signature=signature, **kw)

    def reconcile(self, call_id, actual_usd, *, signature=_AUTO, **kw):
        if signature is _AUTO:
            try:
                signature = fake_sig(self.ledger_id, "reconcile", call_id, cg.to_micro(actual_usd, allow_zero=True))
            except cg.CostBlocked:
                signature = "x"
        return super().reconcile(call_id, actual_usd, signature=signature, **kw)

    def ack_overrun(self, project, *, signature=_AUTO, **kw):
        if signature is _AUTO:
            fz = self.db.execute("SELECT call_id, since_ms FROM freezes WHERE project=?", (project,)).fetchone()
            signature = fake_sig(self.ledger_id, "ack_overrun", project, fz["call_id"], fz["since_ms"]) if fz else "x"
        return super().ack_overrun(project, signature=signature, **kw)

    def seed_opening(self, project, period, usd, *, signature=_AUTO, **kw):
        if signature is _AUTO:
            signature = fake_sig(self.ledger_id, "seed_opening", project, period, cg.to_micro(usd))
        return super().seed_opening(project, period, usd, signature=signature, **kw)
