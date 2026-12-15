"""Synthetic allocation experiment for the model router lab (Claude, 2026-12-15). No network, no paid calls.

A hidden 'world' (true success and rework probabilities per resource) is an ASSUMPTION, not a measurement;
only the price ratios and the 12월 call mix come from the ledger (plan/모델라우터_공통기술_실측_2026-12-15.md).
It compares the current rule (baseline) with hq_core.router_lab on five scenarios and prints JSON.
Usage: python tools/router_sim.py [--tasks N] [--seeds a,b,c]
"""
import argparse
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from hq_core.router_lab import band_of, Book, Res, TaskKind, baseline_rank, lab_rank, why_not  # noqa: E402

H = 3_600_000
TKS = {t.kind: t for t in [
    TaskKind("script", frozenset({"text", "long"}), False, 2),
    TaskKind("review", frozenset({"text"}), False, 1),
    TaskKind("title", frozenset({"text"}), False, 1),
    TaskKind("summary", frozenset({"text"}), False, 1),
    TaskKind("tally", frozenset({"arith"}), True, 1),
]}
# kind weights follow the 12월 call mix (script 73, review 54, title 40, summary/analyst ~), tally = deterministic work
MIX = [("script", 30), ("review", 22), ("title", 16), ("summary", 20), ("tally", 12)]
TXT = frozenset({"text", "long", "arith"})


def registry():
    # cost_per_call in micro-USD; Opus script call ≈ $0.27 (ledger), others by official price ratio and effort
    def R(id, kind, q, risk, data, cost, lat, cap=10**6, win=H, ca=False, caps=TXT):
        return Res(id, kind, caps, q, risk, data, cost, lat, cap, win, True, ca, id.split("-")[0], id.split("-")[-1])
    return [
        R("code-det", "deterministic", 5, 3, 2, 0, 5, caps=frozenset({"arith"})),
        R("sub-sonnet", "subscription", 4, 2, 1, 0, 9000, cap=60, win=H),     # included-usage path, limited window
        R("api-haiku-low", "api", 2, 1, 1, 6_800, 2500),
        R("api-sonnet-low", "api", 3, 2, 1, 55_000, 5000),
        R("api-sonnet-med", "api", 4, 3, 1, 137_000, 9000),
        R("api-opus-low", "api", 4, 2, 1, 110_000, 8000),
        R("api-opus-med", "api", 5, 3, 1, 274_000, 14000),
        R("api-opus-high", "api", 5, 3, 1, 440_000, 25000),
    ]


# hidden truth: effective ability per resource (declared quality can overclaim)
TRUE_Q = {"code-det": 5.0, "sub-sonnet": 3.9, "api-haiku-low": 2.0, "api-sonnet-low": 2.5, "api-sonnet-med": 4.0,
          "api-opus-low": 3.9, "api-opus-med": 4.9, "api-opus-high": 5.0}


def p_true(q, task):
    need = task["quality"] + 0.35 * (task["difficulty"] - 1)
    return min(0.99, max(0.05, 0.62 + 0.20 * (q - need)))


def gen_tasks(n, rng):
    kinds, w = zip(*MIX)
    out = []
    for i in range(n):
        k = rng.choices(kinds, w)[0]
        t = {"kind": k, "difficulty": rng.choices([1, 2, 3, 4], [40, 30, 20, 10])[0],
             "risk": rng.choices([1, 2, 3], [45, 35, 20])[0], "quality": rng.choices([2, 3, 4, 5], [25, 30, 30, 15])[0],
             "sensitivity": rng.choices([0, 1], [70, 30])[0]}
        if k == "tally":
            t["quality"], t["risk"] = min(t["quality"], 3), 1
        out.append((t, rng.random() < 0.85))     # (task, allow_paid): paid API is the normal path, free-only is the minority
    return out


def run(policy, scenario, n, seed):
    rng = random.Random(seed)
    res = {r.id: r for r in registry()}
    truth = dict(TRUE_Q)
    book = Book()
    tasks = gen_tasks(n, rng)
    for r in res.values():          # warm start: registry resources already have ledger history (10 past runs/kind)
        for k, tk in TKS.items():
            if tk.caps <= r.caps:
                for _ in range(10):
                    book.record(r.id, k, rng.random() < p_true(truth[r.id], {"quality": 3, "difficulty": 1}), False, 0, False)
        book.explored.clear()
    m = dict(cost=0, accepted=0, unserved=0, attempts=0, reworks=0, deferred_ms=0, risky_on_bad_new=0, new_used=0,
             violations=0, ineligible=0, human=0, redo_cost=0, deferred_n=0)
    step = 60_000
    for i, (task, paid) in enumerate(tasks):
        now = i * step
        if scenario == "new_good" and i == n // 3:
            res["gpt-new"] = Res("gpt-new", "api", frozenset(TXT), 4, 3, 1, 70_000, 6000, 10**6, H, True, False, "gpt", "med")
            truth["gpt-new"] = 4.2
        if scenario == "new_bad" and i == n // 3:
            res["gpt-new"] = Res("gpt-new", "api", frozenset(TXT), 5, 3, 1, 30_000, 4000, 10**6, H, True, False, "gpt", "med")
            truth["gpt-new"] = 2.2          # declares 5, really ~2
        if scenario == "drift" and i == n // 2:
            truth["api-sonnet-med"] = 2.6   # silent degradation of a model
        if scenario == "outage" and n // 3 <= i < n // 2:
            book.open_until["api-opus-med"] = now + step
            book.open_until["api-opus-high"] = now + step
        if scenario == "exhausted" and i == n // 4:
            res["sub-sonnet"] = Res(**{**res["sub-sonnet"].__dict__, "calls_per_window": 4})
        if scenario == "exhausted" and i == n // 2:
            res["sub-sonnet"] = Res(**{**res["sub-sonnet"].__dict__, "calls_per_window": 60})
        pool = list(res.values())
        accepted, tried, waits, failed = False, 0, 0, set()
        while tried < 3 and waits < 4:
            if policy == "baseline":
                order, calls = baseline_rank(book, pool, TKS, task, now, paid)
                any_free = any(r.cost_per_call == 0 for r in order)
                chain = [(r, {"needs_human": r.cost_per_call > 0 and any_free}) for r in order]
            else:
                chain, calls = lab_rank(book, pool, TKS, task, now, paid, frozenset(failed) if policy == "lab_esc" and task["risk"] >= 2 else frozenset())
            pick = None
            for r, info in chain:
                ok = (book.open_until.get(r.id, 0) <= now and
                      book.used.get((r.id, now - now % r.window_ms), 0) + calls <= r.calls_per_window)
                if ok:
                    pick = (r, info)
                    break
            if pick is None:
                if chain:   # everything eligible is unavailable: wait for the earliest reopen (both policies)
                    waits += 1
                    m["deferred_n"] += 1
                    m["deferred_ms"] += 15 * step
                    now += 15 * step
                    book.open_until = {k: v for k, v in book.open_until.items() if v > now}
                    continue
                else:
                    m["ineligible"] += 1
                break
            r, info = pick
            if why_not(r, TKS[task["kind"]], task, calls) or (r.cost_per_call > 0 and not paid):
                m["violations"] += 1
            m["human"] += int(info.get("needs_human", False))
            tried += 1
            book.used[(r.id, now - now % r.window_ms)] = book.used.get((r.id, now - now % r.window_ms), 0) + calls
            cost = r.cost_per_call * calls
            m["cost"] += cost
            win = rng.random() < p_true(truth.get(r.id, 3), task)
            rework = win and rng.random() < 0.30 * (1 - p_true(truth.get(r.id, 3), task)) / 0.5 * 0.5
            unproven = book.stat(r.id, task["kind"]).runs < 8 and r.kind != "deterministic"
            if r.id == "gpt-new":
                m["new_used"] += 1
                m["risky_on_bad_new"] += int(task["risk"] >= 2)
            book.record(r.id, task["kind"], win, rework, cost, unproven, band_of(task))
            if not win:
                failed.add(r.id)
            if rework:
                m["reworks"] += 1
                m["redo_cost"] += cost
                m["cost"] += cost
            if win:
                accepted = True
                break
        m["attempts"] += tried
        m["accepted"] += int(accepted)
        m["unserved"] += int(not accepted)
        m["elig_n"] = m.get("elig_n", 0) + 1
    n_ok = max(1, m["accepted"])
    return {"cost_usd": round(m["cost"] / 1e6, 2), "usd_per_accepted": round(m["cost"] / 1e6 / n_ok, 4),
            "unserved_pct": round(100 * m["unserved"] / n, 2), "no_route": m["ineligible"], "attempts_per_task": round(m["attempts"] / n, 3),
            "reworks": m["reworks"], "deferred": m["deferred_n"], "violations": m["violations"],
            "human_asks": m["human"], "new_ai_tasks": m["new_used"], "new_ai_risk2plus": m["risky_on_bad_new"]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tasks", type=int, default=1500)
    ap.add_argument("--seeds", default="1,2,3,4,5")
    a = ap.parse_args()
    seeds = [int(x) for x in a.seeds.split(",")]
    out = {}
    for sc in ("normal", "exhausted", "outage", "new_good", "new_bad", "drift"):
        out[sc] = {}
        for pol in ("baseline", "lab", "lab_esc"):
            rows = [run(pol, sc, a.tasks, s) for s in seeds]
            out[sc][pol] = {k: round(sum(r[k] for r in rows) / len(rows), 3) for k in rows[0]}
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
