"""Mapping between flow/v1 (docs/INTEGRATION_CONTRACT.md, stage 3 and 5) and the unit contracts. Pure functions,
no import of hq_flow (that package belongs to the integration thread); only the written table is followed.

- stage 3: idempotency key `flow-{order}-{task}-{digest12}` (final form, integration thread 12-15) = task_id.
- stage 5: adapter result -> result body `{job, task, resource, status ok|fail, summary, evidence, cost, calls}`.
"""
import re

from . import contract as C

FLOW_SCHEMA = "flow/v1"


def _clean(text, limit):
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(text))[:limit]


def flow_key(order_id, task, definition):
    """Engine submit key, final form from the integration thread (hq_flow.adapters.idem_key): `flow-{order}-{task}-{digest12}`.
    ':' is not in the engine identifier alphabet. order is cut to 20 chars, task to 16; digest12 = sha256 of the canonical
    {kind, unit, actions, writes, text, grade}. Same rule re-stated here so hq_unit has no import of hq_flow (that
    package is the integration thread's); switch to the import once #329 is merged."""
    d = {k: definition.get(k) for k in ("kind", "unit", "actions", "writes", "text", "grade")}
    return "flow-%s-%s-%s" % (_clean(order_id, 20), _clean(task, 16), C.digest(d)[:12])


def task_from_flow(order_id, task, definition, unit, kind, at, *, max_cost_micro, approval=None, params=None,
                   schema=FLOW_SCHEMA):
    """flow task -> hq.task.v1. Unknown flow schema = refused (fail closed); UNKNOWN cost = refused.
    task_id IS the flow key, so the engine key and the adapter replay key are one."""
    if schema != FLOW_SCHEMA:
        raise ValueError("unknown flow schema")
    if max_cost_micro is None:
        raise ValueError("UNKNOWN cost is not 0: refuse to dispatch")
    return C.make_task(flow_key(order_id, task, definition), unit, kind, at, max_cost_micro=max_cost_micro,
                       approval=approval, params=params, order_id=_clean(order_id, 20), flow_task=_clean(task, 16))


def to_flow_result(result, job, resource, calls=0):
    """hq.result.v1 -> flow stage-5 result body. ok only for done; the reason code rides in the summary head."""
    ok = result["status"] == "done"
    text = result["summary"] if ok else ("%s: %s" % (result["reason"], result["summary"]))[:C.MAX_TEXT]
    return {"job": job, "task": result["flow_task"], "resource": resource, "status": "ok" if ok else "fail",
            "summary": text, "evidence": list(result["evidence"]), "cost": result["cost_micro"], "calls": calls}
