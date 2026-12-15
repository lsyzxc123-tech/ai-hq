"""Mapping between flow/v1 (docs/INTEGRATION_CONTRACT.md, stage 3 and 5) and the unit contracts. Pure functions,
no import of hq_flow (that package belongs to the integration thread); only the written table is followed.

- stage 3: idempotency key `flow:{order_id}:{task}:{digest12}` -> task_id (the adapter's identifier alphabet has no ':').
- stage 5: adapter result -> result body `{job, task, resource, status ok|fail, summary, evidence, cost, calls}`.
"""
import hashlib

from . import contract as C

FLOW_SCHEMA = "flow/v1"


def flow_key(order_id, task, definition):
    """The engine submit key from the contract: digest12 = sha256 of the canonical task definition."""
    C.identifier(order_id)
    C.identifier(task)
    return "flow:%s:%s:%s" % (order_id, task, C.digest(definition)[:12])


def task_from_flow(order_id, task, definition, unit, kind, at, *, max_cost_micro, approval=None, params=None,
                   schema=FLOW_SCHEMA):
    """flow task -> hq.task.v1. Unknown flow schema = refused (fail closed); UNKNOWN cost (None) = refused."""
    if schema != FLOW_SCHEMA:
        raise ValueError("unknown flow schema")
    if max_cost_micro is None:
        raise ValueError("UNKNOWN cost is not 0: refuse to dispatch")
    key = flow_key(order_id, task, definition)
    tid = "f" + hashlib.sha256(key.encode()).hexdigest()[:40]
    return C.make_task(tid, unit, kind, at, max_cost_micro=max_cost_micro, approval=approval, params=params,
                       order_id=order_id, flow_task=task)


def to_flow_result(result, job, resource, calls=0):
    """hq.result.v1 -> flow stage-5 result body. ok only for done; the reason code rides in the summary head."""
    ok = result["status"] == "done"
    text = result["summary"] if ok else ("%s: %s" % (result["reason"], result["summary"]))[:C.MAX_TEXT]
    return {"job": job, "task": result["flow_task"], "resource": resource, "status": "ok" if ok else "fail",
            "summary": text, "evidence": list(result["evidence"]), "cost": result["cost_micro"], "calls": calls}
