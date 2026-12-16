"""Append-only, signed storage for the finance ledger (G-P6-SIGN, synthetic; not connected to anything operating).

hq_core/finance.py keeps the ledger in memory and trusts an approver *id*. Here corrections and manual entries must carry
an HMAC signature of the approver's own key over the exact entry (op "fin_entry", the control plane's instance id and a
one-time nonce, the same `policy.sign` as every other signed operation). The file is a hash chain of such lines, only
ever appended: a changed, removed, reordered or replayed line is found when the store is opened, and `expected_head`
(the line count and hash kept somewhere else) finds a cut-off tail, which a chain alone cannot.

Limits: this checks the signature, it does not decide who may hold a key (policy.py, G-P2-KEYS). The `on_append`
callback is where the Hub audit chain gets its line; wiring it is an operating connection and not done here.
"""
import hashlib
import hmac
import json
import os

from .finance import Ledger
from .policy import canonical, sign

GENESIS = "0" * 64


def _digest(row):
    body = {k: v for k, v in row.items() if k != "hash"}
    return hashlib.sha256(canonical(body).encode()).hexdigest()


class SignedStore:
    def __init__(self, path, instance, keys, approvers, expected_head=None, on_append=None):
        if not isinstance(keys, dict) or not all(isinstance(v, bytes) and len(v) >= 16 for v in keys.values()):
            raise ValueError("keys must map approver ids to secret bytes (16+)")
        self.path, self.instance, self.keys = str(path), instance, dict(keys)
        self.approvers, self.expected_head, self.on_append = tuple(approvers), expected_head, on_append
        if os.path.islink(self.path):
            raise ValueError("store path is a link")
        self._load()

    # ---- reading: replay everything through the same checks a new line goes through ----
    def _load(self):
        self.ledger = Ledger(approvers=self.approvers)
        self._nonces, self.n, self.head = set(), 0, GENESIS
        try:
            with open(self.path, "rb") as handle:
                raw = handle.read()
        except FileNotFoundError:
            raw = b""
        lines = [x for x in raw.decode("utf-8").split("\n") if x]
        if raw and not raw.endswith(b"\n"):
            raise ValueError("store: last line is not complete")
        for number, line in enumerate(lines, 1):
            try:
                row = json.loads(line)
            except ValueError as error:
                raise ValueError("store: line %d is not JSON" % number) from error
            if (not isinstance(row, dict) or row.get("seq") != number or row.get("prev") != self.head
                    or row.get("hash") != _digest(row)):
                raise ValueError("store: chain broken at line %d" % number)
            self._check_signature(row["entry"], row.get("nonce"), row.get("sig"))
            if self.ledger.add(row["entry"]) != "stored":
                raise ValueError("store: line %d does not replay as a stored entry" % number)
            self._take_nonce(row.get("nonce"))
            self.n, self.head = number, row["hash"]
        if self.expected_head is not None:
            n, head = self.expected_head
            if self.n < n:
                raise ValueError("store: shorter than the head kept elsewhere (%d < %d) — tail cut" % (self.n, n))
            if n and self._hash_at(lines, n) != head:
                raise ValueError("store: line %d differs from the head kept elsewhere — rewritten" % n)

    @staticmethod
    def _hash_at(lines, n):
        return json.loads(lines[n - 1])["hash"]

    def _take_nonce(self, nonce):
        if nonce is not None:
            if nonce in self._nonces:
                raise ValueError("store: nonce used twice")
            self._nonces.add(nonce)

    def _check_signature(self, entry, nonce, sig):
        """Entries with an approver need that approver's signature; others must carry none."""
        approver = entry.get("approved_by")
        if approver is None:
            if nonce is not None or sig is not None:
                raise PermissionError("signature on an entry without an approver")
            return
        key = self.keys.get(approver)
        if key is None or not isinstance(nonce, str) or not isinstance(sig, str) or not nonce:
            raise PermissionError("entry with an approver needs that approver's signature")
        if not hmac.compare_digest(sign(key, "fin_entry", entry, nonce, self.instance), sig):
            raise PermissionError("signature does not match this entry")

    # ---- writing ----
    def add(self, entry, nonce=None, sig=None):
        """'stored' or 'duplicate'. Bad signature, replayed nonce or a refused entry raises; nothing is written then."""
        self._check_signature(entry, nonce, sig)
        if nonce is not None and nonce in self._nonces:
            raise PermissionError("nonce already used")
        if self._tail() != (self.n, self.head):
            raise RuntimeError("store changed by someone else — reopen it")
        # Ask a throw-away copy first: the file only ever gets lines that replay as stored.
        trial = SignedStore.__new__(SignedStore)
        trial.ledger = Ledger(approvers=self.approvers)
        for stored in self.ledger.entries.values():
            trial.ledger.add(stored)
        verdict = trial.ledger.add(entry)
        if verdict == "duplicate":
            return "duplicate"
        if verdict != "stored":
            raise ValueError("entry refused: " + str(trial.ledger.review[-1]["detail"]))
        row = {"seq": self.n + 1, "prev": self.head, "entry": entry, "nonce": nonce, "sig": sig}
        row["hash"] = _digest(row)
        line = (canonical(row) + "\n").encode()
        fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            os.write(fd, line)
            os.fsync(fd)
        finally:
            os.close(fd)
        self.ledger.add(entry)
        self._take_nonce(nonce)
        self.n, self.head = row["seq"], row["hash"]
        if self.on_append is not None:
            self.on_append("finance_entry", {"seq": self.n, "hash": self.head, "entry_id": entry["entry_id"]})
        return "stored"

    def _tail(self):
        try:
            with open(self.path, "rb") as handle:
                lines = [x for x in handle.read().decode("utf-8").split("\n") if x]
        except FileNotFoundError:
            return 0, GENESIS
        return (len(lines), json.loads(lines[-1])["hash"]) if lines else (0, GENESIS)
