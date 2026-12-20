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
from collections import namedtuple

UNDERPERFORM = 0.25                           # proven resource trailing an equal-or-lower-declared peer by this much is kept
                                              # much is kept off risk>=2 work (catches overclaim and silent drift)
PROVEN_RUNS = 8                               # attempts before a resource counts as proven for a kind
EXPLORE_SHARE_PM = 100                        # at most 10% of a kind's tasks go to unproven resources
PRIOR_STRENGTH = 4.0
ATTEMPT_OVERHEAD = 500                        # micro-USD per call: a failed or redone free attempt still costs time, so a free
                                              # resource that keeps failing ranks below one that works
COST_TOLERANCE = 0.10                         # among available picks within this of the best cost-per-accepted, take the
                                              # cheapest per call: noisy estimates must not buy a pricier model for a tiny edge


Res = namedtuple("Res", "id kind caps quality max_risk data_max cost_per_call latency_ms calls_per_window window_ms "
                 "approved needs_approval model effort provider", defaults=(1000, 10**6, 3_600_000, True, False, "", "", ""))
# kind: deterministic | subscription | api; quality 1..5; max_risk 1..3; data_max 0..2; cost in micro-USD


TaskKind = namedtuple("TaskKind", "kind caps deterministic_ok base_calls")


class Stat:
    def __init__(self):
        self.runs = self.wins = self.reworks = self.cost = 0


class Book:
    """Per (resource, kind, band) outcome statistics plus window usage."""
    def __init__(self):
        self.stats = {}
        self.used = {}       # (resource, window_start) -> calls
        self.explored = {}   # kind -> [explore_runs, total_runs]
        self.open_until = {}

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
    if res.kind == "api" and res.cost_per_call == 0:
        return "cost unverified"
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


def rates(res, task, st, peer=None):
    """(success mean, success lower bound, rework mean). The prior is the pooled success of resources that
    declare the same quality on this kind and band when that is known (so a thinly tried model is not judged
    better than its equals only because nobody has seen it fail), else the quality-based guess."""
    p0 = _prior(res, task) if peer is None else peer
    n = st.runs + PRIOR_STRENGTH
    mean = (st.wins + p0 * PRIOR_STRENGTH) / n
    lcb = max(0.0, mean - 1.64 * (mean * (1 - mean) / n) ** 0.5)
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


def lab_rank(book, resources, tks, task, now, allow_paid, exclude=frozenset(), calls=None, independent_of=frozenset()):
    """Ordered plan: [(resource, info)], best first, then the fallback chain. Empty list = nothing eligible.
    independent_of: providers that may not take this task (an independent review never goes back to the
    implementer's provider). Unlike `exclude` this never falls back: no independent resource = empty list."""
    tk = tks[task["kind"]]
    calls = tk.base_calls * task["difficulty"] if calls is None else calls   # explicit calls: caller knows the real size
    el = [r for r in resources if why_not(r, tk, task, calls) is None and (allow_paid or r.cost_per_call == 0)]
    if tk.deterministic_ok and any(r.kind == "deterministic" for r in el):
        el = [r for r in el if r.kind == "deterministic"]
    # escalation: a resource that already failed THIS task is not asked again while another eligible one remains
    el = [r for r in el if r.id not in exclude] or el
    if independent_of:
        el = [r for r in el if r.provider and r.provider not in independent_of]   # unknown provider = not independent
    exp = book.explored.get(task["kind"], [0, 0])

    band = band_of(task)
    pooled = {}
    for r in resources:
        st = book.stats.get((r.id, task["kind"], band))
        if st is not None:
            w = pooled.setdefault(r.quality, [0, 0])
            w[0] += st.wins
            w[1] += st.runs

    def peer_of(r):
        w = pooled.get(r.quality)
        return w[0] / w[1] if w and w[1] >= PROVEN_RUNS else None

    def view(r):
        """(band stats used for the estimate, whole-kind runs used to decide 'proven', mean). The estimate uses
        this band's own outcomes on top of the peer prior; the whole-kind history only decides provenness."""
        st = book.stats.get((r.id, task["kind"], band), Stat())
        whole = book.stats.get((r.id, task["kind"], "*"), Stat())
        return st, whole.runs, rates(r, task, st, peer_of(r))[0]

    views = {r.id: view(r) for r in el}
    plan = []
    for r in el:
        st, whole_runs, _ = views[r.id]
        mean, lcb, rework = rates(r, task, st, peer_of(r))
        proven = whole_runs >= PROVEN_RUNS or r.kind == "deterministic"
        if not proven:
            if task["risk"] > 1:
                continue                                   # unproven: low-risk work only
            if exp[1] and exp[0] * 1000 // exp[1] >= EXPLORE_SHARE_PM and exp[1] >= 10:
                continue                                   # exploration cap reached
        elif task["risk"] > 1:
            # Overclaim/drift check on the whole-kind record (more data than one band), relative to proven peers that
            # declare no more quality, so a hard task mix does not look like weakness; with no peer, against the
            # resource's own declared-quality prior. Trailing by UNDERPERFORM keeps it off risky work.
            def wmean(o):
                return rates(o, task, book.stats.get((o.id, task["kind"], "*"), Stat()))[0]
            peers = [wmean(o) for o in el if o.id != r.id and o.quality <= r.quality
                     and (views[o.id][1] >= PROVEN_RUNS or o.kind == "deterministic")]
            ref = max(peers) if peers else _prior(r, task)
            if wmean(r) < ref - UNDERPERFORM:
                continue
        ok, _, _ = available(book, r, calls, now)
        per_accepted = (r.cost_per_call + (ATTEMPT_OVERHEAD if r.kind != "deterministic" else 0)) * calls / max(0.05, mean * (1 - rework))
        plan.append(((0 if ok else 1, per_accepted, r.latency_ms, r.id), r,
                     {"p": round(mean, 3), "lcb": round(lcb, 3), "rework": round(rework, 3), "available": ok,
                      "unproven": not proven, "est": int(per_accepted)}))
    plan.sort(key=lambda x: x[0])
    avail = [x for x in plan if x[0][0] == 0]
    if avail:
        best = avail[0][0][1]
        near = [x for x in avail if x[0][1] <= best * (1 + COST_TOLERANCE)]
        pick = min(near, key=lambda x: (x[1].cost_per_call, x[0][1], x[0][3]))
        plan.remove(pick)
        plan.insert(0, pick)
    chain = []
    any_free = any(r.cost_per_call == 0 for r in el)      # engine meaning: ANY eligible free resource, before this gate
    for _, r, info in plan:
        # a paid pick while a free eligible one exists = Router's paid_fallback: a human decides
        info["needs_human"] = bool(r.needs_approval or (r.cost_per_call > 0 and any_free))
        chain.append((r, info))
    return chain, calls
