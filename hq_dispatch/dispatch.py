"""Dispatcher: task -> RUN / DEFER / DUPLICATE / NEEDS_APPROVAL / DENIED with a reason and a traceable candidate chain.

Order (same vocabulary as hq_resource.planner so the two plug together, parity-tested when both are present):
  1 duplicate input (project, kind, input_hash) already planned   -> DUPLICATE
  2 server pressure CRIT and task not essential                    -> DEFER
  3 eligibility + ranking by router_lab (effort variants, rework, proof gate, fallback chain)
  4 nothing eligible                                               -> DENIED
  5 best pick unavailable: wait for the earliest free window if inside the deadline, else NEEDS_APPROVAL
  6 paid pick while a free eligible one exists (paid fallback)     -> NEEDS_APPROVAL unless a human approved this task
  7 budget tiers on the running total (committed+reserved+pending+unattributed): hard ceiling DENIED, reserve zone
    NEEDS_APPROVAL, restrict zone blocks non-essential paid work, project cap DENIED
Approvals are only read (`approved_ids`), never created here. `shadow` compares with the real Router.select.
"""
from hq_core import router_lab as L

MICRO = 1_000_000
TIERS = (("NORMAL", 0), ("WARN", 40 * MICRO), ("RESTRICT", 64 * MICRO), ("BLOCK_NEW", 80 * MICRO))
HARD_CEILING = 100 * MICRO
INTERNAL_CEILING = 50 * MICRO   # cost-gate code ceiling (stricter); runs above it are flagged, same as the planner
ACTIVE_UNIT = "active"
RUN, DEFER, DUPLICATE, NEEDS_APPROVAL, DENIED = "RUN", "DEFER", "DUPLICATE", "NEEDS_APPROVAL", "DENIED"
FAR = 10**9


def tier(total):
    name = TIERS[0][0]
    for n, edge in TIERS:
        if total >= edge:
            name = n
    return "FORBIDDEN" if total > HARD_CEILING else name


def to_res(d):
    """hq_resource-style resource dict -> router_lab.Res (window handled by the dispatcher's own call counter)."""
    return L.Res(d["id"], d["kind"], frozenset(d["caps"]), d["quality"], d["max_risk"], d["data_max"],
                 d["cost_per_call"], d.get("latency_ms", 1000), d["calls_per_window"], 10**12, d["approved"],
                 d.get("needs_approval", False), d.get("model", ""), d.get("effort", ""))


class Dispatcher:
    def __init__(self, resources, spend_total=0, unit_spent=None, unit_caps=None, pressure_slots=2, book=None,
                 approved_ids=(), now=0, unit_status=None, allow_paid=False):
        self.raw = {r["id"]: dict(r) for r in resources}
        self.res = [to_res(r) for r in resources]
        self.left = {r["id"]: r["calls_left"] for r in resources}
        self.book = book or L.Book()
        self.total = spend_total
        self.unit_spent = dict(unit_spent or {})
        self.unit_caps = dict(unit_caps or {})
        self.slots = pressure_slots
        self.approved = set(approved_ids)
        self.allow_paid = allow_paid      # flow/v1: false by default (extra cost $0); a paid pick then needs a human, always
        self.unit_status = dict(unit_status or {})   # registry state per project; unknown or not 'active' = DENIED (fail closed)
        self.now = now
        self.seen = {}
        self.log = []

    def _tk(self, t):
        return {t["kind"]: L.TaskKind(t["kind"], frozenset(t["caps"]), bool(t.get("deterministic_ok")), 1)}

    def decide(self, t, router_pick=None):
        item = {"task": t["id"], "project": t["project"]}
        key = (t["project"], t["kind"], t["input_hash"]) if t.get("input_hash") else None
        if self.unit_status.get(t["project"]) != ACTIVE_UNIT:
            item.update(status=DENIED, reason="unit not active: %s" % self.unit_status.get(t["project"], "UNKNOWN"))
        elif key and key in self.seen:
            item.update(status=DUPLICATE, reason="same input already planned: %s" % self.seen[key])
        elif self.slots == 0 and not t.get("essential"):
            item.update(status=DEFER, reason="server critical")
        else:
            item.update(self._route(t, key))
        if router_pick is not None:   # shadow: what the real Router would have chosen
            item["shadow"] = {"router": router_pick, "lab": item.get("resource"), "diverges": router_pick != item.get("resource")}
        self.log.append(item)
        return item

    def _route(self, t, key):
        task = {"kind": t["kind"], "difficulty": t.get("difficulty", 1), "risk": t["risk"], "quality": t["quality"],
                "sensitivity": t["sensitivity"]}
        for r in self.res:                     # reflect calls already used in this window (window start is 0)
            self.book.used[(r.id, 0)] = r.calls_per_window - self.left[r.id]
        chain, calls = L.lab_rank(self.book, self.res, self._tk(t), task, self.now, True, calls=t["calls"])
        if not chain:
            return {"status": DENIED, "reason": "no eligible resource"}
        r, info = chain[0]
        est = r.cost_per_call * calls
        out = {"resource": r.id, "est_cost_micro": est, "chain": [c[0].id for c in chain][:4]}
        if not info["available"]:
            free = [c[0] for c in chain if c[0].cost_per_call == 0]
            reset = min((self.raw[f.id].get("reset_at", self.now + FAR) for f in free), default=None)
            if reset is not None and reset - self.now <= t.get("deadline_s", FAR):
                return dict(out, status=DEFER, reason="window exhausted", retry_at=reset)
            return dict(out, status=NEEDS_APPROVAL, reason="all free resources exhausted before deadline")
        paid = r.cost_per_call > 0
        if paid and not self.allow_paid and t["id"] not in self.approved:
            return dict(out, status=NEEDS_APPROVAL, reason="paid resource not enabled (needs approval)")
        if info["needs_human"] and t["id"] not in self.approved:
            return dict(out, status=NEEDS_APPROVAL, reason="paid fallback needs approval")
        if paid:
            after = self.total + est
            if after > HARD_CEILING:
                return dict(out, status=DENIED, reason="above hard ceiling")
            if after >= TIERS[3][1] and t["id"] not in self.approved:
                return dict(out, status=NEEDS_APPROVAL, reason="reserve zone (user approval)")
            if tier(after) in ("RESTRICT", "BLOCK_NEW") and not t.get("essential"):
                return dict(out, status=DENIED, reason="non-essential blocked at %s" % tier(after))
            cap = self.unit_caps.get(t["project"])
            if cap is None:                    # paid work needs a project cap row; no row is not "unlimited"
                return dict(out, status=DENIED, reason="no project cap row")
            if self.unit_spent.get(t["project"], 0) + est > cap:
                return dict(out, status=DENIED, reason="project cap")
        self.left[r.id] -= calls
        if paid:
            self.total += est
            self.unit_spent[t["project"]] = self.unit_spent.get(t["project"], 0) + est
        if key:
            self.seen[key] = t["id"]
        out["status"] = RUN
        if paid and self.total > INTERNAL_CEILING:
            out["over_enforced_ceiling"] = True
        return out

    def outcome(self, item, task, win, reworked=False, cost=0):
        """Feed a finished run back so the next decision learns (success, rework, cost)."""
        L.Book.record(self.book, item["resource"], task["kind"], win, reworked, cost, False, L.band_of(
            {"difficulty": task.get("difficulty", 1)}))

    def seed(self, rows):
        """Warm start from recorded history: rows shaped like Router.evaluate() output
        ({"resource","kind","runs","success_pm"}). Without history every resource is unproven (risk>1 refused)."""
        for row in rows:
            runs, pm = row["runs"], row["success_pm"] or 0
            wins = runs * pm // 1000
            for i in range(runs):
                L.Book.record(self.book, row["resource"], row["kind"], i < wins, False, 0, False, "easy")
        self.book.explored.clear()
