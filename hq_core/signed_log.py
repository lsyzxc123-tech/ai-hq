"""Signed, append-only, hash-chained log: the part finance_store.py and memory_store.py share (synthetic).

A line = {seq, prev, entry, nonce, sig, hash}. A subclass says what an entry is (`_fresh`, `_replay`, `_signer_of`);
this class does what must be the same everywhere: the signature is the signer's own HMAC (`policy.sign`) over the exact
entry, the control plane's instance id and a one-time nonce; the file is only ever appended; opening the file replays
every line through the same checks as a new one, so a changed, removed, reordered, forged or replayed line is found;
`expected_head` (line count and hash kept somewhere else) finds a cut-off tail, which a chain alone cannot.
It decides nothing about who may hold a key (policy.py, G-P2-KEYS). `on_append` is where the Hub audit chain gets its
line; wiring it is an operating connection and not done here.

Hardening (all optional so the plain form keeps working; `strict=True` demands them):
- `chain_key`: a secret held by the writer (not a signer's key). Every line then carries `mac` = HMAC(chain_key, line hash),
  so a line without a signer (a Hub settlement, say) cannot be forged or the chain re-built by someone who can only write
  the file. Losing the key makes an old file unreadable on purpose: that is the same as losing the signer keys.
- `strict=True`: needs `chain_key` and an `expected_head` (n, hash) kept elsewhere (use (0, GENESIS) for a new file).
- a write that fails half way (disk full, short write) is cut back to the size before it, and a torn last line left by a
  crash can be set aside by `repair_incomplete_tail()` — an explicit operator step, never done by opening the file.
- one writer at a time: an exclusive lock on `<path>.lock` (fcntl, or msvcrt on Windows) around check-and-append.
- `on_append` failing after the line is on disk does not make the write look failed (a retry would be refused anyway):
  the error is kept in `append_error` and the call still returns 'stored'.
Still not covered: the lock is advisory (a writer that ignores it), and `expected_head` has to be kept on another host.
"""
import copy
import hashlib
import hmac
import json
import math
import os
import sys
from contextlib import contextmanager

from .policy import canonical, sign

GENESIS = "0" * 64


def _digest(row):
    body = {k: v for k, v in row.items() if k not in ("hash", "mac")}
    return hashlib.sha256(canonical(body).encode()).hexdigest()


class SignedLog:
    op = "log_entry"
    event = "log_entry"

    def __init__(self, path, instance, keys, expected_head=None, on_append=None, chain_key=None, strict=False):
        if not isinstance(keys, dict) or not all(isinstance(v, bytes) and len(v) >= 16 for v in keys.values()):
            raise ValueError("keys must map signer ids to secret bytes (16+)")
        if chain_key is not None and not (isinstance(chain_key, bytes) and len(chain_key) >= 16):
            raise ValueError("chain_key must be secret bytes (16+)")
        if expected_head is not None and not (isinstance(expected_head, (tuple, list)) and len(expected_head) == 2
                                              and type(expected_head[0]) is int and expected_head[0] >= 0
                                              and isinstance(expected_head[1], str)):
            raise ValueError("expected_head must be (line count, hash)")
        if strict and (chain_key is None or expected_head is None):
            raise ValueError("strict store needs chain_key and expected_head")
        self.path, self.instance, self.keys = str(path), instance, dict(keys)
        self.expected_head, self.on_append, self.chain_key, self.strict = expected_head, on_append, chain_key, strict
        self.append_error = None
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
            self._check_mac(row)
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

    def _mac(self, row_hash):
        return hmac.new(self.chain_key, ("chain:%s:%s" % (self.instance, row_hash)).encode(), hashlib.sha256).hexdigest()

    def _check_mac(self, row):
        if self.chain_key is None:
            if "mac" in row:
                raise PermissionError("store: line carries a chain mac but no chain_key was given")
            return
        mac = row.get("mac")
        if not isinstance(mac, str) or not hmac.compare_digest(self._mac(row["hash"]), mac):
            raise PermissionError("store: chain mac wrong at line %s — written by someone without the chain key" % row.get("seq"))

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
    @staticmethod
    def _plain(x, depth=0):
        """Only what survives a JSON round trip unchanged: str keys, str/int/float/bool/None, lists (tuples count as lists)."""
        if depth > 32:
            return False
        if isinstance(x, dict):
            return all(type(k) is str and SignedLog._plain(v, depth + 1) for k, v in x.items())
        if isinstance(x, (list, tuple)):
            return all(SignedLog._plain(v, depth + 1) for v in x)
        return x is None or type(x) in (str, int, bool) or (type(x) is float and math.isfinite(x))

    @contextmanager
    def _lock(self):
        handle = open(self.path + ".lock", "a+b")
        try:
            if sys.platform == "win32":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                if sys.platform == "win32":
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()

    def add(self, entry, nonce=None, sig=None):
        """'stored' or 'duplicate'. Bad signature, replayed nonce or a refused entry raises; nothing is written then."""
        if not self._plain(entry):
            raise ValueError("entry must be plain JSON (str keys, no sets or bytes)")
        entry = json.loads(canonical(entry))       # exactly what the file will say (tuples become lists); the caller keeps no handle
        self._check_signature(entry, nonce, sig)
        with self._lock():
            if nonce is not None and nonce in self._nonces:
                raise PermissionError("nonce already used")
            if self._tail() != (self.n, self.head):
                raise RuntimeError("store changed by someone else — reopen it")
            trial = copy.deepcopy(self.state)      # ask a copy first: the file only gets lines that replay as stored
            verdict = self._replay(trial, entry)
            if verdict == "duplicate":
                return "duplicate"
            if verdict != "stored":
                raise ValueError("entry refused")
            row = {"seq": self.n + 1, "prev": self.head, "entry": entry, "nonce": nonce, "sig": sig}
            row["hash"] = _digest(row)
            if self.chain_key is not None:
                row["mac"] = self._mac(row["hash"])
            self._append((canonical(row) + "\n").encode())
            self.state = trial
            self._take_nonce(nonce)
            self.n, self.head = row["seq"], row["hash"]
        if self.on_append is not None:
            try:
                self.on_append(self.event, {"seq": self.n, "hash": self.head, "entry_id": self._entry_id(entry)})
            except Exception as error:             # the line is on disk: report it stored, keep the reason
                self.append_error = "%s: %s" % (type(error).__name__, error)
        return "stored"

    def _append(self, line):
        """Write the whole line or leave the file as it was."""
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        fd = os.open(self.path, flags, 0o600)
        try:
            before = os.fstat(fd).st_size
            try:
                view = memoryview(line)
                while view:
                    written = os.write(fd, view)
                    if written <= 0:
                        raise OSError("short write")
                    view = view[written:]
                os.fsync(fd)
            except BaseException:
                try:
                    os.ftruncate(fd, before)       # cut the half line back off
                    os.fsync(fd)
                except OSError:
                    pass
                raise
        finally:
            os.close(fd)

    def repair_incomplete_tail(self):
        """Operator step after a crash left a last line without its newline: move that fragment to `<path>.torn`, cut it off
        and reopen. Returns the number of bytes set aside (0 = nothing to do). Refuses if the complete lines do not verify:
        a file that is damaged elsewhere is not 'repaired' here."""
        with self._lock():
            try:
                with open(self.path, "rb") as handle:
                    raw = handle.read()
            except FileNotFoundError:
                return 0
            if not raw or raw.endswith(b"\n"):
                return 0
            keep = raw[:raw.rfind(b"\n") + 1]
            fragment = raw[len(keep):]
            try:
                json.loads(fragment)
                whole = True
            except ValueError:
                whole = False
            if whole:                                  # a complete line that only lacks its newline: do not drop the entry
                with open(self.path, "ab") as handle:
                    handle.write(b"\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                try:
                    self._load()
                except ValueError:
                    with open(self.path, "r+b") as handle:
                        handle.truncate(len(raw))
                    raise
                return 1
            saved = self.path
            check = self.path + ".check"
            with open(check, "wb") as handle:
                handle.write(keep)
            try:
                self.path = check
                self._load()
            finally:
                self.path = saved
                os.unlink(check)
            with open(self.path + ".torn", "ab") as handle:
                handle.write(fragment + b"\n")
            with open(self.path, "r+b") as handle:
                handle.truncate(len(keep))
                handle.flush()
                os.fsync(handle.fileno())
            self._load()
            return len(fragment)

    def _tail(self):
        try:
            with open(self.path, "rb") as handle:
                lines = [x for x in handle.read().decode("utf-8").split("\n") if x]
        except FileNotFoundError:
            return 0, GENESIS
        return (len(lines), json.loads(lines[-1])["hash"]) if lines else (0, GENESIS)
