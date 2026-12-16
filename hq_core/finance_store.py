"""Signed append-only storage for the finance ledger (G-P6-SIGN, synthetic; not connected to anything operating).

hq_core/finance.py keeps the ledger in memory and trusts an approver *id*. Here corrections and manual entries must carry
the approver's own signature over the exact entry (op "fin_entry"); the file is the hash chain of hq_core/signed_log.py.
Entries without an approver (Hub settlements) are stored unsigned.
"""
from .finance import Ledger
from .signed_log import SignedLog


class SignedStore(SignedLog):
    op = "fin_entry"
    event = "finance_entry"

    def __init__(self, path, instance, keys, approvers, expected_head=None, on_append=None, chain_key=None, strict=False):
        self.approvers = tuple(approvers)
        super().__init__(path, instance, keys, expected_head, on_append, chain_key, strict)

    @property
    def ledger(self):
        return self.state

    def _fresh(self, replay):
        return Ledger(approvers=self.approvers)

    def _replay(self, target, entry):
        return target.add(entry)

    def _signer_of(self, entry):
        return entry.get("approved_by") if isinstance(entry, dict) else None

    def _entry_id(self, entry):
        return entry["entry_id"]
