"""Signed, append-only, hash-chained log: the part finance_store.py and memory_store.py share (synthetic).

A line = {seq, prev, entry, nonce, sig, hash}. A subclass says what an entry is (`_fresh`, `_replay`, `_signer_of`);
this class does what must be the same everywhere: the signature is the signer's own HMAC (`policy.sign`) over the exact
entry, the control plane's instance id and a one-time nonce; the file is only ever appended; opening the file replays
every line through the same checks as a new one, so a changed, removed, reordered, forged or replayed line is found;
`expected_head` (line count and hash kept somewhere else) finds a cut-off tail, which a chain alone cannot.
It decides nothing about who may hold a key (policy.py, G-P2-KEYS). `on_append` is where the Hub audit chain gets its
line; wiring it is an operating connection and not done here.
"""
import copy
import hashlib
import hmac
import json
import os

from .policy import canonical, sign

GENESIS = "0" * 64


def _digest(row):
    body = {k: v for k, v in row.items() if k != "hash"}
    return hashlib.sha256(canonical(body).encode()).hexdigest()


class SignedLog:
    op = "log_entry"
    event = "log_entry"

    def __init__(self, path, instance, keys, expected_head=None, on_append=None):
        if not isinstance(keys, dict) or not all(isinstance(v, bytes) and len(v) >= 16 for v in keys.values()):
            raise ValueError("keys must map signer ids to secret bytes (16+)")
        self.path, self.instance, self.keys = str(path), instance, dict(keys)
        self.expected_head, self.on_append = expected_head, on_append
        if os.path.islink(self.path):
            raise ValueError("store path is a link")
        self._load()

    # ---- what a subclass provides ----
    def _fresh(self, replay):
        """A new empty target (the object the entries build). `replay` = True when rebuilding from the file."""
        raise NotImplementedError

    def _replay(self, target, entry):
        """Apply one entry → 'stored' | 'duplicate' | anything else (refused)."""
        raise NotImplementedError

    def _signer_of(self, entry):
        """The id whose signature this entry needs, or None for an entry that carries none."""
        raise NotImplementedError

    def _entry_id(self, entry):
        return None

    # ---- reading ----
    def _load(self):
        self.state = self._fresh(True)
        self._nonces, self.n, self.head = set(), 0, GENESIS
        try:
            with open(self.path, "rb") as handle:
                raw = handle.read()
        except FileNotFoundError:
            raw = b""
        if raw and not raw.endswith(b"\n"):
            raise ValueError("store: last line is not complete")
        lines = [x for x in raw.decode("utf-8").split("\n") if x]
        for number, line in enumerate(lines, 1):
            try:
                row = json.loads(line)
            except ValueError as error:
                raise ValueError("store: line %d is not JSON" % number) from error
            if (not isinstance(row, dict) or row.get("seq") != number or row.get("prev") != self.head
                    or row.get("hash") != _digest(row)):
                raise ValueError("store: chain broken at line %d" % number)
            self._check_signature(row.get("entry"), row.get("nonce"), row.get("sig"))
            if self._replay(self.state, row["entry"]) != "stored":
                raise ValueError("store: line %d does not replay as a stored entry" % number)
            self._take_nonce(row.get("nonce"))
            self.n, self.head = number, row["hash"]
        if self.expected_head is not None:
            n, head = self.expected_head
            if self.n < n:
                raise ValueError("store: shorter than the head kept elsewhere (%d < %d) — tail cut" % (self.n, n))
            if n and json.loads(lines[n - 1])["hash"] != head:
                raise ValueError("store: line %d differs from the head kept elsewhere — rewritten" % n)
        self._loaded()

    def _loaded(self):
        """Hook: the file has been replayed completely."""

    def _take_nonce(self, nonce):
        if nonce is not None:
            if nonce in self._nonces:
                raise ValueError("store: nonce used twice")
            self._nonces.add(nonce)

    def _check_signature(self, entry, nonce, sig):
        signer = self._signer_of(entry)
        if signer is None:
            if nonce is not None or sig is not None:
                raise PermissionError("signature on an entry that needs none")
            return
        key = self.keys.get(signer)
        if key is None or not isinstance(nonce, str) or not isinstance(sig, str) or not nonce:
            raise PermissionError("entry needs its signer's signature")
        if not hmac.compare_digest(sign(key, self.op, entry, nonce, self.instance), sig):
            raise PermissionError("signature does not match this entry")

    # ---- writing ----
    def add(self, entry, nonce=None, sig=None):
        """'stored' or 'duplicate'. Bad signature, replayed nonce or a refused entry raises; nothing is written then."""
        self._check_signature(entry, nonce, sig)
        if nonce is not None and nonce in self._nonces:
            raise PermissionError("nonce already used")
        if self._tail() != (self.n, self.head):
            raise RuntimeError("store changed by someone else — reopen it")
        trial = copy.deepcopy(self.state)          # ask a copy first: the file only gets lines that replay as stored
        verdict = self._replay(trial, entry)
        if verdict == "duplicate":
            return "duplicate"
        if verdict != "stored":
            raise ValueError("entry refused")
        row = {"seq": self.n + 1, "prev": self.head, "entry": entry, "nonce": nonce, "sig": sig}
        row["hash"] = _digest(row)
        line = (canonical(row) + "\n").encode()
        fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            os.write(fd, line)
            os.fsync(fd)
        finally:
            os.close(fd)
        self.state = trial
        self._take_nonce(nonce)
        self.n, self.head = row["seq"], row["hash"]
        if self.on_append is not None:
            self.on_append(self.event, {"seq": self.n, "hash": self.head, "entry_id": self._entry_id(entry)})
        return "stored"

    def _tail(self):
        try:
            with open(self.path, "rb") as handle:
                lines = [x for x in handle.read().decode("utf-8").split("\n") if x]
        except FileNotFoundError:
            return 0, GENESIS
        return (len(lines), json.loads(lines[-1])["hash"]) if lines else (0, GENESIS)
