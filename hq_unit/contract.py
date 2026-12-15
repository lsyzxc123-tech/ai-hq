"""Wire contracts between HQ and an affiliate unit (2026-12-15, isolated, not connected).

hq.task.v1   HQ -> unit   one unit of work
hq.result.v1 unit -> HQ   what happened to that task (one result per task_id, replay-safe)
hq.report.v1 unit -> HQ   periodic status, unchanged: hq_core.connect.validate_report (the Hub already accepts it)

Result rules (same spirit as hq.report.v1): exact keys, bounded printable text, cost null = unknown (never 0).
"""
import hashlib
import json
import re

from hq_core.connect import CONTRACT as REPORT_CONTRACT, EVIDENCE_RE, MAX_EVIDENCE, MAX_TEXT, validate_report  # noqa: F401
from hq_core.queue import identifier

TASK = "hq.task.v1"
RESULT = "hq.result.v1"
TASK_KEYS = {"contract", "task_id", "order_id", "flow_task", "unit", "kind", "at", "max_cost_micro", "approval", "params"}
RESULT_KEYS = {"contract", "task_id", "order_id", "flow_task", "task_digest", "unit", "run_id", "at", "status", "reason",
               "summary", "cost_micro", "evidence", "authority"}
STATUSES = ("done", "failed", "refused", "deferred")
# Every refusal/failure carries one of these codes, so HQ can count causes without reading free text.
REASONS = ("ok", "contract", "wrong_unit", "unit_not_active", "unit_not_linked", "unsupported_kind", "frozen",
           "forbidden", "over_budget", "needs_approval", "task_id_reused", "in_progress", "handler_error",
           "cost_exceeded", "timeout", "secret_in_output")
MAX_PARAMS_BYTES = 2048
MAX_DEPTH = 3
MAX_AT = 2 ** 53
SECRET_RE = re.compile(r"(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{20,}|"
                       r"AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----|xox[abprs]-[A-Za-z0-9-]{10,})")


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(obj):
    return hashlib.sha256(canonical(obj).encode()).hexdigest()


def task_digest(task):
    """Replay identity of a task: everything except `at` (a retry of the same work later is the same task)."""
    return digest({k: v for k, v in task.items() if k != "at"})


try:  # one detector for the whole HQ: the long-memory module (#315) also catches context-free 40/64-hex blobs
    from hq_core.memory_index import sensitive_kinds as _kinds
except ImportError:  # until #315 is merged: token-shaped strings only (the 6 patterns above)
    _kinds = None
_SECRET_KINDS = {"token", "hex_blob", "secret"}


def has_secret(value):
    """True when a secret-shaped string is anywhere in value (names/params/outputs are data, never carried).
    A git SHA written without a 'sha/commit/#PR' word before it is also refused (fail closed, same rule as memory)."""
    text = canonical(value)
    if SECRET_RE.search(text):
        return True
    return _kinds is not None and bool(_SECRET_KINDS & set(_kinds(text)))


def _plain(value, depth=0):
    if depth > MAX_DEPTH:
        return False
    if value is None or type(value) in (bool, int, str):
        return type(value) is not int or abs(value) < 2 ** 53
    if type(value) is float:
        return value == value and abs(value) < 1e15
    if type(value) is list:
        return all(_plain(v, depth + 1) for v in value)
    if type(value) is dict:
        return all(isinstance(k, str) and k.isprintable() and _plain(v, depth + 1) for k, v in value.items())
    return False


MAX_MICRO = 10 ** 12  # 1,000,000 USD; flow/v1 money = integer micro-USD, None = UNKNOWN (never 0)


def _cost(value):
    return value is None or (type(value) is int and 0 <= value <= MAX_MICRO)


def _opt_id(value):
    if value is None:
        return True
    try:
        identifier(value)
        return True
    except (ValueError, TypeError):
        return False


def validate_task(body):
    """Errors in a task (empty list = valid)."""
    if not isinstance(body, dict):
        return ["task must be an object"]
    if set(body) != TASK_KEYS:
        return ["keys: missing %s unknown %s" % (sorted(TASK_KEYS - set(body)), sorted(set(body) - TASK_KEYS))]
    errors = []
    if body["contract"] != TASK:
        errors.append("contract must be " + TASK)
    for key in ("task_id", "unit", "kind"):
        try:
            identifier(body[key])
        except (ValueError, TypeError):
            errors.append("invalid " + key)
    if type(body["at"]) is not int or not 0 <= body["at"] < MAX_AT:
        errors.append("at must be a non-negative integer (ms)")
    if type(body["max_cost_micro"]) is not int or not 0 <= body["max_cost_micro"] <= MAX_MICRO:
        errors.append("max_cost_micro must be an integer >= 0 (0 = no paid call allowed)")
    for key in ("order_id", "flow_task"):
        if not _opt_id(body[key]):
            errors.append("invalid " + key)
    if body["approval"] is not None:
        try:
            identifier(body["approval"])
        except (ValueError, TypeError):
            errors.append("invalid approval")
    p = body["params"]
    if not isinstance(p, dict) or not _plain(p) or len(canonical(p).encode()) > MAX_PARAMS_BYTES:
        errors.append("params must be a small plain JSON object")
    elif has_secret(p):
        errors.append("params contain a token-shaped string")
    return errors


def validate_result(body):
    if not isinstance(body, dict):
        return ["result must be an object"]
    if set(body) != RESULT_KEYS:
        return ["keys: missing %s unknown %s" % (sorted(RESULT_KEYS - set(body)), sorted(set(body) - RESULT_KEYS))]
    errors = []
    if body["contract"] != RESULT:
        errors.append("contract must be " + RESULT)
    for key in ("task_id", "unit", "run_id"):
        try:
            identifier(body[key])
        except (ValueError, TypeError):
            errors.append("invalid " + key)
    if not (isinstance(body["task_digest"], str) and re.fullmatch(r"[0-9a-f]{64}", body["task_digest"])):
        errors.append("invalid task_digest")
    if type(body["at"]) is not int or not 0 <= body["at"] < MAX_AT:
        errors.append("at must be a non-negative integer (ms)")
    if body["status"] not in STATUSES:
        errors.append("invalid status")
    if body["reason"] not in REASONS:
        errors.append("invalid reason")
    if body["status"] == "done" and body["reason"] != "ok":
        errors.append("done needs reason ok")
    if body["status"] != "done" and body["reason"] == "ok":
        errors.append("reason ok only with done")
    s = body["summary"]
    if not isinstance(s, str) or len(s) > MAX_TEXT or not s.isprintable():
        errors.append("summary must be printable text up to %d characters" % MAX_TEXT)
    elif has_secret(s):
        errors.append("summary contains a token-shaped string")
    if not _cost(body["cost_micro"]):
        errors.append("cost_micro must be null (unknown) or an integer >= 0")
    for key in ("order_id", "flow_task"):
        if not _opt_id(body[key]):
            errors.append("invalid " + key)
    if body["authority"] != "none":
        errors.append("a result carries no authority")
    ev = body["evidence"]
    if (not isinstance(ev, list) or len(ev) > MAX_EVIDENCE
            or not all(isinstance(x, str) and EVIDENCE_RE.fullmatch(x) for x in ev)):
        errors.append("evidence must be up to %d 'repo#number' strings" % MAX_EVIDENCE)
    return errors


def make_task(task_id, unit, kind, at, *, max_cost_micro=0, approval=None, params=None, order_id=None, flow_task=None):
    return {"contract": TASK, "task_id": task_id, "order_id": order_id, "flow_task": flow_task, "unit": unit,
            "kind": kind, "at": at, "max_cost_micro": max_cost_micro, "approval": approval, "params": params or {}}
