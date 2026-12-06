"""Phase 6 integrated finance and business review for the synthetic executor (Claude, 2026-12-07).

A common reporting standard so HQ can review cost and business progress across affiliates. Pure functions
over an append-only ledger plus read-only queries of the Hub DB; nothing here moves money, calls a vendor or
reads a real account. All data in tests and examples is synthetic.

- Entry contract `hq.ledger.v1` (`validate_entry`): one cost line with unit, time, category, amount and its
  source. amount None = unknown (never 0). Amounts are the Hub's integer cost units.
- Cost categories (CATEGORIES) and sources (SOURCES) are fixed lists; anything else is refused.
- Period = the Hub's budget month (UTC calendar month of `at`, `policy._period`), so ledger and budgets agree.
- Duplicates: entry_id is unique; the same body again is a no-op, a different body is a conflict (review).
- Corrections: an entry may correct one earlier entry of the same unit (never delete). Corrections and manual
  entries need an HQ approver; the original stays for the trail and the correction replaces it in totals.
- Aggregation keeps the entry ids behind every number (trace) and counts unknown amounts separately.
- Reconciliation compares the ledger with Hub settlements and with vendor invoices and lists every mismatch
  as a review item; nothing is auto-fixed.
- Exposure: HQ humans see everything, unit humans their own unit, AI/service principals no finance data.
"""
import hashlib
import json
import time

from .connect import validate_report
from .policy import canonical
from .queue import identifier

CONTRACT = "hq.ledger.v1"
CATEGORIES = ("model_api", "subscription", "infra", "data", "tools", "other")
SOURCES = ("hub_settlement", "vendor_invoice", "unit_report", "manual")
ENTRY_KEYS = {"contract", "entry_id", "unit", "at", "category", "amount", "source", "ref", "corrects",
              "approved_by", "note"}
HUB_CATEGORIES = ("model_api",)  # categories whose spend goes through Hub settlements
MAX_AMOUNT = 10 ** 12
MAX_AT = 2 ** 53
MAX_TEXT = 160


def period_of(at_ms):
    """Budget month of a time (same rule as the Hub's budgets: UTC calendar month)."""
    return time.strftime("%Y-%m", time.gmtime(at_ms // 1000))


def _text(v, n):
    return isinstance(v, str) and len(v) <= n and v.isprintable()


def _ident(v):
    try:
        identifier(v)
        return True
    except (TypeError, ValueError):
        return False


def validate_entry(e):
    """Errors in a ledger entry under hq.ledger.v1 (empty list = valid)."""
    if not isinstance(e, dict):
        return ["entry must be an object"]
    if set(e) != ENTRY_KEYS:
        missing, extra = sorted(ENTRY_KEYS - set(e)), sorted(set(e) - ENTRY_KEYS)
        return (["missing " + ",".join(missing)] if missing else []) + (["unknown " + ",".join(extra)] if extra else [])
    errors = []
    if e["contract"] != CONTRACT:
        errors.append("contract must be " + CONTRACT)
    for key in ("entry_id", "unit"):
        if not _ident(e[key]):
            errors.append("invalid " + key)
    if type(e["at"]) is not int or not 0 <= e["at"] < MAX_AT:
        errors.append("at must be a non-negative integer (ms)")
    if e["category"] not in CATEGORIES:
        errors.append("category must be one of " + "/".join(CATEGORIES))
    if e["amount"] is not None and (type(e["amount"]) is not int or not 0 <= e["amount"] <= MAX_AMOUNT):
        errors.append("amount must be null (unknown) or a non-negative integer")
    if e["source"] not in SOURCES:
        errors.append("source must be one of " + "/".join(SOURCES))
    if not _text(e["ref"], 120):
        errors.append("ref must be printable text")
    if not _text(e["note"], MAX_TEXT):
        errors.append("note must be printable text up to %d characters" % MAX_TEXT)
    if e["corrects"] is not None and not _ident(e["corrects"]):
        errors.append("invalid corrects")
    if e["approved_by"] is not None and not _ident(e["approved_by"]):
        errors.append("invalid approved_by")
    if (e["corrects"] is not None or e["source"] == "manual") and e["approved_by"] is None:
        errors.append("corrections and manual entries need an approver")
    return errors


def _dup_key(e):
    """Same cost under another id: (unit, source, normalised ref). A Hub settlement ref names one job attempt,
    so for hub_settlement the unit is left out (one job booked under two units is a duplicate too)."""
    ref = " ".join(e["ref"].split()).casefold()
    return ("*" if e["source"] == "hub_settlement" else e["unit"], e["source"], ref)


def scope_of(principal):
    """Finance exposure for a principal row {id, kind, unit}: 'hq' (all), 'unit' (own unit) or None."""
    if principal is None or principal.get("kind") != "human":
        return None  # AI and service principals do not read finance data
    return "hq" if principal.get("unit") == "hq" else "unit"


class Ledger:
    """Append-only ledger. `approvers`: ids of HQ humans allowed to approve corrections and manual entries."""

    def __init__(self, approvers=()):
        if isinstance(approvers, (str, bytes)) or not all(_ident(a) for a in approvers):
            raise ValueError("approvers must be a collection of principal ids")
        self.approvers = frozenset(approvers)
        self._by_ref = {}        # (unit, source, ref) -> entry ids, to flag the same cost under a new id
        self._entries = {}       # entry_id -> entry (originals and corrections, nothing removed)
        self._digests = {}
        self._replaced_by = {}   # entry_id -> entry_id of its correction
        self._review = []        # refused or conflicting input, for HQ review

    def _flag(self, kind, entry_id, detail, at=None):
        """at None = a refused input: its own date is the submitter's word, so it shows in every month's review."""
        self._review.append({"kind": kind, "entry_id": entry_id, "detail": detail,
                             "period": period_of(at) if at is not None else None})

    # Read-only views (copies): the ledger is append-only, so nothing outside add() changes its records.
    @property
    def entries(self):
        return {k: dict(v) for k, v in self._entries.items()}

    @property
    def review(self):
        return [dict(r) for r in self._review]

    @property
    def replaced_by(self):
        return dict(self._replaced_by)

    def entry(self, entry_id):
        return dict(self._entries[entry_id])

    def add(self, e):
        """'stored', 'duplicate' or 'refused' (with a review item). Invalid shape raises ValueError."""
        errors = validate_entry(e)
        if errors:
            raise ValueError("; ".join(errors))
        digest = hashlib.sha256(canonical(e).encode()).hexdigest()
        eid = e["entry_id"]
        if eid in self._entries:
            if self._digests[eid] == digest:
                return "duplicate"
            self._flag("conflict", eid, "entry_id reused with a different body")
            return "refused"
        if e["approved_by"] is not None and e["approved_by"] not in self.approvers:
            self._flag("approval", eid, "approver is not an HQ approver")
            return "refused"
        target = e["corrects"]
        if target is not None:
            if target not in self._entries:
                self._flag("correction", eid, "corrects an unknown entry")
                return "refused"
            if self._entries[target]["unit"] != e["unit"]:
                self._flag("correction", eid, "correction changes the unit")
                return "refused"
            if target in self._replaced_by:
                self._flag("correction", eid, "entry already corrected by " + self._replaced_by[target])
                return "refused"
        self._entries[eid] = dict(e)
        self._digests[eid] = digest
        if target is not None:
            self._replaced_by[target] = eid
        key = _dup_key(e)
        chain = self.trail(eid)
        same = [x for x in self._by_ref.get(key, []) if x not in chain and x not in self._replaced_by]
        self._by_ref.setdefault(key, []).append(eid)
        if same:
            self._flag("possible_duplicate", eid, "same unit/source/ref as " + ",".join(same), e["at"])
        return "stored"

    def live(self):
        """Entries that count: every entry not replaced by a correction, in entry order (copies)."""
        return [dict(e) for eid, e in self._entries.items() if eid not in self._replaced_by]

    def duplicates(self):
        """Live entry ids that share a duplicate key (see _dup_key) with another live entry."""
        groups = {}
        for e in self.live():
            groups.setdefault(_dup_key(e), []).append(e["entry_id"])
        return {i for ids in groups.values() if len(ids) > 1 for i in ids}

    def trail(self, entry_id):
        """Original -> ... -> live entry ids for any entry in a correction chain."""
        first = entry_id
        while self._entries[first]["corrects"] is not None:
            first = self._entries[first]["corrects"]
        chain = [first]
        while chain[-1] in self._replaced_by:
            chain.append(self._replaced_by[chain[-1]])
        return chain


def _visible(unit, viewer):
    scope = scope_of(viewer if isinstance(viewer, dict) else None)
    if scope is None:
        raise PermissionError("no finance access")
    return scope == "hq" or unit == viewer["unit"]


def aggregate(ledger, period, viewer):
    """Totals for one budget month, by unit and category, as the viewer may see them. Each row keeps the
    entry ids it came from; unknown amounts are counted, never added as 0."""
    _visible(None, viewer)  # refuse a viewer without finance access before looking at any data
    rows = {}
    dup = ledger.duplicates()
    invoiced = {}
    month = [e for e in ledger.live() if period_of(e["at"]) == period]
    hub_lines = {(e["unit"], e["category"]) for e in month if e["source"] == "hub_settlement"}  # per unit
    # Overlap check for independent spend: an invoice outside HUB_CATEGORIES is counted (no undercount), but if
    # the same unit/category also has Hub lines or unit/manual entries that month, both may describe the same
    # spend -> marked as possible duplicates (complete=false) for HQ review instead of guessing.
    overlap = set()
    for e in month:
        if e["source"] == "vendor_invoice" and e["category"] not in HUB_CATEGORIES:
            twins = [x["entry_id"] for x in month if x["source"] != "vendor_invoice" and x["category"] == e["category"]
                     and (x["unit"] == e["unit"] or x["source"] == "hub_settlement")]
            if twins:
                overlap.update(twins + [e["entry_id"]])
    # Only the viewer's own scope: another unit's invoice ids are not shown, and another unit's settlement
    # does not cover this unit's invoice.
    uncovered = [e["entry_id"] for e in month if e["source"] == "vendor_invoice" and e["category"] in HUB_CATEGORIES
                 and (e["unit"], e["category"]) not in hub_lines and _visible(e["unit"], viewer)]
    for e in ledger.live():
        if period_of(e["at"]) != period or not _visible(e["unit"], viewer):
            continue
        if e["source"] == "vendor_invoice" and e["category"] in HUB_CATEGORIES:
            # An invoice for spend the Hub settles is evidence for spend already booked, not more spend: it is
            # shown beside the totals and compared in reconcile(), never added to them. An invoice in a category
            # the Hub never settles (e.g. a subscription) is independent spend and counts below (no undercount).
            v = invoiced.setdefault(e["category"], {"known": 0, "unknown": 0, "entries": []})
            if e["amount"] is None:
                v["unknown"] += 1
            else:
                v["known"] += e["amount"]
            v["entries"].append(e["entry_id"])
            continue
        r = rows.setdefault((e["unit"], e["category"]), {"unit": e["unit"], "category": e["category"],
                                                         "known": 0, "unknown": 0, "entries": [], "duplicates": []})
        if e["amount"] is None:
            r["unknown"] += 1
        else:
            r["known"] += e["amount"]
        r["entries"].append(e["entry_id"])
        if e["entry_id"] in dup or e["entry_id"] in overlap:
            r["duplicates"].append(e["entry_id"])
    out = [rows[k] for k in sorted(rows)]
    # Complete only when there is data, nothing is unknown and nothing may be counted twice.
    return {"period": period, "rows": out, "known_total": sum(r["known"] for r in out),
            "unknown_entries": sum(r["unknown"] for r in out), "empty": not out,
            "invoiced": {k: invoiced[k] for k in sorted(invoiced)},
            "possible_duplicates": sorted(i for r in out for i in r["duplicates"]),
            "invoices_without_settlement": uncovered,
            "complete": bool(out) and not uncovered and all(r["unknown"] == 0 and not r["duplicates"] for r in out)}


def hub_settlements(q, period):
    """Read-only: the Hub's cost reservations for a month, one row per job attempt."""
    return [dict(r) for r in q.db.execute(
        """SELECT job,generation,unit,period,amount,actual,state FROM reservations WHERE period=?
        ORDER BY job,generation""", (period,))]


def reconcile(ledger, settlements, period, viewer):
    """Mismatches between the ledger (hub_settlement and vendor_invoice lines) and the Hub's settlements for
    a month. Returns review items; never changes anything. Ledger hub lines use ref 'job:<id>:<generation>'."""
    review = []
    if scope_of(viewer if isinstance(viewer, dict) else None) != "hq":
        raise PermissionError("reconciliation is an HQ review")
    lines = {}
    for e in ledger.live():
        if period_of(e["at"]) == period and e["source"] == "hub_settlement":
            if e["ref"] in lines:
                review.append({"kind": "duplicate_line", "ref": e["ref"], "entries": [lines[e["ref"]]["entry_id"], e["entry_id"]]})
            else:
                lines[e["ref"]] = e
    seen = set()
    for s in settlements:
        if s["period"] != period or s["state"] in ("reserved", "released"):
            continue  # still running or never spent: nothing to account yet
        ref = "job:%d:%d" % (s["job"], s["generation"])
        seen.add(ref)
        e = lines.get(ref)
        if s["state"] == "unknown":
            review.append({"kind": "hub_cost_unknown", "ref": ref, "unit": s["unit"]})
            continue
        if e is None:
            review.append({"kind": "missing_in_ledger", "ref": ref, "unit": s["unit"], "hub": s["actual"]})
        elif e["unit"] != s["unit"]:
            review.append({"kind": "unit_mismatch", "ref": ref, "ledger": e["unit"], "hub": s["unit"]})
        elif e["amount"] is None:
            review.append({"kind": "ledger_cost_unknown", "ref": ref, "entry": e["entry_id"]})
        elif e["amount"] != s["actual"]:
            review.append({"kind": "amount_mismatch", "ref": ref, "entry": e["entry_id"], "ledger": e["amount"],
                           "hub": s["actual"]})
    for ref, e in sorted(lines.items()):
        if ref not in seen:
            review.append({"kind": "missing_in_hub", "ref": ref, "entry": e["entry_id"]})
    # Vendor invoices against what the Hub settled for the same category (model_api by default).
    for cat in CATEGORIES:
        inv = [e for e in ledger.live() if period_of(e["at"]) == period and e["source"] == "vendor_invoice"
               and e["category"] == cat]
        hub = [e for e in lines.values() if e["category"] == cat]
        if not hub and cat not in HUB_CATEGORIES:
            continue  # spend the Hub never settles (e.g. subscriptions): nothing to compare the invoice with
        if not inv:
            if hub:
                review.append({"kind": "missing_invoice", "category": cat,
                               "entries": sorted(e["entry_id"] for e in hub)})
            continue
        if any(e["amount"] is None for e in inv + hub):
            review.append({"kind": "invoice_unknown", "category": cat})
            continue
        a, b = sum(e["amount"] for e in inv), sum(e["amount"] for e in hub)
        if a != b:
            review.append({"kind": "invoice_mismatch", "category": cat, "invoice": a, "settled": b,
                           "entries": [e["entry_id"] for e in inv]})
    return review + [r for r in ledger.review if r["period"] in (period, None)]


def business_summary(reports, ledger, period, viewer, units):
    """One row per unit the viewer may see: latest report (hq.report.v1) and the month's cost, with flags
    for what needs a look. Missing data is flagged, never shown as normal."""
    agg = aggregate(ledger, period, viewer)  # also refuses viewers without finance access
    out = []
    listed = set(units)
    for unit in sorted(listed | {r["unit"] for r in agg["rows"]}):
        if not _visible(unit, viewer):
            continue
        flags = []
        valid = [r for r in reports if isinstance(r, dict) and not validate_report(r)]
        if unit not in listed:
            flags.append("unit not in registry list")  # its cost is shown, not dropped
        if any(isinstance(r, dict) and r.get("unit") == unit and validate_report(r)
               and (type(r.get("at")) is not int or not 0 <= r["at"] < MAX_AT or period_of(r["at"]) == period)
               for r in reports):
            flags.append("invalid report ignored")
        mine = [r for r in valid if r["unit"] == unit and period_of(r["at"]) == period]
        latest = max(mine, key=lambda r: (r["at"], r["run_id"])) if mine else None
        cost = [r for r in agg["rows"] if r["unit"] == unit]
        if latest is None:
            flags.append("no report this period")
        elif latest["state"] == "막힘":
            flags.append("blocked")
        if not cost:
            flags.append("no cost entries")  # not the same as 0
        if any(r["unknown"] for r in cost):
            flags.append("cost unknown")
        if any(r["duplicates"] for r in cost):
            flags.append("possible duplicate cost")
        if latest is not None and latest["cost_usd"] is None:
            flags.append("report cost unknown")
        out.append({"unit": unit, "state": latest["state"] if latest else None,
                    "done": latest["done"] if latest else None, "blocked": latest["blocked"] if latest else None,
                    "evidence": latest["evidence"] if latest else [],
                    "report": latest["run_id"] if latest else None,
                    "known_cost": sum(r["known"] for r in cost) if cost else None,
                    "unknown_cost_entries": sum(r["unknown"] for r in cost),
                    "cost_entries": [i for r in cost for i in r["entries"]], "flags": flags})
    return out


def to_json(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)
