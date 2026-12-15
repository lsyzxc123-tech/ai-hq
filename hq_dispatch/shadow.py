"""flow/v1 ④ shadow column: what router_lab would have chosen for a job the engine Router already routed.
Read-only on the Router (SELECTs only); returns data, never changes a route, never submits anything."""
import json

from hq_core import router_lab as L


def resources_from_router(q):
    """Router `resources` rows -> router_lab.Res (same fields, effort/model kept as data)."""
    out = []
    for r in q.db.execute("SELECT * FROM resources ORDER BY id").fetchall():
        out.append(L.Res(r["id"], r["kind"], frozenset(json.loads(r["capabilities"])), r["quality"], r["max_risk"],
                         r["data_max"], r["cost_per_call"], 1000, r["calls_per_window"], r["window_ms"],
                         bool(r["approved"]), bool(r["needs_approval"]), r["model"], ""))
    return out


def task_kinds_from_router(q):
    return {k["kind"]: L.TaskKind(k["kind"], frozenset(json.loads(k["capabilities"])), bool(k["deterministic_ok"]),
                                  k["base_calls"])
            for k in q.db.execute("SELECT * FROM task_kinds").fetchall()}


def book_from_router(q):
    """Warm start from the engine's own outcome statistics (Router.evaluate) and current window usage."""
    book = L.Book()
    for row in q.evaluate():
        runs, pm = row["runs"], row["success_pm"] or 0
        wins = runs * pm // 1000
        for i in range(runs):
            L.Book.record(book, row["resource"], row["kind"], i < wins, False, 0, False, "easy")
    book.explored.clear()
    for u in q.db.execute("SELECT resource,window_start,calls FROM resource_usage").fetchall():
        book.used[(u["resource"], u["window_start"])] = u["calls"]
    for h in q.db.execute("SELECT resource,open_until FROM resource_health").fetchall():
        book.open_until[h["resource"]] = h["open_until"]
    return book


def shadow(q, task, now, allow_paid=False, router_resource=None):
    """task = the five router task fields. Returns the shadow column for the flow report."""
    chain, _ = L.lab_rank(book_from_router(q), resources_from_router(q), task_kinds_from_router(q), task, now, allow_paid)
    lab = chain[0][0].id if chain else None
    return {"lab": lab, "router": router_resource, "diverges": lab != router_resource,
            "chain": [c[0].id for c in chain][:4], "needs_human": bool(chain and chain[0][1]["needs_human"]),
            "authority": "none"}
