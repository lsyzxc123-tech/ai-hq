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

import contextvars
import copy
import types
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import weakref
from decimal import ROUND_CEILING, Decimal, InvalidOperation

MICRO = 1_000_000
MONTH_CEILING_MICRO = 50 * MICRO     # hard ceiling in code: configuration may lower the cap, never raise it
MAX_CALL_MICRO = 1 * MICRO           # one call above this needs a human decision (cost rule: $1 per run)
SCHEMA_VERSION = 6
LEGACY_SCHEMAS = (2, 3, 4, 5)                   # older ledger layouts migrate() can lift; nothing else is opened
DEFAULT_MAX_INFLIGHT = 1                   # first runs: one paid call at a time (user 12-11); raise only by a recorded decision
MAX_INFLIGHT_CEILING = 8                    # code ceiling; a ledger may store a lower value, a connection may never raise it
MAX_APPROVAL_TTL_MS = 30 * 24 * 3600 * 1000  # an approval can be granted for at most 30 days
DEFAULT_LEASE_MS = 30 * 60 * 1000          # a reservation with no heartbeat for this long is orphaned
DEFAULT_STALE_MS = 7 * 24 * 3600 * 1000    # PENDING this old blocks its project until a human reconciles
CLOCK_TOLERANCE_MS = 5 * 60 * 1000
MAX_ATTEMPTS = 6
BATCH_LEASE_MS = 26 * 3600 * 1000            # a Message Batch may take up to 24 h; its reservation must outlive that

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
        approval_id TEXT, provider_ref TEXT, lease_ms INTEGER)""",
    """CREATE UNIQUE INDEX calls_provider_ref ON calls(provider_ref) WHERE provider_ref IS NOT NULL""",
    """CREATE TABLE items (provider_ref TEXT PRIMARY KEY, call_id TEXT NOT NULL, actual_micro INTEGER NOT NULL CHECK(actual_micro >= 0),
        at INTEGER NOT NULL)""",
    """CREATE INDEX items_call ON items(call_id)""",
    """CREATE TABLE corrections (id INTEGER PRIMARY KEY, call_id TEXT NOT NULL, period TEXT NOT NULL, delta_micro INTEGER NOT NULL CHECK(delta_micro != 0),
        evidence TEXT NOT NULL, actor TEXT NOT NULL, sig TEXT NOT NULL, at INTEGER NOT NULL)""",
    """CREATE TABLE approvals (approval_id TEXT PRIMARY KEY, project TEXT NOT NULL, max_micro INTEGER NOT NULL CHECK(max_micro > 0),
        max_calls INTEGER NOT NULL CHECK(max_calls > 0), expires_ms INTEGER NOT NULL, granted_ms INTEGER NOT NULL,
        actor TEXT NOT NULL, evidence TEXT NOT NULL, revoked_ms INTEGER, sig TEXT NOT NULL)""",
    """CREATE TABLE freezes (project TEXT PRIMARY KEY, since_ms INTEGER NOT NULL, call_id TEXT NOT NULL, reason TEXT NOT NULL)""",
    """CREATE INDEX calls_period ON calls(period, state)""",
    """CREATE TABLE project_caps (project TEXT NOT NULL, seq INTEGER NOT NULL CHECK(seq >= 1), period TEXT NOT NULL,
        cap_micro INTEGER NOT NULL CHECK(cap_micro >= 0), prev TEXT NOT NULL, sig TEXT NOT NULL, PRIMARY KEY(project, seq))""",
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


_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:#@/+=-]{0,159}$")


def _ref(value) -> str:
    """A provider-side reference (message id, batch id, batch result id): the key that makes booking idempotent."""
    if not isinstance(value, str) or not _REF.match(value):
        raise CostBlocked("provider_ref: invalid reference")
    return value


def attempt_id(base: str, n: int) -> str:
    """Call id of the n-th attempt of one logical request: every attempt is its own reservation."""
    _ident(base, "call_id")
    if type(n) is not int or not 1 <= n <= MAX_ATTEMPTS:
        raise CostBlocked("attempt out of range")
    return f"{base}#a{n}"


def approval_message(kind: str, *fields) -> bytes:
    """Canonical bytes a human signs for one money-moving action. Every field is bound, so a signature for one grant
    cannot be replayed as another amount, project, count or expiry."""
    parts = [str(kind)] + [str(f) for f in fields]
    if any("|" in x or "\n" in x for x in parts):
        raise CostBlocked("field contains a forbidden character")
    return ("hq-cost|v1|" + "|".join(parts)).encode("utf-8")


def ed25519_verifier(pub_raw: bytes, pin_fp: str):
    """Verifier for Gate(grant_verifier=...): Ed25519 key from registry/approver.pub, accepted only if its fingerprint equals the
    user's pin (HQ_APPROVER_FP, same rule as dashboard/gates.py). Needs the `cryptography` package; without it nothing verifies."""
    import base64
    import hashlib
    if not isinstance(pub_raw, (bytes, bytearray)) or len(pub_raw) != 32 or hashlib.sha256(pub_raw).hexdigest()[:16] != str(pin_fp).strip():
        raise CostBlocked("approver key is not pinned or differs from the pin")
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    pub = Ed25519PublicKey.from_public_bytes(bytes(pub_raw))

    def verify(message: bytes, signature_b64: str) -> bool:
        try:
            pub.verify(base64.b64decode(signature_b64, validate=True), message)
            return True
        except (InvalidSignature, ValueError, TypeError):
            return False
    return verify


# Price table: micro-USD per million tokens (input, output). Source: first-party list prices cached 2026-11-03 (claude-api
# skill). RE-VERIFY before connecting any path. A model that is not here cannot be reserved (unknown price = refuse).
PRICES_MICRO = {
    "claude-fable-5-2": (8 * MICRO, 40 * MICRO), "claude-fable-5-1": (10 * MICRO, 50 * MICRO), "claude-fable-5": (10 * MICRO, 50 * MICRO),
    "claude-opus-5-5": (4 * MICRO, 20 * MICRO), "claude-opus-5": (5 * MICRO, 25 * MICRO), "claude-opus-4-8": (5 * MICRO, 25 * MICRO),
    "claude-opus-4-7": (5 * MICRO, 25 * MICRO), "claude-opus-4-6": (5 * MICRO, 25 * MICRO),
    "claude-sonnet-5-5": (2 * MICRO, 10 * MICRO), "claude-sonnet-5": (2 * MICRO, 10 * MICRO), "claude-sonnet-4-6": (3 * MICRO, 15 * MICRO),
    "claude-haiku-5-5": (MICRO // 10, MICRO // 2), "claude-haiku-4-5": (1 * MICRO, 5 * MICRO),
}
LONG_PROMPT_TOKENS = 100_000                         # Haiku 5.5 is dearer above this prompt size
HAIKU_55_LONG = (MICRO // 2, 5 * MICRO // 2)
INPUT_WORST_FACTOR = 2                               # covers the dearest cache write (1-hour, 2x input); nothing cheaper is assumed


def worst_case_micro(model: str, input_tokens: int, max_output_tokens: int) -> int:
    """Highest possible cost of one call from its own limits, always at the standard (not batch) price. Unknown model = refuse."""
    if model not in PRICES_MICRO:
        raise CostBlocked("model has no verified price: refusing to reserve")
    for v, n in ((input_tokens, "input_tokens"), (max_output_tokens, "max_output_tokens")):
        if type(v) is not int or v < 0:
            raise CostBlocked(f"{n}: must be a non-negative integer")
    pin, pout = PRICES_MICRO[model]
    if model == "claude-haiku-5-5" and input_tokens > LONG_PROMPT_TOKENS:
        pin, pout = HAIKU_55_LONG
    total = input_tokens * pin * INPUT_WORST_FACTOR + max_output_tokens * pout          # micro-USD * tokens / 1e6
    return max(1, -(-total // MICRO))


def usage_cost_micro(model: str, response) -> int:
    """Cost of one reply computed by the gate from the reply's own `usage` and the verified price table (review C-12): the caller
    supplies no dollar figure. Cache writes are priced at 2x input (the dearest case), cache reads at 0.1x, and anything the
    table cannot price (a server tool, another model, odd numbers) raises, which leaves the call PENDING."""
    if model not in PRICES_MICRO:
        raise CostBlocked("model has no verified price")
    if getattr(response, "model", None) != model:
        raise CostBlocked("reply was served by another model than the one reserved")
    u = getattr(response, "usage", None)
    if u is None:
        raise CostBlocked("reply has no usage")

    def n(name, required=False):
        v = getattr(u, name, None)
        if v is None and not required:
            return 0
        if type(v) is not int or v < 0:
            raise CostBlocked(f"usage.{name} is not a non-negative integer")
        return v
    inp, out, cw, cr = n("input_tokens", True), n("output_tokens", True), n("cache_creation_input_tokens"), n("cache_read_input_tokens")
    st = getattr(u, "server_tool_use", None)
    if st is not None and any(getattr(st, k, 0) for k in ("web_search_requests", "web_fetch_requests")):
        raise CostBlocked("server tool charges are not priced by this gate")
    pin, pout = PRICES_MICRO[model]
    if model == "claude-haiku-5-5" and inp + cw + cr > LONG_PROMPT_TOKENS:
        pin, pout = HAIKU_55_LONG
    total = inp * pin + cw * pin * 2 + (cr * pin + 9) // 10 + out * pout
    return max(1, -(-total // MICRO))


_BLESSED = weakref.WeakSet()
_ACTIVE = contextvars.ContextVar("hq_cost_active", default=None)


# Request fields the gated client lets through. Anything else (extra_body/headers, betas, mcp_servers, container, service_tier,
# a per-request timeout, stream=True on create) can change what is billed or how long the request lives: refused (review C-16).
_ALLOWED_KW = frozenset({"model", "max_tokens", "messages", "system", "tools", "tool_choice", "temperature", "top_p", "top_k",
                         "stop_sequences", "metadata", "thinking", "output_config"})
# output_config passes only as {"effort": <level>}: effort changes how many tokens are spent, never the price per token, and the
# spend stays bounded by max_tokens (thinking counts toward it). Other keys (format adds a schema prompt to the input; task_budget
# is a beta) stay refused. Callers that set effort (2026-12-15 survey): every PTA and venture call.
EFFORT_LEVELS = frozenset({"low", "medium", "high", "xhigh", "max"})
_ALLOWED_BLOCKS = frozenset({"text", "tool_use", "tool_result", "thinking", "redacted_thinking"})
# Upper bound of input tokens from the payload itself (review C-16). The tokenizer is byte-level: a text token covers at least
# one UTF-8 byte, so the JSON bytes of a block (escaping only adds bytes) bound its tokens. Fixed per-request, per-message and
# tool-use overheads are ASSUMPTIONS not yet checked against a real count (O-1 stays open): kept generous on purpose.
PAYLOAD_BASE_TOKENS = 8
PAYLOAD_MSG_TOKENS = 16
PAYLOAD_TOOLS_TOKENS = 1024


def _jbytes(v) -> int:
    return len(json.dumps(v, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"))


def _blocks_ok(content, where):
    if isinstance(content, str):
        return
    if not isinstance(content, list):
        raise CostBlocked(f"{where}: content must be text or a list of blocks")
    for b in content:
        if not isinstance(b, dict) or b.get("type") not in _ALLOWED_BLOCKS:
            raise CostBlocked(f"{where}: only text, tool_use, tool_result and thinking blocks can be priced by the gate")
        if b.get("type") == "tool_result":
            _blocks_ok(b.get("content", ""), where + " tool_result")


def payload_input_bound(kw) -> int:
    """Highest number of input tokens this request can be billed for, from its own payload. Images, documents, files, URLs,
    server tools and unknown fields are refused rather than guessed."""
    extra = set(kw) - _ALLOWED_KW
    if extra:
        raise CostBlocked(f"request field(s) not allowed through the gate: {sorted(extra)}")
    if "output_config" in kw:
        oc = kw["output_config"]
        if not (isinstance(oc, dict) and set(oc) == {"effort"} and isinstance(oc["effort"], str)
                and oc["effort"] in EFFORT_LEVELS):
            raise CostBlocked("output_config may only carry effort (low, medium, high, xhigh or max)")
    msgs = kw.get("messages")
    if not isinstance(msgs, list):
        raise CostBlocked("messages must be a list")
    total = PAYLOAD_BASE_TOKENS
    for i, m in enumerate(msgs):
        if not isinstance(m, dict) or m.get("role") not in ("user", "assistant") or set(m) - {"role", "content"}:
            raise CostBlocked(f"messages[{i}] must be {{role, content}}")
        _blocks_ok(m.get("content", ""), f"messages[{i}]")
        total += PAYLOAD_MSG_TOKENS + _jbytes(m.get("content", ""))
    if "system" in kw:
        _blocks_ok(kw["system"], "system")
        total += PAYLOAD_MSG_TOKENS + _jbytes(kw["system"])
    tools = kw.get("tools")
    if tools is not None:
        if not isinstance(tools, list) or any(not isinstance(t, dict) or t.get("type", "custom") != "custom" for t in tools):
            raise CostBlocked("only custom tools are allowed (server tools bill separately)")
        total += PAYLOAD_TOOLS_TOKENS + _jbytes(tools) + _jbytes(kw.get("tool_choice"))
    return total


_USAGE_FIELDS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")


def _snapshot_reply(r):
    """Frozen copy of what gets booked, taken the moment the SDK hands the reply over (review of C-17): `send` holds the same
    object and could rewrite its usage before it is priced. Anything that cannot be copied leaves the call PENDING."""
    u = getattr(r, "usage", None)
    st = getattr(u, "server_tool_use", None) if u is not None else None
    return types.SimpleNamespace(
        id=copy.deepcopy(getattr(r, "id", None)), model=copy.deepcopy(getattr(r, "model", None)),
        usage=None if u is None else types.SimpleNamespace(
            **{k: copy.deepcopy(getattr(u, k, None)) for k in _USAGE_FIELDS},
            server_tool_use=None if st is None else types.SimpleNamespace(
                **{k: copy.deepcopy(getattr(st, k, 0)) for k in ("web_search_requests", "web_fetch_requests")})))


def _canonical(kw):
    """One serialisation of the request: the bound is computed on it and exactly it is sent (review of C-16: a dict subclass or a
    mutable object could show the check one payload and the SDK another)."""
    try:
        return json.loads(json.dumps(kw, ensure_ascii=False, allow_nan=False))
    except (TypeError, ValueError, RecursionError):
        raise CostBlocked("request is not plain JSON data; the gate cannot price what it cannot serialise") from None


_SDK_OF = weakref.WeakKeyDictionary()


class _GatedMessages:
    def __init__(self, owner):
        self._owner = owner

    def _use(self, kw):
        kw = _canonical(kw)
        ctx = _ACTIVE.get()
        if ctx is None or ctx["client"] is not self._owner:
            raise CostBlocked("no active reservation: a paid request may only be sent from inside guarded_call")
        if kw.get("model") != ctx["model"]:
            raise CostBlocked("request model differs from the reserved model")
        mt = kw.get("max_tokens")
        if type(mt) is not int or not 0 < mt <= ctx["max_output"]:
            raise CostBlocked("request max_tokens is missing or above what was reserved")
        bound = payload_input_bound(kw)
        if ctx.get("input_tokens") is not None and bound > ctx["input_tokens"]:            # C-16
            raise CostBlocked(f"payload may bill up to {bound} input tokens but only {ctx['input_tokens']} were reserved")
        # Review of 5d4744d: a copied context (contextvars.copy_context, asyncio.to_thread) still holds ctx after guarded_call
        # returned, and two threads could both pass a `used` check made before the slow checks above. After the pure checks,
        # the one send is taken atomically under a lock; a closed reservation never sends.
        with ctx["lock"]:
            if ctx["closed"]:
                raise CostBlocked("this reservation is closed: guarded_call already returned")
            if ctx["used"]:
                raise CostBlocked("this reservation already sent its one request")
            ctx["used"] = True
        return ctx, kw

    def create(self, **kw):
        ctx, kw = self._use(kw)
        r = _SDK_OF[self._owner].messages.create(**kw)          # the canonical copy that was checked, nothing else
        ctx["response"] = _snapshot_reply(r)                    # C-17: the SDK's own reply, frozen before send() sees it
        return r

    def stream(self, **kw):
        # C-21..C-23 (GPT 12-11): a stream manager outlives the call. It could be entered twice (two requests on one
        # reservation), entered after guarded_call returned (a request with no reservation), and its final message read twice
        # (the booked copy overwritten). No connected path needs streaming (max_tokens stays under the SDK's non-streaming
        # limit), so it is refused before the SDK is touched; bringing it back needs its own design and review.
        raise CostBlocked("streaming is not supported through the cost gate: use messages.create")


class GatedClient:
    """The only thing that can send a paid request: it refuses outside guarded_call, sends at most one request per
    reservation, only for the reserved model and never with a larger max_tokens than was reserved (review C-11). It exposes
    `messages.create` only (`messages.stream` is refused, C-21..C-23); every other attribute is refused."""

    def __init__(self, sdk):
        _SDK_OF[self] = sdk                     # not an attribute: `client._sdk` would hand the raw SDK to send() (review)
        self.messages = _GatedMessages(self)

    @property
    def max_retries(self):
        return getattr(_SDK_OF[self], "max_retries", None)

    @property
    def timeout(self):
        return getattr(_SDK_OF[self], "timeout", None)

    def __getattr__(self, name):
        raise CostBlocked(f"GatedClient does not expose {name!r}")


def gated_anthropic_client(timeout_s: float = 600.0, **kw):
    """The only client `guarded_call` accepts: built here with max_retries=0 and a hard timeout well inside the lease, so
    the SDK can neither retry unseen nor keep a call alive past its reservation (review C-03, C-07)."""
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) or not 0 < timeout_s <= DEFAULT_LEASE_MS / 2000:
        raise CostBlocked("timeout_s must be positive and at most half the reservation lease")
    for banned in ("max_retries", "timeout"):
        if banned in kw:
            raise CostBlocked(f"{banned} is fixed by the gate")
    import anthropic
    c = GatedClient(anthropic.Anthropic(max_retries=0, timeout=float(timeout_s), **kw))
    _BLESSED.add(c)
    return c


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

    # There is deliberately no constructor switch for this: configuration cannot turn the approval rule off (review C-04).
    # Tests that need an unapproved gate subclass and override it in test code only.
    require_approval = True

    def __init__(self, path, *, create: bool = False, clock=None, cap_micro: int | None = None,
                 max_inflight: int = DEFAULT_MAX_INFLIGHT, lease_ms: int = DEFAULT_LEASE_MS,
                 stale_ms: int = DEFAULT_STALE_MS, busy_ms: int = 5000,
                 grant_verifier=None):
        self.clock = clock or (lambda: time.time_ns() // 1_000_000)
        self.path = str(path)
        self._busy_ms = busy_ms
        if grant_verifier is not None and not callable(grant_verifier):
            raise CostBlocked("grant_verifier must be callable")
        self.grant_verifier = grant_verifier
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
                self.db.execute("INSERT INTO meta VALUES('ledger_id',?)", (os.urandom(12).hex(),))
                for k, v in (("max_inflight", self.max_inflight), ("lease_ms", self.lease_ms), ("stale_ms", self.stale_ms)):
                    self.db.execute("INSERT INTO meta VALUES(?,?)", (k, str(v)))
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
        if self.db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise CostBlocked("cost ledger failed its integrity check")
        ver = self.db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        if ver is None or ver[0] != str(SCHEMA_VERSION):
            raise CostBlocked("cost ledger schema version is not the expected one")
        # Limits live in the ledger: a connection may lower them (more cautious) but never raise them (review B3).
        try:
            stored = {k: int(self.db.execute("SELECT value FROM meta WHERE key=?", (k,)).fetchone()[0])
                      for k in ("max_inflight", "lease_ms", "stale_ms")}
            self.ledger_id = self.db.execute("SELECT value FROM meta WHERE key='ledger_id'").fetchone()[0]
        except (TypeError, ValueError):
            raise CostBlocked("cost ledger has no stored limits") from None
        self.max_inflight = min(stored["max_inflight"], self.max_inflight, MAX_INFLIGHT_CEILING)
        self.lease_ms = min(stored["lease_ms"], self.lease_ms, DEFAULT_LEASE_MS)
        self.stale_ms = min(stored["stale_ms"], self.stale_ms, DEFAULT_STALE_MS)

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
                now = outer._now()
                outer._observe(now)       # V4b-d: the time seen is made durable BEFORE anything can be decided or refused
                try:
                    outer.db.execute("BEGIN IMMEDIATE")
                except sqlite3.Error as e:
                    raise CostBlocked(f"cost ledger unavailable: {type(e).__name__}") from None
                s.now = now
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

    def _signed(self, kind: str, fields: tuple, signature) -> None:
        """A human action that moves money needs a signature by the pinned approver key over exactly these fields (review C-05)."""
        if self.grant_verifier is None:
            raise CostBlocked("no approver verification is configured: this action cannot be accepted")
        if not isinstance(signature, str) or not signature.strip() or len(signature) > 400:
            raise CostBlocked("a signature by the approver key is required")
        try:
            ok = self.grant_verifier(approval_message(kind, self.ledger_id, *fields), signature)
        except Exception:
            ok = False
        if ok is not True:
            raise CostBlocked("signature does not verify against the pinned approver key")

    def _check_clock(self, now):
        floor = int(self.db.execute("SELECT value FROM meta WHERE key='clock_floor'").fetchone()[0])
        if now + CLOCK_TOLERANCE_MS < floor:
            raise CostBlocked("clock moved backwards; the budget month and leases cannot be trusted")
        if now > floor:
            self.db.execute("UPDATE meta SET value=? WHERE key='clock_floor'", (str(now),))

    def _observe(self, now) -> None:
        """Make the observed time durable in its own committed transaction BEFORE the real work starts (V4b-d). A refusal, a kill
        or a failed save afterwards can then never un-observe it. There is no window in which something was decided on a time
        that is not yet stored. Any failure here refuses the call (fail closed); nothing is swallowed. The floor only moves forward."""
        try:
            self.db.execute("BEGIN IMMEDIATE")
        except sqlite3.Error as e:
            raise CostBlocked(f"cost ledger unavailable: {type(e).__name__}") from None
        try:
            row = self.db.execute("SELECT value FROM meta WHERE key='clock_floor'").fetchone()
            floor = int(row[0])
            if now + CLOCK_TOLERANCE_MS < floor:
                raise CostBlocked("clock moved backwards; the budget month and leases cannot be trusted")
            if now > floor:
                self.db.execute("UPDATE meta SET value=? WHERE key='clock_floor'", (str(now),))
            self.db.execute("COMMIT")
        except BaseException as e:
            try:
                self.db.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            if isinstance(e, CostBlocked):
                raise
            if isinstance(e, (sqlite3.Error, TypeError, ValueError)):
                raise CostBlocked(f"the clock floor could not be read or saved ({type(e).__name__}); refusing") from None
            raise

    def _period(self, now) -> str:
        """Budget month for a reservation. Never earlier than the month of the clock floor: a clock stepped back inside the tolerance
        across a month boundary must not hide the newer month's spend (V4)."""
        floor = int(self.db.execute("SELECT value FROM meta WHERE key='clock_floor'").fetchone()[0])
        return max(period_of(now), period_of(floor))

    def _audit(self, now, call_id, op, detail=None):
        self.db.execute("INSERT INTO audit(at,call_id,op,detail) VALUES(?,?,?,?)",
                        (now, call_id, op, json.dumps(detail or {}, sort_keys=True)[:400]))

    def _cap(self) -> int:
        stored = int(self.db.execute("SELECT value FROM meta WHERE key='cap_micro'").fetchone()[0])
        return min(stored, self._cap_cfg, MONTH_CEILING_MICRO)

    def _held_micro(self, period, project=None) -> int:
        """Month total: COMMITTED counts its real cost; RESERVED and PENDING count the whole reservation; RELEASED nothing;
        signed corrections (evidence-based, never edits) are added. `project` limits it to one project."""
        pj, pc = ("", "") if project is None else (" AND project=?", " AND call_id IN (SELECT call_id FROM calls WHERE project=?)")
        a = (period,) if project is None else (period, project)
        base = self.db.execute("SELECT COALESCE(SUM(CASE state WHEN 'COMMITTED' THEN actual_micro WHEN 'RELEASED' THEN 0 ELSE est_micro END),0) "
                               "FROM calls WHERE period=?" + pj, a).fetchone()[0]
        corr = self.db.execute("SELECT COALESCE(SUM(delta_micro),0) FROM corrections WHERE period=?" + pc, a).fetchone()[0]
        return max(0, base + corr)

    def _carry(self, period, project=None) -> int:
        """Unresolved (RESERVED/PENDING) reservations of earlier months still count against this month's cap: the provider may
        bill them now. They stop counting only when a human settles them."""
        pj, a = ("", (period,)) if project is None else (" AND project=?", (period, project))
        return self.db.execute("SELECT COALESCE(SUM(est_micro),0) FROM calls WHERE state IN ('RESERVED','PENDING') AND period<?" + pj, a).fetchone()[0]

    def _sweep(self, now):
        """Orphaned reservations (no heartbeat within the lease) become PENDING. Never RELEASED: money may be spent."""
        rows = self.db.execute("SELECT call_id, sent FROM calls WHERE state='RESERVED' AND beat_ms < ? - COALESCE(lease_ms, ?)",
                               (now, self.lease_ms)).fetchall()
        for r in rows:
            reason = "orphan_sent" if r["sent"] else "orphan_unsent"
            self.db.execute("UPDATE calls SET state='PENDING', reason=?, closed_ms=NULL WHERE call_id=?", (reason, r["call_id"]))
            self._audit(now, r["call_id"], "orphan", {"reason": reason})
        return len(rows)

    # ---- protocol ----------------------------------------------------------------------------------------------
    def _reserve(self, call_id: str, project: str, model: str, est_usd, approval: str | None = None, lease_ms: int | None = None) -> str:
        """Internal: hold `est_usd` for one call. The public entry points compute the estimate themselves (reserve_call,
        reserve_batch): a caller-typed estimate is how a paid call under-reserves (review C-09)."""
        _ident(call_id, "call_id"); _ident(project, "project"); _ident(model, "model")
        est = to_micro(est_usd, name="estimate")
        if approval is not None:
            _ident(approval, "approval")
        if approval is None and self.require_approval:
            raise CostBlocked("no approval id: every paid call needs a granted, unexpired approval (silence is not approval)")
        if est > MAX_CALL_MICRO:
            raise CostBlocked("estimate above the per-call limit; a human decision is needed")
        # Orphans are swept in their OWN committed transaction first: a refusal below (Busy, cap, freeze) rolls this
        # reservation's transaction back, and with it a sweep done inside it. The orphan then stayed RESERVED for ever,
        # never showed as PENDING or stale, and `reconcile` (PENDING only) could not settle it.
        self.sweep()
        with self._tx() as t:
            self._check_clock(t.now)
            self._sweep(t.now)
            if self.db.execute("SELECT 1 FROM calls WHERE call_id=?", (call_id,)).fetchone():
                raise DuplicateCall(f"call id already used: {call_id}")
            period = self._period(t.now)
            stale = self.db.execute(
                "SELECT call_id FROM calls WHERE project=? AND state='PENDING' AND reserved_ms < ? LIMIT 1",
                (project, t.now - self.stale_ms)).fetchone()
            if stale:
                raise CostBlocked(f"project has unreconciled PENDING cost older than the stale limit ({stale[0]})")
            if approval is not None:
                self._check_approval(t.now, approval, project, est)
            fz = self.db.execute("SELECT call_id FROM freezes WHERE project=?", (project,)).fetchone()
            if fz:
                raise CostBlocked(f"project is frozen after a cost overrun ({fz[0]}); a signed acknowledgement is needed")
            # an orphaned call may still be running and billing: it keeps its concurrency slot until a human settles it (C-03).
            # A sent call put on hold (timeout, dropped connection, unreadable reply) may also still be running at the provider:
            # it keeps its slot for one lease after it was sent (the client timeout is at most half a lease) (review C-19).
            inflight = self.db.execute(
                "SELECT COUNT(*) FROM calls WHERE state='RESERVED' OR (state='PENDING' AND (reason LIKE 'orphan%' "
                "OR (sent=1 AND beat_ms >= ? - COALESCE(lease_ms, ?))))", (t.now, self.lease_ms)).fetchone()[0]
            if inflight >= self.max_inflight:
                raise Busy(f"{inflight} paid calls in flight (limit {self.max_inflight})")
            month = self._held_micro(period) + self._carry(period)
            if month + est > self._cap():
                raise CostBlocked("monthly cap would be exceeded")
            # K4/K6: a project with no valid signed cap is DENIED; a cap stays in force across months until a signed row replaces it;
            # reservations still unresolved from earlier months keep counting against the project (GPT 12-11 17:17).
            pcap = self._project_cap(project, period)
            if self._held_micro(period, project) + self._carry(period, project) + est > pcap:
                raise CostBlocked("project cap would be exceeded")
            self.db.execute(
                "INSERT INTO calls(call_id,project,model,period,est_micro,state,reserved_ms,beat_ms,approval_id,lease_ms) VALUES(?,?,?,?,?, 'RESERVED',?,?,?,?)",
                (call_id, project, model, period, est, t.now, t.now, approval, lease_ms))
            self._audit(t.now, call_id, "reserve", {"project": project, "est": est, "approval": approval})
        return call_id

    def reserve_call(self, call_id: str, project: str, model: str, input_tokens: int, max_output_tokens: int,
                     approval: str | None = None) -> str:
        """Reserve from the request's own limits instead of a hand-typed number (review C-06): worst case at the verified price
        table, unknown models refused. This is the path every connected caller should use."""
        est = worst_case_micro(model, input_tokens, max_output_tokens)
        return self._reserve(call_id, project, model, Decimal(est) / Decimal(MICRO), approval)

    # ---- approvals (granted by a named human; the gate only enforces them) -------------------------------------------
    def _verify_approval_row(self, a) -> None:
        """An approval row counts only while its stored signature still verifies for this ledger. A row written straight into the
        database (or edited, or copied from another ledger) fails here, so write access to the file does not mint money (C-14)."""
        self._signed("grant", (a["approval_id"], a["project"], a["max_micro"], a["max_calls"], a["expires_ms"]), a["sig"])

    def _check_approval(self, now, approval, project, est):
        a = self.db.execute("SELECT * FROM approvals WHERE approval_id=?", (approval,)).fetchone()
        if a is None:
            raise CostBlocked("unknown approval id")
        self._verify_approval_row(a)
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

    def grant(self, approval_id: str, project: str, max_usd, max_calls: int, expires_ms: int, *, actor: str, evidence: str,
              signature: str) -> None:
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
            self._signed("grant", (approval_id, project, amt, max_calls, expires_ms), signature)
            if self.db.execute("SELECT 1 FROM approvals WHERE approval_id=?", (approval_id,)).fetchone():
                raise CostBlocked("approval id already exists (grant a new one instead of changing it)")
            self.db.execute("INSERT INTO approvals VALUES(?,?,?,?,?,?,?,?,NULL,?)",
                            (approval_id, project, amt, max_calls, expires_ms, t.now, actor, evidence, signature))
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
            r = self.db.execute("SELECT approval_id, project FROM calls WHERE call_id=? AND state='RESERVED' AND sent=0 AND beat_ms >= ? - COALESCE(lease_ms, ?)",
                (call_id, t.now, self.lease_ms)).fetchone()
            if r is None:
                raise CostBlocked("reservation is not active, expired, or was already marked sent; do not send")     # C-02
            if r["approval_id"] is not None:                                                              # C-01
                a = self.db.execute("SELECT * FROM approvals WHERE approval_id=?", (r["approval_id"],)).fetchone()
                if a is not None:
                    self._verify_approval_row(a)
                if a is None or a["revoked_ms"] is not None or t.now >= a["expires_ms"]:
                    raise CostBlocked("approval was revoked or has expired; do not send")
            # F2: the cap is checked again at send time. A reservation that has not left yet obeys a cap that was lowered (or removed)
            # after it was made; this call's own estimate is already inside `held`. A call that WAS sent keeps being tracked and is
            # never released by this rule (it is not re-checked after this point).
            fz = self.db.execute("SELECT call_id FROM freezes WHERE project=?", (r["project"],)).fetchone()
            if fz:                                                  # F2 (Codex 12-11): a freeze after an overrun also stops what was reserved before it
                raise CostBlocked(f"project is frozen after a cost overrun ({fz[0]}); do not send (release it unsent)")
            period = self._period(t.now)
            pcap = self._project_cap(r["project"], period)
            if self._held_micro(period, r["project"]) + self._carry(period, r["project"]) > pcap:
                raise CostBlocked("project cap was lowered or removed after this reservation; do not send (release it unsent)")
            self.db.execute("UPDATE calls SET sent=1, beat_ms=? WHERE call_id=?", (t.now, call_id))

    def heartbeat(self, call_id: str) -> None:
        _ident(call_id, "call_id")
        with self._tx() as t:
            n = self.db.execute("UPDATE calls SET beat_ms=? WHERE call_id=? AND state='RESERVED'", (t.now, call_id)).rowcount
            if n != 1:
                raise CostBlocked("reservation is not active")

    def commit(self, call_id: str, actual_usd, provider_ref: str | None = None) -> int:
        """Book the real cost and give the unused part of the reservation back. Returns the booked micro-USD.
        Only a RESERVED call can be committed; once PENDING, only a signed `reconcile` settles it."""
        _ident(call_id, "call_id")
        actual = to_micro(actual_usd, name="actual", allow_zero=True)
        ref = _ref(provider_ref) if provider_ref is not None else None
        with self._tx() as t:
            self._check_clock(t.now)
            r = self.db.execute("SELECT * FROM calls WHERE call_id=?", (call_id,)).fetchone()
            if r is None:
                raise CostBlocked("unknown call id")
            if ref is not None:
                other = self.db.execute("SELECT call_id FROM calls WHERE provider_ref=? AND call_id!=?", (ref, call_id)).fetchone()
                if other:
                    raise DuplicateCall(f"this provider response is already booked under {other[0]}")        # idempotence (GPT item 5)
            if r["state"] == COMMITTED:
                if r["actual_micro"] == actual and (ref is None or r["provider_ref"] in (None, ref)):
                    return actual        # idempotent repeat
                raise CostBlocked("call already committed with a different cost")
            if r["state"] == RELEASED:
                raise CostBlocked("call was released")
            if r["state"] == PENDING:
                raise CostBlocked("call is PENDING (unknown outcome); only a signed reconcile can settle it")      # review B1
            late = False
            overrun = 1 if actual > r["est_micro"] else 0
            self.db.execute("UPDATE calls SET state='COMMITTED', actual_micro=?, overrun=?, closed_ms=?, sent=1, provider_ref=COALESCE(?, provider_ref) WHERE call_id=?",
                            (actual, overrun, t.now, ref, call_id))
            if overrun:       # the estimate was wrong: nothing more from this project until a human looks (C-06)
                self.db.execute("INSERT OR IGNORE INTO freezes VALUES(?,?,?,?)", (r["project"], t.now, call_id, "actual above estimate"))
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

    def reconcile(self, call_id: str, actual_usd, *, actor: str, evidence: str, signature: str) -> int:
        """A named human settles a PENDING call with the confirmed cost (0 = confirmed not charged)."""
        _ident(call_id, "call_id"); _ident(actor, "actor")
        if not isinstance(evidence, str) or not evidence.strip() or len(evidence) > 200 or not evidence.isprintable():
            raise CostBlocked("evidence is required (printable text, up to 200 characters)")
        actual = to_micro(actual_usd, name="actual", allow_zero=True)
        with self._tx() as t:
            self._signed("reconcile", (call_id, actual), signature)
            self._sweep(t.now)          # a reservation whose lease ran out is PENDING for the human who settles it (no separate step)
            r = self.db.execute("SELECT project, est_micro FROM calls WHERE call_id=? AND state='PENDING'", (call_id,)).fetchone()
            if r is None:
                raise CostBlocked("no PENDING call with this id")
            over = 1 if actual > r["est_micro"] else 0
            self.db.execute("UPDATE calls SET state='COMMITTED', actual_micro=?, overrun=?, closed_ms=?, reason=reason||' | reconciled' "
                            "WHERE call_id=?", (actual, over, t.now, call_id))
            if over:          # a settled cost above what was reserved is the same signal as an overrun on commit (C-13)
                self.db.execute("INSERT OR IGNORE INTO freezes VALUES(?,?,?,?)", (r["project"], t.now, call_id, "reconciled above estimate"))
            self._audit(t.now, call_id, "reconcile", {"actual": actual, "actor": actor, "evidence": evidence})
        return actual

    def ack_overrun(self, project: str, *, actor: str, evidence: str, signature: str) -> None:
        """A signed human acknowledgement lifts the freeze a cost overrun put on a project."""
        _ident(project, "project"); _ident(actor, "actor")
        if not isinstance(evidence, str) or not evidence.strip() or len(evidence) > 200 or not evidence.isprintable():
            raise CostBlocked("evidence is required (printable text, up to 200 characters)")
        with self._tx() as t:
            fz = self.db.execute("SELECT call_id, since_ms FROM freezes WHERE project=?", (project,)).fetchone()
            if fz is None:
                raise CostBlocked("project is not frozen")
            self._signed("ack_overrun", (project, fz["call_id"], fz["since_ms"]), signature)      # one signature = one freeze (B2)
            self.db.execute("DELETE FROM freezes WHERE project=?", (project,))
            self._audit(t.now, None, "ack_overrun", {"project": project, "actor": actor, "evidence": evidence})

    def seed_opening(self, project: str, period: str, usd, *, actor: str, evidence: str, signature: str) -> int:
        """Book money already spent this month before the gate existed (ledger rows, the unexplained Console residual as its
        own project name) so the $50 cap counts it (review C-08). One row per project and month; never edited."""
        _ident(project, "project"); _ident(actor, "actor")
        if not isinstance(period, str) or not re.match(r"^\d{4}-(0[1-9]|1[0-2])$", period):
            raise CostBlocked("period must be YYYY-MM")
        if not isinstance(evidence, str) or not evidence.strip() or len(evidence) > 200 or not evidence.isprintable():
            raise CostBlocked("evidence is required (printable text, up to 200 characters)")
        amt = to_micro(usd, name="opening amount")
        if amt > MONTH_CEILING_MICRO:
            raise CostBlocked("opening amount above the monthly ceiling")
        cid = f"opening:{period}:{project}"
        _ident(cid, "call_id")
        with self._tx() as t:
            self._check_clock(t.now)
            self._signed("seed_opening", (project, period, amt), signature)
            if self.db.execute("SELECT 1 FROM calls WHERE call_id=?", (cid,)).fetchone():
                raise DuplicateCall(f"opening balance already booked: {cid}")
            self.db.execute("INSERT INTO calls(call_id,project,model,period,est_micro,actual_micro,state,sent,reserved_ms,beat_ms,closed_ms,reason) "
                            "VALUES(?,?,?,?,?,?, 'COMMITTED',1,?,?,?, 'opening balance')",
                            (cid, project, "opening", period, amt, amt, t.now, t.now, t.now))
            self._audit(t.now, cid, "seed_opening", {"amount": amt, "actor": actor, "evidence": evidence})
        return amt

    # ---- batches: one reservation, many provider results, each booked once (idempotent) ------------------------------
    def reserve_batch(self, call_id: str, project: str, model: str, requests, approval: str | None = None) -> str:
        """Reserve a Message Batch: the sum of every request's worst case at the STANDARD price (the batch discount is not
        assumed), with a lease long enough for the batch to finish. `requests` = [(input_tokens, max_output_tokens), ...]."""
        if not isinstance(requests, (list, tuple)) or not 0 < len(requests) <= 100_000:
            raise CostBlocked("requests must be a non-empty list of (input_tokens, max_output_tokens)")
        total = 0
        for item in requests:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                raise CostBlocked("each request must be (input_tokens, max_output_tokens)")
            total += worst_case_micro(model, item[0], item[1])
        return self._reserve(call_id, project, model, Decimal(total) / Decimal(MICRO), approval, lease_ms=BATCH_LEASE_MS)

    def record_items(self, call_id: str, items) -> tuple:
        """Record per-result costs of a sent batch. Idempotent: a provider reference already recorded with the same amount is
        skipped; the same reference with another amount, or under another call, is refused. Safe to repeat after a crash, to run
        from two collectors at once, or after a partial failure. Returns (newly_recorded, total_micro_of_call)."""
        _ident(call_id, "call_id")
        if not isinstance(items, (list, tuple)):
            raise CostBlocked("items must be a list of (provider_ref, usd)")
        clean = []
        for it in items:
            if not isinstance(it, (list, tuple)) or len(it) != 2:
                raise CostBlocked("each item must be (provider_ref, usd)")
            clean.append((_ref(it[0]), to_micro(it[1], name="item cost", allow_zero=True)))
        with self._tx() as t:
            self._check_clock(t.now)
            r = self.db.execute("SELECT state, sent FROM calls WHERE call_id=?", (call_id,)).fetchone()
            if r is None or r["state"] in (RELEASED, COMMITTED) or not r["sent"]:
                raise CostBlocked("items can only be recorded for a sent, unsettled call")
            new = 0
            for ref, amt in clean:
                old = self.db.execute("SELECT call_id, actual_micro FROM items WHERE provider_ref=?", (ref,)).fetchone()
                if old is not None:
                    if old["call_id"] != call_id or old["actual_micro"] != amt:
                        raise CostBlocked(f"provider reference {ref} already recorded differently")
                    continue
                self.db.execute("INSERT INTO items VALUES(?,?,?,?)", (ref, call_id, amt, t.now)); new += 1
            total = self.db.execute("SELECT COALESCE(SUM(actual_micro),0) FROM items WHERE call_id=?", (call_id,)).fetchone()[0]
            if new:
                self._audit(t.now, call_id, "items", {"new": new, "total": total})
            return new, total

    def finalize_items(self, call_id: str, expected: int) -> int:
        """Book the sum of the recorded items once every expected item is in. An unsettled PENDING call is not settled here;
        its total is evidence for a signed `reconcile`."""
        _ident(call_id, "call_id")
        if type(expected) is not int or expected <= 0:
            raise CostBlocked("expected must be a positive integer")
        with self._tx() as t:
            self._check_clock(t.now)
            n, total = self.db.execute("SELECT COUNT(*), COALESCE(SUM(actual_micro),0) FROM items WHERE call_id=?", (call_id,)).fetchone()
            r = self.db.execute("SELECT state, est_micro, project, sent FROM calls WHERE call_id=?", (call_id,)).fetchone()
            if r is None or not r["sent"]:
                raise CostBlocked("unknown or unsent call")
            if r["state"] == COMMITTED:
                return self.db.execute("SELECT actual_micro FROM calls WHERE call_id=?", (call_id,)).fetchone()[0]
            if r["state"] != RESERVED:
                raise CostBlocked(f"call is {r['state']}; only a RESERVED call can be finalized (PENDING needs a signed reconcile with total {total})")
            if n != expected:
                raise CostBlocked(f"{n} of {expected} items recorded: not finished")
            over = 1 if total > r["est_micro"] else 0
            self.db.execute("UPDATE calls SET state='COMMITTED', actual_micro=?, overrun=?, closed_ms=? WHERE call_id=?", (total, over, t.now, call_id))
            if over:
                self.db.execute("INSERT OR IGNORE INTO freezes VALUES(?,?,?,?)", (r["project"], t.now, call_id, "actual above estimate"))
            self._audit(t.now, call_id, "finalize", {"actual": total, "items": n})
            return total

    def items_total(self, call_id: str) -> tuple:
        _ident(call_id, "call_id")
        n, total = self.db.execute("SELECT COUNT(*), COALESCE(SUM(actual_micro),0) FROM items WHERE call_id=?", (call_id,)).fetchone()
        return n, total

    # ---- corrections: the original rows are never edited -------------------------------------------------------------
    def correct(self, call_id: str, delta_usd, *, actor: str, evidence: str, signature: str) -> int:
        """Add a signed, evidence-based correction (+ or -) to a booked call, e.g. after comparing with the provider's bill.
        The original call row stays as it was; the month total adds the correction. A correction can never push a call below 0."""
        _ident(call_id, "call_id"); _ident(actor, "actor")
        if not isinstance(evidence, str) or not 8 <= len(evidence.strip()) <= 200 or not evidence.isprintable():
            raise CostBlocked("evidence is required: the provider bill line or Console row (8-200 printable characters)")
        if isinstance(delta_usd, bool) or not isinstance(delta_usd, (int, float, Decimal)):
            raise CostBlocked("delta: not a number")
        sign = -1 if delta_usd < 0 else 1
        delta = sign * to_micro(abs(delta_usd), name="delta")
        with self._tx() as t:
            self._check_clock(t.now)
            # F1 (Codex 12-11): a signed correction is a one-shot. The signature covers the NEXT correction number of this call, so a
            # replay after it applied no longer verifies; a retry of the exact same request (lost response) is answered with what
            # was already applied and changes nothing.
            if isinstance(signature, str):
                seen = self.db.execute("SELECT id, call_id, delta_micro FROM corrections WHERE sig=?", (signature,)).fetchone()
                if seen is not None:
                    if seen["call_id"] != call_id or seen["delta_micro"] != delta:
                        raise CostBlocked("this signature was already used for a different correction")
                    # a retry is answered only after the signature verifies again for THIS ledger, THIS call, delta and number:
                    # another ledger, a restored ledger (new id), another approver key or no verifier all fail here
                    mine = self.db.execute("SELECT COUNT(*) FROM corrections WHERE call_id=? AND id<=?", (call_id, seen["id"])).fetchone()[0]
                    self._signed("correct", (call_id, delta, mine), signature)
                    return delta
            nth = self.db.execute("SELECT COUNT(*) FROM corrections WHERE call_id=?", (call_id,)).fetchone()[0] + 1
            self._signed("correct", (call_id, delta, nth), signature)
            r = self.db.execute("SELECT state, actual_micro, period FROM calls WHERE call_id=?", (call_id,)).fetchone()
            if r is None or r["state"] != COMMITTED:
                raise CostBlocked("only a COMMITTED call can be corrected")
            cur = self.db.execute("SELECT COALESCE(SUM(delta_micro),0) FROM corrections WHERE call_id=?", (call_id,)).fetchone()[0]
            if r["actual_micro"] + cur + delta < 0:
                raise CostBlocked("a correction cannot take a call below zero")
            self.db.execute("INSERT INTO corrections(call_id,period,delta_micro,evidence,actor,sig,at) VALUES(?,?,?,?,?,?,?)",
                            (call_id, r["period"], delta, evidence, actor, signature, t.now))
            self._audit(t.now, call_id, "correct", {"delta": delta, "actor": actor, "evidence": evidence[:120]})
        return delta

    # ---- project caps: a signed, append-only chain per project (K4/K6) -----------------------------------------------
    @staticmethod
    def _cap_row_hash(project, r) -> str:
        return hashlib.sha256(f"{project}|{r['seq']}|{r['period']}|{r['cap_micro']}|{r['prev']}|{r['sig']}".encode()).hexdigest()

    def _cap_chain(self, project) -> list:
        """Every row of the project's cap chain, verified: contiguous seq, prev links, a signature by the approver key over each row
        (bound to this ledger), and the stored head. Nothing is cached, so a deleted, edited or rolled-back row is seen on the next
        call. Cost is one verification per row of THIS project only. Any failure raises: no cap = no spending (default DENY)."""
        rows = self.db.execute("SELECT project, seq, period, cap_micro, prev, sig FROM project_caps WHERE project=? ORDER BY seq", (project,)).fetchall()
        head = self.db.execute("SELECT value FROM meta WHERE key=?", ("cap_head:" + project,)).fetchone()
        if not rows:
            if head is not None:
                raise CostBlocked("project cap rows are missing (deleted); the project is denied until a human signs a cap again")
            return []
        prev = ""
        for i, r in enumerate(rows, 1):
            if r["seq"] != i or r["prev"] != prev:
                raise CostBlocked("project cap chain is broken; the project is denied")
            self._signed("project_cap", (project, r["period"], r["cap_micro"], r["seq"], r["prev"]), r["sig"])
            prev = self._cap_row_hash(project, r)
        if head is None or head[0] != f"{len(rows)}:{prev}":
            raise CostBlocked("project cap head does not match (a row was removed or the ledger was rolled back); the project is denied")
        return rows

    def _project_cap(self, project, period) -> int:
        rows = [r for r in self._cap_chain(project) if r["period"] <= period]
        if not rows:
            raise CostBlocked("project has no signed cap in force (unregistered projects are denied)")
        return rows[-1]["cap_micro"]            # the latest signed row that has started; it carries over to later months

    def cap_fields(self, project: str, period: str, cap_usd) -> tuple:
        """The exact fields the approver signs (kind 'project_cap') for the NEXT row of this project's chain. Read-only."""
        _ident(project, "project")
        if not isinstance(period, str) or not re.match(r"^\d{4}-(0[1-9]|1[0-2])$", period):
            raise CostBlocked("period must be YYYY-MM")
        cap = to_micro(cap_usd, name="cap", allow_zero=True)
        rows = self._cap_chain(project)
        prev = self._cap_row_hash(project, rows[-1]) if rows else ""
        return (project, period, cap, len(rows) + 1, prev)

    def set_project_cap(self, project: str, period: str, cap_usd, signature: str | None = None) -> None:
        """Append one signed row: this cap holds from `period` on, until a later signed row. Every row, lower or higher, is signed:
        a cap cannot appear, grow or be inherited without the approver key (no unsigned increase)."""
        fields = self.cap_fields(project, period, cap_usd)
        if fields[2] > MONTH_CEILING_MICRO:
            raise CostBlocked("project cap above the monthly ceiling")
        with self._tx() as t:
            fields = self.cap_fields(project, period, cap_usd)            # re-read inside the write lock: no two writers share a seq
            self._signed("project_cap", fields, signature)
            self._check_clock(t.now)
            self.db.execute("INSERT INTO project_caps(project,seq,period,cap_micro,prev,sig) VALUES(?,?,?,?,?,?)",
                            (fields[0], fields[3], fields[1], fields[2], fields[4], signature))
            row = {"seq": fields[3], "period": fields[1], "cap_micro": fields[2], "prev": fields[4], "sig": signature}
            self.db.execute("INSERT INTO meta VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                            ("cap_head:" + project, f"{fields[3]}:{self._cap_row_hash(project, row)}"))
            self._audit(t.now, None, "project_cap", {"project": project, "period": period, "cap": fields[2], "seq": fields[3]})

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
            period = period or self._period(now)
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
            held = self._held_micro(period)
            approvals = []
            for a in self.db.execute("SELECT * FROM approvals ORDER BY granted_ms, approval_id").fetchall():
                n, used = self.db.execute(
                    "SELECT COUNT(*), COALESCE(SUM(CASE state WHEN 'COMMITTED' THEN actual_micro ELSE est_micro END),0) "
                    "FROM calls WHERE approval_id=? AND state!='RELEASED'", (a["approval_id"],)).fetchone()
                approvals.append({"id": a["approval_id"], "project": a["project"], "max_micro": a["max_micro"], "used_micro": used,
                                  "max_calls": a["max_calls"], "used_calls": n, "expires_ms": a["expires_ms"],
                                  "state": "revoked" if a["revoked_ms"] is not None else ("expired" if now >= a["expires_ms"] else "active")})
            freezes = [dict(r) for r in self.db.execute("SELECT project, call_id, since_ms FROM freezes ORDER BY project")]
            return {"period": period, "approvals": approvals, "freezes": freezes, "cap_micro": self._cap(), "held_micro": held, "carry_pending_micro": self._carry(period), "headroom_micro": self._cap() - held - self._carry(period),
                    "by_state": by_state, "projects": projects, "stale_pending": stale, "unresolved_from_earlier_months": carry,
                    "overruns": self.db.execute("SELECT COUNT(*) FROM calls WHERE period=? AND overrun=1", (period,)).fetchone()[0],
                    "basis": "ledger; the Console may differ (unexplained gap is tracked separately)"}
        except sqlite3.Error as e:
            raise CostBlocked(f"cost ledger unavailable: {type(e).__name__}") from None


_SECRETISH = re.compile(r"(APPROVER|HQ_COST).*(KEY|SECRET|PRIV|SEED|TOKEN)|(KEY|SECRET|PRIV).*APPROVER", re.I)


def _check_boundary(env, path, pub) -> None:
    """Permission boundary the module CAN check (review C-20). It refuses: approver signing material reachable from the
    process that spends (env names other than the public key and its pin), a ledger file or folder other accounts can write,
    and a public key file others can replace. It cannot stop the account that owns the ledger from rewriting it, nor a holder
    of the provider key from calling the SDK directly: those are placement limits (O-5) and stay connection blockers."""
    for k in env:
        if k not in ("HQ_APPROVER_PUB", "HQ_APPROVER_FP") and _SECRETISH.search(str(k)):
            raise CostBlocked(f"approver/ledger secret material visible to the spending process ({k}): sign elsewhere")
    if os.name != "posix":
        raise CostBlocked("ledger permission boundary can only be checked on POSIX hosts")
    import stat as _stat
    me = os.geteuid()
    for p, what in ((path, "ledger file"), (pub, "approver key file")):       # no symbolic link in ANY component of either path
        if os.path.realpath(p) != os.path.normpath(p):
            raise CostBlocked(f"{what} path goes through a symbolic link or is not normalised")
    # (path, label, required, kind, accepted owners). The ledger is written by the spending process itself, so it must be that
    # account's own; the approver key file may also be root's. Nothing here grants a write permission to anyone.
    checks = [(path, "ledger file", True, "file", (me,)), (os.path.dirname(path), "ledger folder", True, "dir", (me,)),
              (pub, "approver key file", True, "file", (0, me)), (os.path.dirname(pub), "approver key folder", True, "dir", (0, me)),
              (path + "-wal", "ledger WAL file", False, "file", (me,)), (path + "-shm", "ledger shared-memory file", False, "file", (me,))]
    ident = {}
    for p, what, required, kind, owners in checks:
        try:
            st = os.lstat(p)
        except FileNotFoundError:
            if required:
                raise CostBlocked(f"{what} unreadable") from None
            continue
        except OSError:
            raise CostBlocked(f"{what} unreadable") from None
        if _stat.S_ISLNK(st.st_mode):
            raise CostBlocked(f"{what} is a symbolic link")
        if not (_stat.S_ISREG(st.st_mode) if kind == "file" else _stat.S_ISDIR(st.st_mode)):
            raise CostBlocked(f"{what} is not a regular {'file' if kind == 'file' else 'folder'}")
        if kind == "file" and st.st_nlink != 1:
            raise CostBlocked(f"{what} has extra hard links")
        if st.st_mode & 0o022:
            raise CostBlocked(f"{what} is writable by other accounts")
        if st.st_uid not in owners:          # boundary test C3: a file another account owns can be rewritten by that account
            raise CostBlocked(f"{what} is owned by another account")
        if required:        # WAL/shm files are created and removed by SQLite itself, so only the stable files are pinned
            ident[p] = (st.st_dev, st.st_ino)
    # boundary test C4/B3: whoever may rename ANY ancestor folder of the ledger or the approver key can swap the whole folder.
    seen = set()
    for start in (os.path.dirname(os.path.dirname(path)), os.path.dirname(os.path.dirname(pub))):
        anc = start
        while anc and anc not in seen:
            seen.add(anc)
            try:
                st = os.lstat(anc)
            except OSError:
                raise CostBlocked(f"a parent folder is unreadable ({anc})") from None
            if _stat.S_ISLNK(st.st_mode) or not _stat.S_ISDIR(st.st_mode):
                raise CostBlocked(f"a parent folder is a link or not a folder ({anc})")
            if st.st_mode & 0o022 and not st.st_mode & 0o1000:
                raise CostBlocked(f"a parent folder is writable by other accounts ({anc})")
            if st.st_uid not in (0, me):
                raise CostBlocked(f"a parent folder is owned by another account ({anc})")
            up = os.path.dirname(anc)
            if up == anc:
                break
            anc = up
    return ident


def _same_files(ident) -> None:
    """The files the boundary check looked at must still be the same files (path swapped between check and open = refuse)."""
    for p, key in ident.items():
        try:
            st = os.lstat(p)
        except OSError:
            raise CostBlocked("a checked file disappeared while opening the gate") from None
        if (st.st_dev, st.st_ino) != key:
            raise CostBlocked("a checked file was replaced while opening the gate")


def open_gate(env=None, **kw) -> "Gate":
    """The only way a caller should get a gate. The ledger path comes from HQ_COST_DB and the approver key from HQ_APPROVER_PUB
    (file) pinned by HQ_APPROVER_FP. Anything missing, relative or unpinned means 'not connected': the caller must not send.
    It never creates a ledger, and it never accepts a caller-made verifier (C-14)."""
    if "require_approval" in kw:
        raise TypeError("open_gate takes no approval switch")
    env = os.environ if env is None else env
    path = env.get("HQ_COST_DB", "")
    if not isinstance(path, str) or not path.strip():
        raise CostBlocked("HQ_COST_DB is not set: the cost gate is not connected")
    if not os.path.isabs(path):
        raise CostBlocked("HQ_COST_DB must be an absolute path")
    pub = env.get("HQ_APPROVER_PUB", "")
    if not isinstance(pub, str) or not pub.strip() or not os.path.isabs(pub):
        raise CostBlocked("HQ_APPROVER_PUB (absolute path) is not set: approvals cannot be verified")
    if "grant_verifier" in kw:
        raise CostBlocked("open_gate builds its own verifier")
    ident = _check_boundary(env, path, pub)
    try:
        verifier = _verifier_from_files(pub, env.get("HQ_APPROVER_FP", ""))
    except (OSError, ValueError, ImportError) as e:
        raise CostBlocked(f"approver key unusable: {type(e).__name__}") from None
    _same_files(ident)
    gate = Gate(path, create=False, grant_verifier=verifier, **kw)
    try:
        _same_files(ident)
    except CostBlocked:
        gate.close()
        raise
    return gate


def _require_gated_client(client) -> None:
    """A call may only go through a client the gate built (no hidden retries, bounded timeout). `None` is not 'no client' (B4)."""
    try:
        blessed = client is not None and client in _BLESSED
    except TypeError:
        blessed = False
    if not blessed or retries_of(client) != 0:
        raise CostBlocked("client was not built by gated_anthropic_client(): hidden retries and timeouts cannot be ruled out")


def _guarded(gate, *, reserve, call_id, model, max_output, send, cost_of, client, provider_ref_of=None, input_tokens=None):
    """The protocol, with the reservation step injected. Public entry points compute the reservation from the request's own limits."""
    if not isinstance(gate, Gate):
        raise CostBlocked("no cost gate connected: a paid call without a gate is refused")
    _require_gated_client(client)
    reserve()
    try:
        gate.mark_sent(call_id)
    except BaseException:
        try:
            gate.release_unsent(call_id)
        except CostBlocked:
            pass    # stays RESERVED, becomes PENDING when its lease runs out: conservative
        raise
    ctx = {"client": client, "model": model, "max_output": max_output, "input_tokens": input_tokens, "used": False,
           "response": None, "closed": False, "lock": threading.Lock()}
    token = _ACTIVE.set(ctx)
    try:
        result = send()
    except BaseException as e:
        gate.hold(call_id, type(e).__name__)
        raise
    finally:
        with ctx["lock"]:
            ctx["closed"] = True
        _ACTIVE.reset(token)
    try:
        if isinstance(client, GatedClient):
            # C-17: book the reply the SDK actually returned, never what `send` chose to hand back
            if not ctx["used"]:
                raise CostBlocked("send returned without sending through the gate's client")
            if ctx["response"] is None:
                raise CostBlocked("the SDK reply was not seen")
            booked = ctx["response"]
        else:
            booked = result                     # test doubles only: gated_anthropic_client() always builds a GatedClient
        usd = cost_of(booked)
        ref = provider_ref_of(booked) if provider_ref_of else None
        gate.commit(call_id, usd, ref)
    except BaseException as e:
        try:
            gate.hold(call_id, "usage unreadable: " + type(e).__name__)
        except CostBlocked:
            pass
        raise
    return result


def _ref_of(result):
    v = getattr(result, "id", None)
    return v if isinstance(v, str) and _REF.match(v) else None


def guarded_call(gate: Gate, *, call_id: str, project: str, model: str, input_tokens: int, max_output_tokens: int, send, client,
                 approval=None):
    """Run one paid call under the protocol. The reservation is computed here from the request's own limits (no caller-typed
    estimate, C-09), `send(client)` must use the gate's client (C-11), and the booked cost is computed from the reply's own
    usage (no caller-supplied dollars, C-12). A sent call that returns no readable usage stays PENDING until a signed human
    reconcile with Console evidence; no failure is ever assumed unbilled (C-07)."""
    if not callable(send):
        raise CostBlocked("send must be callable")
    return _guarded(gate, reserve=lambda: gate.reserve_call(call_id, project, model, input_tokens, max_output_tokens, approval),
                    call_id=call_id, model=model, max_output=max_output_tokens, send=lambda: send(client),
                    cost_of=lambda r: Decimal(usage_cost_micro(model, r)) / Decimal(MICRO), client=client, provider_ref_of=_ref_of,
                    input_tokens=input_tokens)


def run_with_retries(gate: Gate, *, base_id: str, project: str, model: str, input_tokens: int, max_output_tokens: int, send, client,
                     max_attempts: int = 3, retryable=lambda e: False, sleep=time.sleep, backoff_s: float = 1.0,
                     approval=None):
    """Bounded retries where every attempt is a separate reservation (nothing hidden in the SDK)."""
    return _retrying(lambda call_id: guarded_call(gate, call_id=call_id, project=project, model=model, input_tokens=input_tokens,
                                                  max_output_tokens=max_output_tokens, send=send, client=client, approval=approval),
                     base_id, max_attempts, retryable, sleep, backoff_s)


def _retrying(one, base_id, max_attempts, retryable, sleep, backoff_s):
    if type(max_attempts) is not int or not 1 <= max_attempts <= MAX_ATTEMPTS:
        raise CostBlocked("max_attempts out of range")
    last = None
    for n in range(1, max_attempts + 1):
        try:
            return one(attempt_id(base_id, n))
        except CostBlocked:
            raise                      # a gate refusal is final for this request
        except BaseException as e:
            last = e
            if n == max_attempts or not retryable(e):
                raise
            sleep(backoff_s * (2 ** (n - 1)))
    raise last  # pragma: no cover


# ---- migration, backup, restore (review C-15) ------------------------------------------------------------------------
def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _snapshot(src: str, dst: str) -> None:
    """Consistent copy through SQLite's own backup (safe with WAL). Never overwrites."""
    if os.path.exists(dst):
        raise CostBlocked("destination already exists: refusing to overwrite")
    a = sqlite3.connect(src)
    try:
        b = sqlite3.connect(dst)
        try:
            a.backup(b)
        finally:
            b.close()
    finally:
        a.close()
    try:
        os.chmod(dst, 0o600)
    except OSError:
        pass


def _counts(db) -> dict:
    out = {"calls": db.execute("SELECT COUNT(*) FROM calls").fetchone()[0]}
    for st in (RESERVED, COMMITTED, PENDING, RELEASED):
        out[st] = db.execute("SELECT COUNT(*), COALESCE(SUM(est_micro),0), COALESCE(SUM(actual_micro),0) FROM calls WHERE state=?", (st,)).fetchone()
    return out


def migrate(path: str, backup_path: str, *, clock=None) -> dict:
    """Lift an older ledger (schema 2-4) to the current layout in place, after a verified backup copy.
    Rules: no call row changes state or amount; every PENDING/RESERVED row survives; old approvals carry no signature that verifies
    in this layout, so they are marked revoked (a human re-grants with a signature); a ledger id and stored limits are added.
    The result is checked against the backup (row counts, states, sums) and the migrated file must pass quick_check."""
    clock = clock or (lambda: int(time.time() * 1000))
    if not os.path.isabs(path) or not os.path.isabs(backup_path):
        raise CostBlocked("migrate: absolute paths only")
    if not os.path.exists(path):
        raise CostBlocked("migrate: no such ledger")
    _snapshot(path, backup_path)
    digest = _sha256_file(backup_path)
    db = sqlite3.connect(path, isolation_level=None)
    try:
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise CostBlocked("migrate: ledger failed its integrity check; nothing changed")
        row = db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        ver = int(row[0]) if row and row[0].isdigit() else None
        if ver == SCHEMA_VERSION:
            return {"migrated": False, "reason": "already current", "backup": backup_path, "backup_sha256": digest}
        if ver not in LEGACY_SCHEMAS:
            raise CostBlocked("migrate: unknown schema version; nothing changed")
        before = _counts(db)
        db.execute("BEGIN IMMEDIATE")
        try:
            def cols(t):
                return {r[1] for r in db.execute(f"PRAGMA table_info({t})")}
            for col, ddl in (("provider_ref", "TEXT"), ("lease_ms", "INTEGER"), ("approval_id", "TEXT")):
                if col not in cols("calls"):
                    db.execute(f"ALTER TABLE calls ADD COLUMN {col} {ddl}")
            have = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            by_name = {}
            for stmt in _SCHEMA:
                m = re.match(r"CREATE TABLE (\w+)", stmt)
                if m:
                    by_name[m.group(1)] = stmt
            if "project_caps" in have and "sig" not in cols("project_caps"):
                old_caps = [list(r) for r in db.execute("SELECT project, period, cap_micro FROM project_caps ORDER BY project, period")]
                db.execute("INSERT INTO audit(at, call_id, op, detail) VALUES(?,?,?,?)",   # the old, unsigned caps stay readable in the audit log
                           (clock(), None, "migrate_caps_dropped", json.dumps(old_caps)))
                db.execute("DROP TABLE project_caps")          # unsigned caps do not count any more: projects are denied until a signed cap
                have.discard("project_caps")
            for t in ("items", "corrections", "freezes", "project_caps", "audit"):
                if t not in have:
                    db.execute(by_name[t])
            if "approvals" not in have:
                db.execute(by_name["approvals"])
            elif "sig" not in cols("approvals"):
                db.execute("ALTER TABLE approvals ADD COLUMN sig TEXT NOT NULL DEFAULT 'legacy-unsigned'")
            db.execute("UPDATE approvals SET revoked_ms=COALESCE(revoked_ms,?) WHERE 1=1", (clock(),))   # every old approval: re-grant, signed
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS calls_provider_ref ON calls(provider_ref) WHERE provider_ref IS NOT NULL")
            db.execute("CREATE INDEX IF NOT EXISTS items_call ON items(call_id)")
            db.execute("INSERT OR IGNORE INTO meta VALUES('ledger_id',?)", (os.urandom(12).hex(),))
            for k, v in (("max_inflight", DEFAULT_MAX_INFLIGHT), ("lease_ms", DEFAULT_LEASE_MS), ("stale_ms", DEFAULT_STALE_MS)):
                db.execute("INSERT OR IGNORE INTO meta VALUES(?,?)", (k, str(v)))
            db.execute("INSERT OR IGNORE INTO meta VALUES('clock_floor',?)", (str(clock()),))
            db.execute("INSERT INTO audit(at, call_id, op, detail) VALUES(?,?,?,?)",
                       (clock(), None, "migrate", f"from v{ver} to v{SCHEMA_VERSION}; backup sha256 {digest}"))
            after = _counts(db)
            if after != before:
                raise CostBlocked("migrate: row counts, states or sums changed; rolled back")
            db.execute("UPDATE meta SET value=? WHERE key='schema_version'", (str(SCHEMA_VERSION),))
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise CostBlocked("migrate: result failed its integrity check; restore from the backup")
    finally:
        db.close()
    return {"migrated": True, "from": ver, "to": SCHEMA_VERSION, "backup": backup_path, "backup_sha256": digest,
            "calls": before["calls"], "pending": before[PENDING][0], "reserved": before[RESERVED][0]}


def backup_ledger(path: str, dest: str) -> dict:
    """Consistent copy of a live ledger plus its sha256 (store the digest apart from the copy)."""
    if not os.path.isabs(path) or not os.path.isabs(dest):
        raise CostBlocked("backup: absolute paths only")
    _snapshot(path, dest)
    return {"backup": dest, "sha256": _sha256_file(dest)}


def restore_ledger(src: str, dest: str, *, expect_sha256: str, clock=None) -> dict:
    """Restore a backup as a NEW ledger. The copy must match its recorded digest and pass quick_check. It gets a new ledger id, so
    no approval or signature of the old ledger verifies in it (humans re-grant), every approval is revoked, PENDING and RESERVED
    rows are kept as they were (unknown cost is never forgotten by a restore), and the clock floor is kept, never lowered."""
    clock = clock or (lambda: int(time.time() * 1000))
    if not os.path.isabs(src) or not os.path.isabs(dest):
        raise CostBlocked("restore: absolute paths only")
    if _sha256_file(src) != expect_sha256:
        raise CostBlocked("restore: backup does not match its recorded digest")
    _snapshot(src, dest)
    db = sqlite3.connect(dest, isolation_level=None)
    try:
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise CostBlocked("restore: backup failed its integrity check")
        row = db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        if not row or row[0] != str(SCHEMA_VERSION):
            raise CostBlocked("restore: backup is not the current layout (migrate it first)")
        before = _counts(db)
        db.execute("BEGIN IMMEDIATE")
        try:
            db.execute("UPDATE meta SET value=? WHERE key='ledger_id'", (os.urandom(12).hex(),))
            db.execute("UPDATE approvals SET revoked_ms=COALESCE(revoked_ms,?)", (clock(),))
            db.execute("DELETE FROM project_caps")             # their signatures were bound to the old ledger id: re-sign (projects are denied meanwhile)
            db.execute("DELETE FROM meta WHERE key LIKE 'cap_head:%'")
            floor = int(db.execute("SELECT value FROM meta WHERE key='clock_floor'").fetchone()[0])
            db.execute("UPDATE meta SET value=? WHERE key='clock_floor'", (str(max(floor, clock())),))
            db.execute("INSERT INTO audit(at, call_id, op, detail) VALUES(?,?,?,?)", (clock(), None, "restore", f"from backup sha256 {expect_sha256}"))
            if _counts(db) != before:
                raise CostBlocked("restore: rows changed; rolled back")
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
    finally:
        db.close()
    return {"restored": dest, "calls": before["calls"], "pending": before[PENDING][0], "reserved": before[RESERVED][0]}



def _verifier_from_files(pub_path: str, pin: str | None = None):
    """Pinned-key verifier from registry/approver.pub (same file format as dashboard/gates.py) and HQ_APPROVER_FP."""
    import base64
    with open(pub_path, encoding="ascii") as fh:
        lines = fh.read().split()
    if len(lines) != 3 or lines[1] != "ref":
        raise CostBlocked("approver.pub: <base64 key> ref <cmsg_...>")
    return ed25519_verifier(base64.b64decode(lines[0], validate=True), os.environ.get("HQ_APPROVER_FP", "") if pin is None else pin)


def _main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog="costgate", description="read the cost gate ledger; signed human actions need the approver signature")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("report"); r.add_argument("db"); r.add_argument("--period")

    def human(name, *pos):
        x = sub.add_parser(name); x.add_argument("db")
        for a_ in pos:
            x.add_argument(a_)
        x.add_argument("--actor", required=True); x.add_argument("--evidence", required=True)
        x.add_argument("--sig", required=True); x.add_argument("--pub", required=True)
        return x
    human("reconcile", "call_id", "actual_usd")
    human("grant", "approval_id", "project", "max_usd", "max_calls", "expires_ms")
    human("ack-overrun", "project")
    human("seed", "project", "period", "usd")
    human("correct", "call_id", "usd")
    human("cap", "project", "period", "usd")
    v = sub.add_parser("revoke"); v.add_argument("db"); v.add_argument("approval_id")
    v.add_argument("--actor", required=True); v.add_argument("--evidence", required=True)
    m = sub.add_parser("message", help="print the exact text the approver signs for one action")
    m.add_argument("--db", required=True)      # the message is bound to this ledger's id (no replay on another ledger)
    m.add_argument("--pub", help="approver.pub; REQUIRED for project_cap (the existing chain is verified before the next row is offered)")
    m.add_argument("kind", choices=["grant", "reconcile", "ack_overrun", "seed_opening", "correct", "project_cap"]); m.add_argument("fields", nargs="+")
    mg = sub.add_parser("migrate", help="lift an older ledger to the current layout after a verified backup copy")
    mg.add_argument("db"); mg.add_argument("backup")
    bk = sub.add_parser("backup"); bk.add_argument("db"); bk.add_argument("dest")
    rs = sub.add_parser("restore", help="restore a backup as a NEW ledger (new id, approvals void, pending kept)")
    rs.add_argument("backup"); rs.add_argument("dest"); rs.add_argument("--sha256", required=True)
    a = ap.parse_args(argv)
    if a.cmd in ("migrate", "backup", "restore"):
        out = (migrate(a.db, a.backup) if a.cmd == "migrate" else backup_ledger(a.db, a.dest) if a.cmd == "backup"
               else restore_ledger(a.backup, a.dest, expect_sha256=a.sha256))
        print(json.dumps(out, sort_keys=True))
        return
    if a.cmd == "message":
        f = list(a.fields)
        if a.kind == "grant" and len(f) == 5:                 # id project usd calls expires_ms
            f[2] = str(to_micro(float(f[2]), name="amount"))
        elif a.kind == "reconcile" and len(f) == 2:           # call_id usd
            f[1] = str(to_micro(float(f[1]), name="actual", allow_zero=True))
        elif a.kind == "ack_overrun" and len(f) != 3:
            raise CostBlocked("ack_overrun fields: project freeze_call_id freeze_since_ms (see report)")
        elif a.kind == "seed_opening" and len(f) == 3:        # project period usd
            f[2] = str(to_micro(float(f[2]), name="amount"))
        elif a.kind == "correct" and len(f) == 2:             # call_id usd(+/-) -> call_id delta_micro nth
            usd = float(f[1])
            gm = Gate(a.db)
            try:
                nth = gm.db.execute("SELECT COUNT(*) FROM corrections WHERE call_id=?", (f[0],)).fetchone()[0] + 1
            finally:
                gm.close()
            f = [f[0], str((-1 if usd < 0 else 1) * to_micro(abs(usd), name="delta")), str(nth)]
        if a.kind == "project_cap":                           # project period usd -> the next chain row (seq and prev are read from the ledger)
            if len(f) != 3:
                raise CostBlocked("project_cap fields: project period usd")
            if not a.pub:
                raise CostBlocked("project_cap message needs --pub: the chain is verified with the pinned approver key, there is no unverified path")
            gv = Gate(a.db, grant_verifier=_verifier_from_files(a.pub))
            try:
                f = list(gv.cap_fields(f[0], f[1], float(f[2])))
                print(approval_message(a.kind, gv.ledger_id, *f).decode("utf-8"))
            finally:
                gv.close()
            return
        gm = Gate(a.db)
        try:
            print(approval_message(a.kind, gm.ledger_id, *f).decode("utf-8"))
        finally:
            gm.close()
        return
    g = Gate(a.db, grant_verifier=_verifier_from_files(a.pub) if getattr(a, "pub", None) else None)
    try:
        kw = dict(actor=getattr(a, "actor", None), evidence=getattr(a, "evidence", None), signature=getattr(a, "sig", None))
        if a.cmd == "report":
            print(json.dumps(g.report(a.period), ensure_ascii=False, sort_keys=True, indent=1))
        elif a.cmd == "revoke":
            g.revoke(a.approval_id, actor=a.actor, evidence=a.evidence)      # stopping spending needs no signature
            print("revoked", a.approval_id)
        elif a.cmd == "reconcile":
            print(g.reconcile(a.call_id, float(a.actual_usd), **kw))
        elif a.cmd == "grant":
            g.grant(a.approval_id, a.project, float(a.max_usd), int(a.max_calls), int(a.expires_ms), **kw)
            print("granted", a.approval_id)
        elif a.cmd == "cap":
            g.set_project_cap(a.project, a.period, float(a.usd), signature=a.sig)
            print("cap set", a.project, a.period)
        elif a.cmd == "correct":
            print(g.correct(a.call_id, float(a.usd), **kw))
        elif a.cmd == "ack-overrun":
            g.ack_overrun(a.project, **kw)
            print("acknowledged", a.project)
        else:
            print(g.seed_opening(a.project, a.period, float(a.usd), **kw))

    finally:
        g.close()

if __name__ == "__main__":
    _main()
