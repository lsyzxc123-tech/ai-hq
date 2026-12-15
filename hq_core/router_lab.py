"""Model router lab: a pure-function selector that sits beside hq_core/router.py (Claude, 2026-12-15).

Nothing here touches the Router, the queue, the cost gate or any permission. It only ranks resources that
the signed registry already approved, so policy stays where it is: the lab can never make a resource
eligible, it can only choose among the ones `eligible()` lets through (same rules as Router._fits).

What it adds over Router.select (baseline = cheapest expected cost / smoothed success, no effort axis):
  1. effort axis: one registry row per (model, effort) variant, so effort is data, not code.
  2. rework: a result that passed but had to be redone counts against the resource (cost per ACCEPTED result).
  3. proof gate: an unproven resource (new AI) may only take low-risk work, up to an exploration cap; a proven
     one that trails its own declared quality is kept off risky work (overclaim, silent drift).
  4. fallback chain: an ordered list of next choices; a paid step after a free one is flagged for a human
     (same meaning as Router's paid_fallback), never taken silently.
Money is integer micro-USD, like the router's cost_per_call.
"""
from dataclasses import dataclass, field
from math import sqrt

UNDERPERFORM = 0.25                           # proven resource whose success trails its own declared-quality prior by this
                                              # much is kept off risk>=2 work (catches overclaim and silent drift)
PROVEN_RUNS = 8                               # attempts before a resource counts as proven for a kind
EXPLORE_SHARE_PM = 100                        # at most 10% of a kind's tasks go to unproven resources
PRIOR_STRENGTH = 4.0


@dataclass(frozen=True)
class Res:
    id: str
    kind: str                 # deterministic | subscription | api
    caps: frozenset
    quality: int              # 1..5
    max_risk: int             # 1..3
    data_max: int             # 0..2
    cost_per_call: int        # micro-USD
    latency_ms: int = 1000
    calls_per_window: int = 10**6
    window_ms: int = 3_600_000
    approved: bool = True
    needs_approval: bool = False
    model: str = ""
    effort: str = ""


@dataclass(frozen=True)
class TaskKind:
    kind: str
    caps: frozenset
    deterministic_ok: bool
    base_calls: int


@dataclass
class Stat:
    runs: int = 0
    wins: int = 0
    reworks: int = 0
    cost: int = 0


@dataclass
class Book:
    """Per (resource, kind) outcome statistics plus window usage."""
    stats: dict = field(default_factory=dict)
    used: dict = field(default_factory=dict)      # (resource, window_start) -> calls
    explored: dict = field(default_factory=dict)  # kind -> [explore_runs, total_runs]
    open_until: dict = field(default_factory=dict)

    def stat(self, rid, kind, band="*"):
        return self.stats.setdefault((rid, kind, band), Stat())

    def record(self, rid, kind, win, reworked, cost, unproven, band="*"):
        """Outcomes are kept per kind (band '*', what the Router uses) and per difficulty band."""
        for b in {"*", band}:
            s = self.stat(rid, kind, b)
            s.runs += 1
            s.wins += int(win)
            s.reworks += int(win and reworked)
            s.cost += cost
        e = self.explored.setdefault(kind, [0, 0])
        e[1] += 1
        e[0] += int(unproven)


def band_of(task):
    return "hard" if task["difficulty"] >= 3 else "easy"


def why_not(res, tk, task, calls):
    """Same eligibility as Router._fits plus paid filter; None = may take the task."""
    if not res.approved:
        return "not approved"
    if not tk.caps <= res.caps:
        return "missing capability"
    if res.quality < task["quality"]:
        return "quality too low"
    if res.max_risk < task["risk"]:
        return "risk too high"
    if res.data_max < task["sensitivity"]:
        return "data too sensitive"
    if calls > res.calls_per_window:
        return "task larger than window"
    return None


def _prior(res, task):
    return min(0.95, max(0.30, 0.55 + 0.12 * (res.quality - task["quality"]) - 0.04 * (task["difficulty"] - 1)))


def rates(res, task, st):
    """(success mean, success lower bound, rework mean) with a quality-based prior as pseudo-observations."""
    p0 = _prior(res, task)
    n = st.runs + PRIOR_STRENGTH
    mean = (st.wins + p0 * PRIOR_STRENGTH) / n
    lcb = max(0.0, mean - 1.64 * sqrt(mean * (1 - mean) / n))
    rework = (st.reworks + 0.1 * 2) / (st.wins + 2)
    return mean, lcb, rework


def available(book, res, calls, now):
    if book.open_until.get(res.id, 0) > now:
        return False, book.open_until[res.id], "circuit open"
    start = now - now % res.window_ms
    if book.used.get((res.id, start), 0) + calls > res.calls_per_window:
        return False, start + res.window_ms, "window exhausted"
    return True, now, None


def baseline_rank(book, resources, tks, task, now, allow_paid):
    """Faithful copy of Router.select's ordering (parity is tested against the real Router)."""
    tk = tks[task["kind"]]
    calls = tk.base_calls * task["difficulty"]
    el = [r for r in resources if why_not(r, tk, task, calls) is None and (allow_paid or r.cost_per_call == 0)]
    if tk.deterministic_ok and any(r.kind == "deterministic" for r in el):
        el = [r for r in el if r.kind == "deterministic"]
    out = []
    for r in el:
        s = book.stats.get((r.id, task["kind"], "*"), Stat())
        rate = max(1, (s.wins + 1) * 1000 // (s.runs + 2))
        ok, _, _ = available(book, r, calls, now)
        out.append(((0 if ok else 1, r.cost_per_call * calls * 1000 // rate, -rate, r.id), r))
    out.sort(key=lambda x: x[0])
    return [r for _, r in out], calls


def lab_rank(book, resources, tks, task, now, allow_paid, exclude=frozenset()):
    """Ordered plan: [(resource, info)], best first, then the fallback chain. Empty list = nothing eligible."""
    tk = tks[task["kind"]]
    calls = tk.base_calls * task["difficulty"]
    el = [r for r in resources if why_not(r, tk, task, calls) is None and (allow_paid or r.cost_per_call == 0)]
    if tk.deterministic_ok and any(r.kind == "deterministic" for r in el):
        el = [r for r in el if r.kind == "deterministic"]
    # escalation: a resource that already failed THIS task is not asked again while another eligible one remains
    el = [r for r in el if r.id not in exclude] or el
    exp = book.explored.get(task["kind"], [0, 0])
    plan = []
    for r in el:
        st = book.stats.get((r.id, task["kind"], band_of(task)), Stat())
        if st.runs < PROVEN_RUNS:   # thin band history: borrow the whole-kind history, never lose the prior
            st = book.stats.get((r.id, task["kind"], "*"), Stat())
        mean, lcb, rework = rates(r, task, st)
        proven = st.runs >= PROVEN_RUNS or r.kind == "deterministic"
        if not proven:
            if task["risk"] > 1:
                continue                                   # unproven: low-risk work only
            if exp[1] and exp[0] * 1000 // exp[1] >= EXPLORE_SHARE_PM and exp[1] >= 10:
                continue                                   # exploration cap reached
        elif task["risk"] > 1 and st.runs >= PROVEN_RUNS and mean < _prior(r, task) - UNDERPERFORM:
            continue                                       # proven to underperform its own claim
        ok, _, _ = available(book, r, calls, now)
        per_accepted = r.cost_per_call * calls / max(0.05, mean * (1 - rework))
        plan.append(((0 if ok else 1, per_accepted, r.latency_ms, r.id), r,
                     {"p": round(mean, 3), "lcb": round(lcb, 3), "rework": round(rework, 3), "available": ok,
                      "unproven": not proven, "est": int(per_accepted)}))
    plan.sort(key=lambda x: x[0])
    chain = []
    any_free = any(r.cost_per_call == 0 for _, r, _ in plan)
    for _, r, info in plan:
        # a paid pick while a free eligible one exists = Router's paid_fallback: a human decides
        info["needs_human"] = bool(r.needs_approval or (r.cost_per_call > 0 and any_free))
        chain.append((r, info))
    return chain, calls
