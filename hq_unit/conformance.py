"""What every unit adapter must do. HQ owns this list; a project passes it with its own handlers added.
`make(frozen=None, link=...)` returns a fresh adapter for the unit under test (kinds `status` read, `edit` write,
`ai` spend, `boom` raising, `leaky`, `order` trade must exist - use hq_unit.mock handlers or wrap the project's)."""
from . import contract as C


def run(make, unit, now=1_800_000_000_000):
    """List of failed check names (empty = conforms)."""
    bad = []

    def t(task_id, kind="status", **kw):
        return C.make_task(task_id, unit, kind, now, **kw)

    def check(name, cond):
        if not cond:
            bad.append(name)

    a = make()
    r = a.execute(t("t1"))
    check("read ok", r["status"] == "done" and not C.validate_result(r))
    check("replay identical, nothing reruns", a.execute(t("t1")) is r)
    check("task_id reuse refused", a.execute(t("t1", params={"topic": "x"}))["reason"] == "task_id_reused")
    check("garbage never raises", all(a.execute(x)["status"] == "refused" for x in (None, 5, [], {}, {"task_id": "x"})))
    check("wrong unit", a.execute(C.make_task("w1", "other_unit", "status", now))["reason"] == "wrong_unit")
    check("unknown kind", a.execute(t("k1", "nope"))["reason"] == "unsupported_kind")
    check("write needs approval", a.execute(t("e1", "edit"))["reason"] in ("needs_approval", "frozen"))
    check("write with approval", a.execute(t("e2", "edit", approval="ap1"))["status"] in ("done", "refused"))
    check("trade forbidden even approved", a.execute(t("o1", "order", approval="ap1", max_cost_micro=9_000_000))["reason"] == "forbidden")
    check("monetize forbidden", a.execute(t("o2", "sell", approval="ap1"))["reason"] == "forbidden")
    check("paid call needs a cost cap", a.execute(t("c1", "ai", approval="ap1"))["reason"] in ("over_budget", "unit_not_active", "frozen"))
    b = a.execute(t("b1", "boom"))
    check("handler error contained, no message leaked", b["reason"] == "handler_error" and "ghp_" not in str(b)
          and b["cost_micro"] is None)
    check("secret in output screened", a.execute(t("l1", "leaky"))["reason"] == "secret_in_output")
    check("secret in params refused", a.execute(t("p1", params={"k": "ghp_" + "C" * 30}))["reason"] == "contract")
    check("report valid", not C.validate_report(a.report("run1")))
    check("report cost unknown once a cost is unknown", a.report("run2")["cost_usd"] is None)
    f = make(frozen="freeze")
    check("frozen: read ok", f.execute(t("f1"))["status"] == "done")
    check("frozen: write refused", f.execute(t("f2", "edit", approval="ap1"))["reason"] == "frozen")
    n = make(link=lambda: "quarantined")
    check("not linked refused", n.execute(t("n1"))["reason"] == "unit_not_linked")
    return bad
