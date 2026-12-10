"""HQ cost gate: one persistent, atomic reservation ledger in front of every paid model call (Claude, 2026-12-11, DRAFT).

Why: the engines check a budget, call, and record afterwards. Nothing is held while a call is in flight, so a
process that dies mid-call leaves no trace, parallel callers pass the same check together, and SDK retries are charges
nobody reserved (audit 2026-12-11, `audit/비용통제_야간_2026-12-11.md`). This module is the shared fix; it is stdlib only
so any engine can vendor one file. Nothing imports it yet: wiring is frozen (see docs/COST_GATE_DESIGN.md).

Protocol (every paid call, in this order):
    reserve  -> mark_sent -> <send the request> -> commit(actual)
                    \\-> release_unsent (only if nothing was sent)      \\-> hold (sent, outcome unknown) -> PENDING

States (same words as TrialCap and the charter; Hub 'settled' = COMMITTED, Hub 'unknown' = PENDING):
    RESERVED   worst-case estimate held before anything leaves the machine
    COMMITTED  real cost from the reply's usage; the difference to the estimate is returned to the budget
    PENDING    sent (or maybe sent) and the cost is unknown. Its whole reservation stays counted. Nothing in this
               module releases it: only `reconcile` by a named human with evidence.
    RELEASED   refused before anything was sent (the only state that gives a reservation back without a human)

Money is whole micro-USD (integers). NaN, infinity, negatives, booleans and strings never become money.
Fail closed: any ledger problem (missing file, locked too long, corrupt, full disk, clock moved back, schema
unknown) raises `CostBlocked` and the caller must not send. `Busy` (too many calls in flight) is a CostBlocked
that is safe to retry later.

The month cap can be lowered by configuration, never raised above MONTH_CEILING_MICRO (the $50 rule).
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from decimal import ROUND_CEILING, Decimal, InvalidOperation

MICRO = 1_000_000
MONTH_CEILING_MICRO = 50 * MICRO     # hard ceiling in code: configuration may lower the cap, never raise it
MAX_CALL_MICRO = 1 * MICRO           # one call above this needs a human decision (cost rule: $1 per run)
SCHEMA_VERSION = 2
DEFAULT_MAX_INFLIGHT = 1                   # first runs: one paid call at a time (user 12-11); raise only by a recorded decision
MAX_APPROVAL_TTL_MS = 30 * 24 * 3600 * 1000  # an approval can be granted for at most 30 days
DEFAULT_LEASE_MS = 30 * 60 * 1000          # a reservation with no heartbeat for this long is orphaned
DEFAULT_STALE_MS = 7 * 24 * 3600 * 1000    # PENDING this old blocks its project until a human reconciles
CLOCK_TOLERANCE_MS = 5 * 60 * 1000
MAX_ATTEMPTS = 6

RESERVED, COMMITTED, PENDING, RELEASED = "RESERVED", "COMMITTED", "PENDING", "RELEASED"
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:#@/+-]{0,119}$")
_SCHEMA = (
    """CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)""",
    """CREATE TABLE calls (
        call_id TEXT PRIMARY KEY, project TEXT NOT NULL, model TEXT NOT NULL, period TEXT NOT NULL,
        est_micro INTEGER NOT NULL CHECK(est_micro > 0), actual_micro INTEGER CHECK(actual_micro IS NULL OR actual_micro >= 0),
        state TEXT NOT NULL CHECK(state IN ('RESERVED','COMMITTED','PENDING','RELEASED')),
        sent INTEGER NOT NULL DEFAULT 0 CHECK(sent IN (0,1)), overrun INTEGER NOT NULL DEFAULT 0,
        reserved_ms INTEGER NOT NULL, beat_ms INTEGER NOT NULL, closed_ms INTEGER, reason TEXT NOT NULL DEFAULT '',
        approval_id TEXT)""",
    """CREATE TABLE approvals (approval_id TEXT PRIMARY KEY, project TEXT NOT NULL, max_micro INTEGER NOT NULL CHECK(max_micro > 0),
        max_calls INTEGER NOT NULL CHECK(max_calls > 0), expires_ms INTEGER NOT NULL, granted_ms INTEGER NOT NULL,
        actor TEXT NOT NULL, evidence TEXT NOT NULL, revoked_ms INTEGER)""",
    """CREATE INDEX calls_period ON calls(period, state)""",
    """CREATE TABLE project_caps (project TEXT NOT NULL, period TEXT NOT NULL, cap_micro INTEGER NOT NULL CHECK(cap_micro >= 0),
        PRIMARY KEY(project, period))""",
    """CREATE TABLE audit (id INTEGER PRIMARY KEY, at INTEGER NOT NULL, call_id TEXT, op TEXT NOT NULL, detail TEXT NOT NULL)""",
)


class CostBlocked(RuntimeError):
    """No paid call may be sent. Raised for every refusal and every ledger fault (fail closed)."""


class Busy(CostBlocked):
    """Too many calls in flight. Nothing was reserved; retry later."""


class DuplicateCall(CostBlocked):
    """This call id already exists. A second send under the same id is never allowed."""


def to_micro(value, *, name: str = "usd", allow_zero: bool = False) -> int:
    """Dollars -> whole micro-USD, rounded UP. Refuses bool, str, NaN, infinity, negatives and absurd sizes."""
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise CostBlocked(f"{name}: not a number")
    try:
        d = Decimal(value) if isinstance(value, (int, Decimal)) else Decimal(repr(value))
    except (InvalidOperation, ValueError):
        raise CostBlocked(f"{name}: not a number") from None
    if not d.is_finite():
        raise CostBlocked(f"{name}: not finite")
    if d < 0 or (d == 0 and not allow_zero):
        raise CostBlocked(f"{name}: must be {'>= 0' if allow_zero else '> 0'}")
    if d > Decimal(10 ** 6):
        raise CostBlocked(f"{name}: too large")
    return int((d * MICRO).to_integral_value(rounding=ROUND_CEILING))


def period_of(at_ms: int) -> str:
    """Budget month = UTC calendar month (same rule as the Hub and the Console)."""
    return time.strftime("%Y-%m", time.gmtime(at_ms // 1000))


def _ident(value, name):
    if not isinstance(value, str) or not _ID.match(value):
        raise CostBlocked(f"{name}: invalid identifier")
    return value


def attempt_id(base: str, n: int) -> str:
    """Call id of the n-th attempt of one logical request: every attempt is its own reservation."""
    _ident(base, "call_id")
    if type(n) is not int or not 1 <= n <= MAX_ATTEMPTS:
        raise CostBlocked("attempt out of range")
    return f"{base}#a{n}"


def retries_of(client) -> int:
    """SDK-level hidden retries of a client. Unknown = refuse: a retry the gate cannot see is a charge nobody reserved."""
    n = getattr(client, "max_retries", None)
    if type(n) is not int or n < 0:
        raise CostBlocked("cannot read the client's max_retries; build it with max_retries=0")
    return n


def worst_case_usd(input_tokens: int, max_output_tokens: int, in_per_mtok, out_per_mtok):
    """Upper bound of one call from its own limits: input tokens + the full output allowance, nothing cached.
    Use this instead of a hand-typed estimate. Prices come from the caller (see the price table in the design doc)."""
    for v, n in ((input_tokens, "input_tokens"), (max_output_tokens, "max_output_tokens")):
        if type(v) is not int or v < 0:
            raise CostBlocked(f"{n}: must be a non-negative integer")
    i, o = to_micro(in_per_mtok, name="in price"), to_micro(out_per_mtok, name="out price")
    return Decimal(input_tokens * i + max_output_tokens * o) / Decimal(MICRO) / Decimal(MICRO)


class Gate:
    """One connection to the central cost ledger. Safe across threads and processes (SQLite file, same host)."""

    def __init__(self, path, *, create: bool = False, clock=None, cap_micro: int | None = None,
                 max_inflight: int = DEFAULT_MAX_INFLIGHT, lease_ms: int = DEFAULT_LEASE_MS,
                 stale_ms: int = DEFAULT_STALE_MS, busy_ms: int = 5000,
                 require_approval: bool = True):
        self.clock = clock or (lambda: time.time_ns() // 1_000_000)
        self.path = str(path)
        self._busy_ms = busy_ms
        if type(require_approval) is not bool:
            raise CostBlocked("require_approval must be a bool")
        self.require_approval = require_approval
        for v, n in ((max_inflight, "max_inflight"), (lease_ms, "lease_ms"), (stale_ms, "stale_ms")):
            if type(v) is not int or v <= 0:
                raise CostBlocked(f"{n}: must be a positive integer")
        self.max_inflight, self.lease_ms, self.stale_ms = max_inflight, lease_ms, stale_ms
        want = MONTH_CEILING_MICRO if cap_micro is None else cap_micro
        if type(want) is not int or not 0 < want <= MONTH_CEILING_MICRO:
            raise CostBlocked("cap_micro must be a positive integer not above the monthly ceiling")
        self._cap_cfg = want
        try:
            if self.path != ":memory:" and not os.path.exists(self.path) and not create:
                raise CostBlocked("cost ledger file is missing (refusing to start from an empty ledger)")
            self.db = sqlite3.connect(self.path, timeout=busy_ms / 1000, isolation_level=None)
            self.db.row_factory = sqlite3.Row
            self.db.execute(f"PRAGMA busy_timeout={int(busy_ms)}")
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.execute("PRAGMA synchronous=FULL")
            if self.path != ":memory:" and self.db.execute("PRAGMA journal_mode=WAL").fetchone()[0].lower() != "wal":
                raise CostBlocked("this filesystem does not support WAL; the ledger must be on local disk")
            self._init_or_check(create)
            if create and self.path != ":memory:":
                try:
                    os.chmod(self.path, 0o600)
                except OSError:
                    pass
        except CostBlocked:
            self.close()
            raise
        except sqlite3.Error as e:
            self.close()
            raise CostBlocked(f"cost ledger unavailable: {type(e).__name__}") from None

    # ---- setup -------------------------------------------------------------------------------------------------
    def _init_or_check(self, create):
        has = self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='calls'").fetchone()
        if not has:
            if not create:
                raise CostBlocked("cost ledger has no schema (refusing to start from an empty ledger)")
            self.db.execute("BEGIN IMMEDIATE")
            try:
                for stmt in _SCHEMA:
                    self.db.execute(stmt)
                self.db.execute("INSERT INTO meta VALUES('schema_version',?)", (str(SCHEMA_VERSION),))
                self.db.execute("INSERT INTO meta VALUES('cap_micro',?)", (str(self._cap_cfg),))
                self.db.execute("INSERT INTO meta VALUES('clock_floor',?)", (str(self.clock()),))
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
        if self.db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise CostBlocked("cost ledger failed its integrity check")
        ver = self.db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        if ver is None or ver[0] != str(SCHEMA_VERSION):
            raise CostBlocked("cost ledger schema version is not the expected one")

    def close(self):
        try:
            db = getattr(self, "db", None)
            if db is not None:
                db.close()
        except sqlite3.Error:
            pass

    # ---- helpers -----------------------------------------------------------------------------------------------
    def _now(self) -> int:
        n = self.clock()
        if type(n) is not int or n < 0:
            raise CostBlocked("clock returned an invalid time")
        return n

    def _tx(self):
        """Run `fn(now)` as one IMMEDIATE transaction. Any fault rolls back and blocks."""
        outer = self

        class _T:
            def __enter__(s):
                try:
                    outer.db.execute("BEGIN IMMEDIATE")
                except sqlite3.Error as e:
                    raise CostBlocked(f"cost ledger unavailable: {type(e).__name__}") from None
                s.now = outer._now()
                return s

            def __exit__(s, et, ev, tb):
                try:
                    if et is None:
                        outer.db.execute("COMMIT")
                    else:
                        outer.db.execute("ROLLBACK")
                except sqlite3.Error as e:
                    if et is None:
                        raise CostBlocked(f"cost ledger commit failed: {type(e).__name__}") from None
                if et is not None and issubclass(et, sqlite3.Error):
                    raise CostBlocked(f"cost ledger unavailable: {type(ev).__name__}: {ev}"[:200]) from None
                return False
        return _T()

    def _check_clock(self, now):
        floor = int(self.db.execute("SELECT value FROM meta WHERE key='clock_floor'").fetchone()[0])
        if now + CLOCK_TOLERANCE_MS < floor:
            raise CostBlocked("clock moved backwards; the budget month and leases cannot be trusted")
        if now > floor:
            self.db.execute("UPDATE meta SET value=? WHERE key='clock_floor'", (str(now),))

    def _audit(self, now, call_id, op, detail=None):
        self.db.execute("INSERT INTO audit(at,call_id,op,detail) VALUES(?,?,?,?)",
                        (now, call_id, op, json.dumps(detail or {}, sort_keys=True)[:400]))

    def _cap(self) -> int:
        stored = int(self.db.execute("SELECT value FROM meta WHERE key='cap_micro'").fetchone()[0])
        return min(stored, self._cap_cfg, MONTH_CEILING_MICRO)

    @staticmethod
    def _held(period_filter="period=?"):
        # COMMITTED counts its real cost; RESERVED and PENDING count the whole reservation; RELEASED counts nothing
        return (f"SELECT COALESCE(SUM(CASE state WHEN 'COMMITTED' THEN actual_micro WHEN 'RELEASED' THEN 0 ELSE est_micro END),0) "
                f"FROM calls WHERE {period_filter}")

    def _sweep(self, now):
        """Orphaned reservations (no heartbeat within the lease) become PENDING. Never RELEASED: money may be spent."""
        rows = self.db.execute("SELECT call_id, sent FROM calls WHERE state='RESERVED' AND beat_ms < ?",
                               (now - self.lease_ms,)).fetchall()
        for r in rows:
            reason = "orphan_sent" if r["sent"] else "orphan_unsent"
            self.db.execute("UPDATE calls SET state='PENDING', reason=?, closed_ms=NULL WHERE call_id=?", (reason, r["call_id"]))
            self._audit(now, r["call_id"], "orphan", {"reason": reason})
        return len(rows)

    # ---- protocol ----------------------------------------------------------------------------------------------
    def reserve(self, call_id: str, project: str, model: str, est_usd, approval: str | None = None) -> str:
        """Hold the worst-case cost of one call. Returns the call id on success; anything else means do not send."""
        _ident(call_id, "call_id"); _ident(project, "project"); _ident(model, "model")
        est = to_micro(est_usd, name="estimate")
        if approval is not None:
            _ident(approval, "approval")
        if approval is None and self.require_approval:
            raise CostBlocked("no approval id: every paid call needs a granted, unexpired approval (silence is not approval)")
        if est > MAX_CALL_MICRO:
            raise CostBlocked("estimate above the per-call limit; a human decision is needed")
        with self._tx() as t:
            self._check_clock(t.now)
            self._sweep(t.now)
            if self.db.execute("SELECT 1 FROM calls WHERE call_id=?", (call_id,)).fetchone():
                raise DuplicateCall(f"call id already used: {call_id}")
            period = period_of(t.now)
            stale = self.db.execute(
                "SELECT call_id FROM calls WHERE project=? AND state='PENDING' AND reserved_ms < ? LIMIT 1",
                (project, t.now - self.stale_ms)).fetchone()
            if stale:
                raise CostBlocked(f"project has unreconciled PENDING cost older than the stale limit ({stale[0]})")
            if approval is not None:
                self._check_approval(t.now, approval, project, est)
            inflight = self.db.execute("SELECT COUNT(*) FROM calls WHERE state='RESERVED'").fetchone()[0]
            if inflight >= self.max_inflight:
                raise Busy(f"{inflight} paid calls in flight (limit {self.max_inflight})")
            month = self.db.execute(self._held(), (period,)).fetchone()[0]
            if month + est > self._cap():
                raise CostBlocked("monthly cap would be exceeded")
            pc = self.db.execute("SELECT cap_micro FROM project_caps WHERE project=? AND period=?", (project, period)).fetchone()
            if pc is not None:
                used = self.db.execute(self._held("period=? AND project=?"), (period, project)).fetchone()[0]
                if used + est > pc[0]:
                    raise CostBlocked("project cap would be exceeded")
            self.db.execute(
                "INSERT INTO calls(call_id,project,model,period,est_micro,state,reserved_ms,beat_ms,approval_id) VALUES(?,?,?,?,?, 'RESERVED',?,?,?)",
                (call_id, project, model, period, est, t.now, t.now, approval))
            self._audit(t.now, call_id, "reserve", {"project": project, "est": est, "approval": approval})
        return call_id

    # ---- approvals (granted by a named human; the gate only enforces them) -------------------------------------------
    def _check_approval(self, now, approval, project, est):
        a = self.db.execute("SELECT * FROM approvals WHERE approval_id=?", (approval,)).fetchone()
        if a is None:
            raise CostBlocked("unknown approval id")
        if a["revoked_ms"] is not None:
            raise CostBlocked("approval was revoked")
        if a["project"] != project:
            raise CostBlocked("approval belongs to another project")
        if now >= a["expires_ms"]:
            raise CostBlocked("approval has expired (no automatic renewal)")
        n, held = self.db.execute(
            "SELECT COUNT(*), COALESCE(SUM(CASE state WHEN 'COMMITTED' THEN actual_micro ELSE est_micro END),0) "
            "FROM calls WHERE approval_id=? AND state!='RELEASED'", (approval,)).fetchone()
        if n + 1 > a["max_calls"]:
            raise CostBlocked("approval call count used up")
        if held + est > a["max_micro"]:
            raise CostBlocked("approval amount would be exceeded")

    def grant(self, approval_id: str, project: str, max_usd, max_calls: int, expires_ms: int, *, actor: str, evidence: str) -> None:
        """Record an approval a named human gave (evidence = where the user wrote it). It is a fixed budget:
        amount, call count and expiry. It can never be extended in place; grant a new id instead."""
        _ident(approval_id, "approval_id"); _ident(project, "project"); _ident(actor, "actor")
        if not isinstance(evidence, str) or not evidence.strip() or len(evidence) > 200 or not evidence.isprintable():
            raise CostBlocked("evidence is required (printable text, up to 200 characters)")
        amt = to_micro(max_usd, name="approval amount")
        if amt > MONTH_CEILING_MICRO:
            raise CostBlocked("approval amount above the monthly ceiling")
        if type(max_calls) is not int or not 0 < max_calls <= 10_000:
            raise CostBlocked("max_calls must be a positive integer")
        if type(expires_ms) is not int:
            raise CostBlocked("expires_ms must be an integer (epoch milliseconds)")
        with self._tx() as t:
            self._check_clock(t.now)
            if not t.now < expires_ms <= t.now + MAX_APPROVAL_TTL_MS:
                raise CostBlocked("expiry must be in the future and at most 30 days away")
            if self.db.execute("SELECT 1 FROM approvals WHERE approval_id=?", (approval_id,)).fetchone():
                raise CostBlocked("approval id already exists (grant a new one instead of changing it)")
            self.db.execute("INSERT INTO approvals VALUES(?,?,?,?,?,?,?,?,NULL)",
                            (approval_id, project, amt, max_calls, expires_ms, t.now, actor, evidence))
            self._audit(t.now, None, "grant", {"approval": approval_id, "project": project, "max": amt, "calls": max_calls,
                                               "expires": expires_ms, "actor": actor})

    def revoke(self, approval_id: str, *, actor: str, evidence: str) -> None:
        _ident(approval_id, "approval_id"); _ident(actor, "actor")
        if not isinstance(evidence, str) or not evidence.strip() or len(evidence) > 200 or not evidence.isprintable():
            raise CostBlocked("evidence is required (printable text, up to 200 characters)")
        with self._tx() as t:
            n = self.db.execute("UPDATE approvals SET revoked_ms=? WHERE approval_id=? AND revoked_ms IS NULL", (t.now, approval_id)).rowcount
            if n != 1:
                raise CostBlocked("no active approval with this id")
            self._audit(t.now, None, "revoke", {"approval": approval_id, "actor": actor})

    def mark_sent(self, call_id: str) -> None:
        """Durably record that the request is about to leave. Fails if the reservation is no longer RESERVED."""
        _ident(call_id, "call_id")
        with self._tx() as t:
            self._check_clock(t.now)
            n = self.db.execute("UPDATE calls SET sent=1, beat_ms=? WHERE call_id=? AND state='RESERVED'", (t.now, call_id)).rowcount
            if n != 1:
                raise CostBlocked("reservation is not active (expired, released or unknown); do not send")

    def heartbeat(self, call_id: str) -> None:
        _ident(call_id, "call_id")
        with self._tx() as t:
            n = self.db.execute("UPDATE calls SET beat_ms=? WHERE call_id=? AND state='RESERVED'", (t.now, call_id)).rowcount
            if n != 1:
                raise CostBlocked("reservation is not active")

    def commit(self, call_id: str, actual_usd) -> int:
        """Book the real cost and give the unused part of the reservation back. Returns the booked micro-USD.
        A late commit of an orphaned (PENDING) call is accepted: the caller holds the real usage."""
        _ident(call_id, "call_id")
        actual = to_micro(actual_usd, name="actual", allow_zero=True)
        with self._tx() as t:
            self._check_clock(t.now)
            r = self.db.execute("SELECT * FROM calls WHERE call_id=?", (call_id,)).fetchone()
            if r is None:
                raise CostBlocked("unknown call id")
            if r["state"] == COMMITTED:
                if r["actual_micro"] == actual:
                    return actual        # idempotent repeat
                raise CostBlocked("call already committed with a different cost")
            if r["state"] == RELEASED:
                raise CostBlocked("call was released")
            late = r["state"] == PENDING
            overrun = 1 if actual > r["est_micro"] else 0
            self.db.execute("UPDATE calls SET state='COMMITTED', actual_micro=?, overrun=?, closed_ms=?, sent=1 WHERE call_id=?",
                            (actual, overrun, t.now, call_id))
            self._audit(t.now, call_id, "commit", {"actual": actual, "est": r["est_micro"], "overrun": overrun, "late": late})
            return actual

    def hold(self, call_id: str, reason: str = "") -> None:
        """The request was (maybe) sent and the outcome is unknown: keep the whole reservation as PENDING."""
        _ident(call_id, "call_id")
        with self._tx() as t:
            r = self.db.execute("SELECT state FROM calls WHERE call_id=?", (call_id,)).fetchone()
            if r is None:
                raise CostBlocked("unknown call id")
            if r["state"] == RESERVED:
                self.db.execute("UPDATE calls SET state='PENDING', sent=1, reason=? WHERE call_id=?", (str(reason)[:120], call_id))
                self._audit(t.now, call_id, "hold", {"reason": str(reason)[:120]})

    def release_unsent(self, call_id: str) -> None:
        """Give a reservation back. Only for a call that was refused before `mark_sent`."""
        _ident(call_id, "call_id")
        with self._tx() as t:
            n = self.db.execute("UPDATE calls SET state='RELEASED', closed_ms=?, actual_micro=NULL WHERE call_id=? AND state='RESERVED' AND sent=0",
                                (t.now, call_id)).rowcount
            if n != 1:
                raise CostBlocked("only a RESERVED call that was never marked sent can be released")
            self._audit(t.now, call_id, "release", {})

    def reconcile(self, call_id: str, actual_usd, *, actor: str, evidence: str) -> int:
        """A named human settles a PENDING call with the confirmed cost (0 = confirmed not charged)."""
        _ident(call_id, "call_id"); _ident(actor, "actor")
        if not isinstance(evidence, str) or not evidence.strip() or len(evidence) > 200 or not evidence.isprintable():
            raise CostBlocked("evidence is required (printable text, up to 200 characters)")
        actual = to_micro(actual_usd, name="actual", allow_zero=True)
        with self._tx() as t:
            n = self.db.execute("UPDATE calls SET state='COMMITTED', actual_micro=?, closed_ms=?, reason=reason||' | reconciled' "
                                "WHERE call_id=? AND state='PENDING'", (actual, t.now, call_id)).rowcount
            if n != 1:
                raise CostBlocked("no PENDING call with this id")
            self._audit(t.now, call_id, "reconcile", {"actual": actual, "actor": actor, "evidence": evidence})
        return actual

    def set_project_cap(self, project: str, period: str, cap_usd) -> None:
        _ident(project, "project")
        if not isinstance(period, str) or not re.match(r"^\d{4}-(0[1-9]|1[0-2])$", period):
            raise CostBlocked("period must be YYYY-MM")
        cap = to_micro(cap_usd, name="cap", allow_zero=True)
        if cap > MONTH_CEILING_MICRO:
            raise CostBlocked("project cap above the monthly ceiling")
        with self._tx():
            self.db.execute("INSERT INTO project_caps VALUES(?,?,?) ON CONFLICT(project,period) DO UPDATE SET cap_micro=excluded.cap_micro",
                            (project, period, cap))

    def sweep(self) -> int:
        """Turn orphaned reservations into PENDING now (reserve does this too). Returns how many."""
        with self._tx() as t:
            self._check_clock(t.now)
            return self._sweep(t.now)

    # ---- reading -----------------------------------------------------------------------------------------------
    def report(self, period: str | None = None) -> dict:
        """Totals for a month across every project. Read-only. PENDING is its own line, never folded into 'spent'."""
        try:
            now = self._now()
            period = period or period_of(now)
            by_state = {s: {"n": 0, "micro": 0} for s in (RESERVED, COMMITTED, PENDING, RELEASED)}
            projects: dict = {}
            for r in self.db.execute("SELECT project,state,COUNT(*) n, SUM(CASE state WHEN 'COMMITTED' THEN actual_micro WHEN 'RELEASED' THEN 0 ELSE est_micro END) m "
                                     "FROM calls WHERE period=? GROUP BY project,state", (period,)):
                by_state[r["state"]]["n"] += r["n"]; by_state[r["state"]]["micro"] += r["m"] or 0
                p = projects.setdefault(r["project"], {s: 0 for s in by_state})
                p[r["state"]] += r["m"] or 0
            stale = [r["call_id"] for r in self.db.execute("SELECT call_id FROM calls WHERE state='PENDING' AND reserved_ms < ? ORDER BY call_id",
                                                           (now - self.stale_ms,))]
            carry = [r["call_id"] for r in self.db.execute("SELECT call_id FROM calls WHERE state IN ('PENDING','RESERVED') AND period<? ORDER BY call_id", (period,))]
            held = self.db.execute(self._held(), (period,)).fetchone()[0]
            approvals = []
            for a in self.db.execute("SELECT * FROM approvals ORDER BY granted_ms, approval_id").fetchall():
                n, used = self.db.execute(
                    "SELECT COUNT(*), COALESCE(SUM(CASE state WHEN 'COMMITTED' THEN actual_micro ELSE est_micro END),0) "
                    "FROM calls WHERE approval_id=? AND state!='RELEASED'", (a["approval_id"],)).fetchone()
                approvals.append({"id": a["approval_id"], "project": a["project"], "max_micro": a["max_micro"], "used_micro": used,
                                  "max_calls": a["max_calls"], "used_calls": n, "expires_ms": a["expires_ms"],
                                  "state": "revoked" if a["revoked_ms"] is not None else ("expired" if now >= a["expires_ms"] else "active")})
            rejected = self.db.execute("SELECT COUNT(*) FROM calls WHERE period=? AND reason='rejected before processing'", (period,)).fetchone()[0]
            return {"period": period, "approvals": approvals, "released_as_rejected": rejected, "cap_micro": self._cap(), "held_micro": held, "headroom_micro": self._cap() - held,
                    "by_state": by_state, "projects": projects, "stale_pending": stale, "unresolved_from_earlier_months": carry,
                    "overruns": self.db.execute("SELECT COUNT(*) FROM calls WHERE period=? AND overrun=1", (period,)).fetchone()[0],
                    "basis": "ledger; the Console may differ (unexplained gap is tracked separately)"}
        except sqlite3.Error as e:
            raise CostBlocked(f"cost ledger unavailable: {type(e).__name__}") from None


def open_gate(env=None, **kw) -> "Gate":
    """The only way a caller should get a gate: the ledger path comes from HQ_COST_DB. Not set, empty, relative or missing
    means 'not connected' and the caller must not send (fail closed). It never creates a ledger."""
    env = os.environ if env is None else env
    path = env.get("HQ_COST_DB", "")
    if not isinstance(path, str) or not path.strip():
        raise CostBlocked("HQ_COST_DB is not set: the cost gate is not connected")
    if not os.path.isabs(path):
        raise CostBlocked("HQ_COST_DB must be an absolute path")
    return Gate(path, create=False, **kw)


def guarded_call(gate: Gate, *, call_id: str, project: str, model: str, est_usd, send, cost_of, client=None,
                 unbilled=None, approval=None):
    """Run one paid call under the protocol. `send()` is the only thing that touches the network; it is never
    invoked unless the reservation and the durable 'sent' mark both succeeded.
    `cost_of(result)` returns the real dollars from the reply's usage; if it cannot, the call stays PENDING.
    `unbilled(exc)` may say a failure is known to be unbilled (e.g. refused before processing): then and only then the
    reservation is released. Default: no failure is assumed unbilled."""
    if not isinstance(gate, Gate):
        raise CostBlocked("no cost gate connected: a paid call without a gate is refused")
    if client is not None and retries_of(client) != 0:
        raise CostBlocked("client has hidden SDK retries; build it with max_retries=0 and retry through attempt_id()")
    gate.reserve(call_id, project, model, est_usd, approval)
    try:
        gate.mark_sent(call_id)
    except BaseException:
        try:
            gate.release_unsent(call_id)
        except CostBlocked:
            pass    # stays RESERVED, becomes PENDING when its lease runs out: conservative
        raise
    try:
        result = send()
    except BaseException as e:
        if unbilled is not None and unbilled(e):
            _force_release(gate, call_id)
        else:
            gate.hold(call_id, type(e).__name__)
        raise
    try:
        usd = cost_of(result)
        gate.commit(call_id, usd)
    except BaseException as e:
        try:
            gate.hold(call_id, "usage unreadable: " + type(e).__name__)
        except CostBlocked:
            pass
        raise
    return result


def _force_release(gate: Gate, call_id: str):
    """Release a call that was marked sent but is known to have been rejected before processing (opt-in via `unbilled`)."""
    with gate._tx() as t:
        n = gate.db.execute("UPDATE calls SET state='RELEASED', closed_ms=?, reason='rejected before processing' WHERE call_id=? AND state='RESERVED'",
                            (t.now, call_id)).rowcount
        if n:
            gate._audit(t.now, call_id, "release_rejected", {})


def run_with_retries(gate: Gate, *, base_id: str, project: str, model: str, est_usd, send, cost_of, client=None,
                     max_attempts: int = 3, retryable=lambda e: False, unbilled=None, sleep=time.sleep, backoff_s: float = 1.0,
                     approval=None):
    """Bounded retries where every attempt is a separate reservation (nothing hidden in the SDK)."""
    if type(max_attempts) is not int or not 1 <= max_attempts <= MAX_ATTEMPTS:
        raise CostBlocked("max_attempts out of range")
    last = None
    for n in range(1, max_attempts + 1):
        try:
            return guarded_call(gate, call_id=attempt_id(base_id, n), project=project, model=model, est_usd=est_usd,
                                send=send, cost_of=cost_of, client=client, unbilled=unbilled, approval=approval)
        except CostBlocked:
            raise                      # a gate refusal is final for this request
        except BaseException as e:
            last = e
            if n == max_attempts or not retryable(e):
                raise
            sleep(backoff_s * (2 ** (n - 1)))
    raise last  # pragma: no cover


def _main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog="costgate", description="read the cost gate ledger; reconcile PENDING calls (human only)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("report"); r.add_argument("db"); r.add_argument("--period")
    c = sub.add_parser("reconcile"); c.add_argument("db"); c.add_argument("call_id"); c.add_argument("actual_usd", type=float)
    c.add_argument("--actor", required=True); c.add_argument("--evidence", required=True)
    g_ = sub.add_parser("grant"); g_.add_argument("db"); g_.add_argument("approval_id"); g_.add_argument("project")
    g_.add_argument("max_usd", type=float); g_.add_argument("max_calls", type=int); g_.add_argument("expires_ms", type=int)
    g_.add_argument("--actor", required=True); g_.add_argument("--evidence", required=True)
    v = sub.add_parser("revoke"); v.add_argument("db"); v.add_argument("approval_id")
    v.add_argument("--actor", required=True); v.add_argument("--evidence", required=True)
    a = ap.parse_args(argv)
    g = Gate(a.db)
    if a.cmd == "grant":
        g.grant(a.approval_id, a.project, a.max_usd, a.max_calls, a.expires_ms, actor=a.actor, evidence=a.evidence)
        print("granted", a.approval_id)
    elif a.cmd == "revoke":
        g.revoke(a.approval_id, actor=a.actor, evidence=a.evidence)
        print("revoked", a.approval_id)
    elif a.cmd == "report":
        print(json.dumps(g.report(a.period), ensure_ascii=False, sort_keys=True, indent=1))
    else:
        print(g.reconcile(a.call_id, a.actual_usd, actor=a.actor, evidence=a.evidence))


if __name__ == "__main__":
    _main()
