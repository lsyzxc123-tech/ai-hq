"""Read-only `status` handler per unit + a fleet that polls every active unit through its adapter (isolated).

The handler does not open any repository: it reads the unit's latest one-line status from a source the caller
passes in (`lines_of(unit_id) -> [str]`; in production that is the inbox status log HQ already reads, here a
synthetic dict). So a frozen repository is never written and never even read by this module.
"""
from hq_core.connect import unit_key

from . import contract as C
from .adapter import Handler, adapter_for
from .legacy import line_to_report

KIND = "status"


def status_handler(unit_id, repo, lines_of, clock):
    """Latest valid line of this unit -> {summary, evidence}. No valid line = a failure the fleet reports as stale."""
    def run(params):
        for line in reversed(list(lines_of(unit_id))):
            r = line_to_report(line, repo, clock())
            if r is not None and r["unit"] == unit_key(unit_id):
                return {"summary": ("상태 %s · 한 일 %s" % (r["state"], r["done"]))[:C.MAX_TEXT],
                        "evidence": r["evidence"]}
        raise LookupError("no valid status line")
    return Handler("read", run)


def fleet(reg_units, lines_of, clock, *, frozen=None, link=lambda uid: "connected"):
    """{registry id: adapter} for every unit except hq, each with only the read-only status handler."""
    out = {}
    for u in reg_units:
        if u["id"] == "hq":
            continue
        repos = [r["name"] for r in (u.get("repos") or []) if r.get("kind") == "핵심"] or \
                [r["name"] for r in (u.get("repos") or [])]
        repo = repos[0] if repos else "ai-hq"
        out[u["id"]] = adapter_for(u, {KIND: status_handler(u["id"], repo, lines_of, clock)}, clock,
                                   frozen=(frozen or {}).get(u["id"]), link=lambda uid=u["id"]: link(uid))
    return out


def poll(adapters, now_ms):
    """One status task per unit -> {registry id: result}. Idempotent per (unit, now bucket of 5 minutes)."""
    bucket = now_ms // 300_000
    res = {}
    for uid, a in adapters.items():
        res[uid] = a.execute(C.make_task("probe-%d" % bucket, a.profile.unit, KIND, now_ms,
                                         order_id="poll-%d" % bucket, flow_task="status"))
    return res
