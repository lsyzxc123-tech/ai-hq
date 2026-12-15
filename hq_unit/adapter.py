"""Unit adapter: the one common way an affiliate receives HQ work and answers (2026-12-15, isolated, not connected).

The project keeps its own code (a handler per task kind). HQ supplies everything common here: contract checks,
identity, state/freeze/permission gates, idempotent replay, cost accounting (unknown stays unknown), secret
screening, failure containment and the hq.report.v1 status line. The adapter is defense in depth only: approvals,
budgets and links are decided and verified by HQ (hq_core Hub); the adapter never grants anything, it only refuses
more. It makes no network call and never reads another unit's data.

Gate order in execute(): contract -> unit -> active -> link -> kind -> forbidden mode -> freeze -> approval ->
budget -> replay -> run -> output checks.
"""
from dataclasses import dataclass, field
from typing import Callable

from hq_core.connect import unit_key

from . import contract as C

MODES = ("read", "write", "spend", "trade", "monetize")
ALWAYS_FORBIDDEN = ("trade", "monetize")  # real trades and revenue work: banned until HQ lifts it (rules/approval.md)
NEEDS_APPROVAL = ("write", "spend")


@dataclass(frozen=True)
class Handler:
    mode: str
    fn: Callable
    est_cost_micro: int = 0  # worst case the handler may spend (micro-USD); 0 = no paid call

    def __post_init__(self):
        if self.mode not in MODES:
            raise ValueError("unknown mode")


@dataclass(frozen=True)
class Profile:
    unit: str                      # queue unit name (unit_key of the registry id)
    status: str = "active"         # registry status
    monthly_micro: int | None = None
    frozen: str | None = None      # reason text while an evaluation freeze is on (read-only unit)
    capabilities: tuple = ()
    timeout_ms: int = 60_000


@dataclass
class UnitAdapter:
    profile: Profile
    handlers: dict
    clock: Callable
    link: Callable = lambda: "connected"   # HQ link state of this unit (Hub.links().get(unit)); default for tests
    spent_micro: int = 0                 # this month, as the adapter saw it
    _seen: dict = field(default_factory=dict)
    _running: set = field(default_factory=set)
    results: list = field(default_factory=list)

    def __post_init__(self):
        for kind, h in self.handlers.items():
            C.identifier(kind)
            if not isinstance(h, Handler):
                raise TypeError("handler must be a Handler")

    # ---------- result builders ----------
    def _result(self, task, tdigest, status, reason, summary="", cost=None, evidence=()):
        body = {"contract": C.RESULT, "task_id": task["task_id"], "order_id": task.get("order_id"),
                "flow_task": task.get("flow_task"), "authority": "none", "task_digest": tdigest, "unit": self.profile.unit,
                "run_id": "r" + tdigest[:24], "at": self.clock(), "status": status, "reason": reason,
                "summary": summary[:C.MAX_TEXT], "cost_micro": cost, "evidence": list(evidence)}
        return body

    def _refuse(self, task, tdigest, reason, summary):
        return self._result(task, tdigest, "refused", reason, summary, cost=0)  # nothing ran, so 0 is a fact here

    # ---------- main entry ----------
    def execute(self, task):
        """Never raises. Returns a valid hq.result.v1 body (a replay returns the stored one, nothing runs twice)."""
        errors = C.validate_task(task)
        if errors:
            # no usable task_id may exist; build a result only when it is identifiable
            safe = {"task_id": task.get("task_id") if isinstance(task, dict) and _ident(task.get("task_id")) else "invalid"}
            return self._store(safe, self._result(safe, C.digest(task) if _jsonable(task) else "0" * 64, "refused",
                                                  "contract", "; ".join(errors)[:C.MAX_TEXT], cost=0), replay_key=None)
        tdigest = C.task_digest(task)
        prev = self._seen.get(task["task_id"])
        if prev is not None:
            if prev[0] == tdigest:
                return prev[1]  # replay: same answer, no second effect
            return self._refuse(task, tdigest, "task_id_reused", "task_id already used with a different task")
        if task["task_id"] in self._running:
            return self._refuse(task, tdigest, "in_progress", "task is running")
        verdict = self._gate(task)
        if verdict is not None:
            reason, text = verdict
            return self._store(task, self._refuse(task, tdigest, reason, text), replay_key=tdigest)
        h = self.handlers[task["kind"]]
        self._running.add(task["task_id"])
        started = self.clock()
        try:
            out = h.fn(dict(task["params"]))
            res = self._finish(task, tdigest, h, out, started)
        except Exception as error:  # a project bug must not take the adapter down; the message may hold secrets
            res = self._result(task, tdigest, "failed", "handler_error", type(error).__name__, cost=None)
        finally:
            self._running.discard(task["task_id"])
        if res["cost_micro"] is None:
            self.spent_micro += h.est_cost_micro  # unknown cost counts at its worst case, never as 0
        else:
            self.spent_micro += res["cost_micro"]
        return self._store(task, res, replay_key=tdigest)

    def _store(self, task, res, replay_key):
        assert not C.validate_result(res), C.validate_result(res)
        if replay_key is not None:
            self._seen[task["task_id"]] = (replay_key, res)
        self.results.append(res)
        return res

    def _gate(self, task):
        p = self.profile
        if task["unit"] != p.unit:
            return "wrong_unit", "task is for another unit"
        if p.status != "active":
            return "unit_not_active", "registry status is " + str(p.status)[:60]
        if self.link() != "connected":
            return "unit_not_linked", "link is %s" % self.link()
        h = self.handlers.get(task["kind"])
        if h is None:
            return "unsupported_kind", "no handler for this kind"
        if h.mode in ALWAYS_FORBIDDEN:
            return "forbidden", h.mode + " is banned for every unit"
        if p.frozen and h.mode != "read":
            return "frozen", "evaluation freeze: read only"
        if h.mode in NEEDS_APPROVAL and task["approval"] is None:
            return "needs_approval", h.mode + " needs an approval id"
        if h.est_cost_micro > task["max_cost_micro"]:
            return "over_budget", "handler worst case exceeds max_cost_micro"
        if h.est_cost_micro > 0 and p.monthly_micro is not None and self.spent_micro + h.est_cost_micro > p.monthly_micro:
            return "over_budget", "unit monthly limit"
        return None

    def _finish(self, task, tdigest, h, out, started):
        if not isinstance(out, dict) or set(out) - {"summary", "cost_micro", "evidence"}:
            return self._result(task, tdigest, "failed", "handler_error", "handler returned an invalid shape", cost=None)
        summary = out.get("summary", "")
        cost = out.get("cost_micro") if "cost_micro" in out else (0 if h.est_cost_micro == 0 else None)
        evidence = out.get("evidence", [])
        if not isinstance(summary, str) or not summary.isprintable() or len(summary) > C.MAX_TEXT or \
                not C._cost(cost) or not isinstance(evidence, list):
            return self._result(task, tdigest, "failed", "handler_error", "handler output not valid", cost=None)
        if C.has_secret(out):
            return self._result(task, tdigest, "failed", "secret_in_output", "output held a token-shaped string", cost=cost)
        res = self._result(task, tdigest, "done", "ok", summary, cost, evidence)
        if C.validate_result(res):
            return self._result(task, tdigest, "failed", "handler_error", "handler output not valid", cost=cost)
        if cost is not None and cost > task["max_cost_micro"]:
            return self._result(task, tdigest, "failed", "cost_exceeded", "actual cost above max_cost_micro", cost=cost)
        if self.clock() - started > self.profile.timeout_ms:
            return self._result(task, tdigest, "failed", "timeout", "ran past the unit time limit", cost=cost)
        return res

    # ---------- status line (hq.report.v1) ----------
    def report(self, run_id, todo="", blocked="없음"):
        """Status for the Hub from what this adapter did. Cost: null as soon as any run cost is unknown."""
        rs = self.results
        if not rs:
            done = "작업 없음"
        else:
            ok = sum(r["status"] == "done" for r in rs)
            done = "처리 %d건 중 성공 %d" % (len(rs), ok)
        costs = [r["cost_micro"] for r in rs if r["status"] != "refused"]
        total = None if any(c is None for c in costs) else sum(costs) / 1_000_000
        bad = [r for r in rs if r["status"] == "failed"]
        state = "막힘" if bad and rs[-1]["status"] == "failed" else "정상"
        ev = []
        for r in rs:
            for e in r["evidence"]:
                if e not in ev:
                    ev.append(e)
        body = {"contract": C.REPORT_CONTRACT, "unit": self.profile.unit, "run_id": run_id, "at": self.clock(),
                "state": state, "done": done[:C.MAX_TEXT], "todo": todo[:C.MAX_TEXT],
                "blocked": (blocked if state == "정상" else "최근 실패 " + bad[-1]["reason"])[:C.MAX_TEXT],
                "cost_usd": total, "evidence": ev[-C.MAX_EVIDENCE:]}
        assert not C.validate_report(body), C.validate_report(body)
        return body


def _ident(v):
    try:
        C.identifier(v)
        return True
    except (ValueError, TypeError):
        return False


def _jsonable(v):
    try:
        C.canonical(v)
        return True
    except (TypeError, ValueError):
        return False


def adapter_for(registry_unit, handlers, clock, *, frozen=None, link=lambda: "connected"):
    """Build an adapter from a registry row (units.yaml): identity, status, capabilities and budget come from the
    registry, never from project code."""
    b = (registry_unit.get("budget") or {}).get("monthly_usd")
    b = None if b is None else round(b * 1_000_000)
    prof = Profile(unit=unit_key(registry_unit["id"]), status=registry_unit.get("status", "idea"), monthly_micro=b,
                   frozen=frozen, capabilities=tuple(registry_unit.get("capabilities") or ()))
    return UnitAdapter(prof, handlers, clock, link)
