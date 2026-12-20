"""Phase 3 model router for the synthetic executor (Claude, 2026-12-06).

A Router is a Phase 2 Controller that, for each request, picks the execution resource (deterministic
code, a subscription model path or a metered API model) that fits the task, and binds that choice into
the job's authorization. Everything is decided in SQLite transactions, with a recorded reason.

- Resources (`resources`) and task kinds (`task_kinds`) are registered only by signed HQ operations.
  A resource that is not approved is never selected or run. Model names are data, not code, so a new
  model is one registry row (future models stay possible without code changes).
- A task declares kind, difficulty (1-5), risk (1-3), required quality (1-5) and data sensitivity
  (0 public, 1 internal, 2 secret). HQ sets a sensitivity floor per (unit, action); with no floor the
  task is treated as secret (fail closed). A resource only receives data up to its `data_max`.
- Selection: eligible = approved, capabilities cover the kind, quality and risk high enough, data
  allowed. If the kind can run as deterministic code and such a resource is eligible, only those are
  considered (no model for work that needs no inference). Then: available first (circuit closed and
  window not exhausted), lowest expected cost (estimate / smoothed success rate), higher success rate,
  id. The whole candidate list with each exclusion reason is stored with the route.
- The route (resource, its version, calls, task) is part of the Phase 2 digest: switching the model
  after approval, or a changed resource row, invalidates the authorization. Rerouting is a signed act of
  the requester, limited to MAX_REROUTES, and is judged again by policy (and human approval if needed).
- Usage windows and a circuit breaker defer a job (its due time moves to when the resource is usable);
  deferral never consumes an attempt and never runs anything, and the queue's attempt budget still
  bounds real retries. Outcomes update per resource and kind statistics used for the next choice.
"""
import json
import os

from .policy import HQ_TOTAL, Controller, canonical, _period
from .queue import identifier

SENSITIVITY = {0: "public", 1: "internal", 2: "secret"}
FAILURES_TO_OPEN = 3       # consecutive failures that open a resource's circuit
COOLDOWN_MS = 60_000       # how long an open circuit stays open
PROBE_RECHECK_MS = 5_000   # half-open: how soon a deferred job looks again while the single probe runs
MAX_REROUTES = 3           # per job
TASK_KEYS = {"kind", "difficulty", "risk", "quality", "sensitivity"}


def _int_in(value, low, high):
    return type(value) is int and low <= value <= high


def check_task(task):
    if not isinstance(task, dict) or set(task) != TASK_KEYS:
        raise ValueError("task must have exactly kind, difficulty, risk, quality, sensitivity")
    identifier(task["kind"])
    if not (_int_in(task["difficulty"], 1, 5) and _int_in(task["risk"], 1, 3) and _int_in(task["quality"], 1, 5)
            and _int_in(task["sensitivity"], 0, 2)):
        raise ValueError("task fields out of range")
    return dict(task)


def _caps(values):
    if not isinstance(values, list) or not values:
        raise ValueError("capabilities must be a non-empty list")
    for value in values:
        identifier(value)
    return canonical(sorted(set(values)))


class Router(Controller):
    routed = True
    admin_ops = Controller.admin_ops + ("resource", "task_kind", "data_floor", "adopt", "bind")
    hq_only = Controller.hq_only + ("resource", "task_kind", "data_floor", "adopt", "bind")
    _pending_route = None
    _report_calls = None
    _claimer = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # The claiming worker as a value set by this object (never caller text), so claim() can leave out
        # work the worker is not bound to instead of spending its bounded candidate scan on it.
        self.db.create_function("hq_worker", 0, lambda: self._claimer)

    def claim(self, worker):
        self._claimer = worker
        try:
            return super().claim(worker)
        finally:
            self._claimer = None

    def _claim_filter(self):
        return super()._claim_filter() + """ AND (NOT EXISTS (SELECT 1 FROM routes r WHERE r.job=j.id)
            OR EXISTS (SELECT 1 FROM routes r JOIN worker_principals w ON w.session=hq_worker()
                JOIN principals p ON p.id=w.principal AND p.active=1 AND p.kind='service'
                JOIN bindings b ON b.principal=w.principal AND b.resource=r.resource WHERE r.job=j.id))"""

    # ---------- executors (Phase 4): a worker runs only the resources HQ bound it to ----------
    def register(self, label, capacity=1):
        raise PermissionError("a Router worker registers with register_worker (signed by its service principal)")

    def register_worker(self, principal, label, capacity, nonce, signature):
        """A service principal signs its own worker session; claims then need a binding to the route's resource."""
        identifier(principal), identifier(label)
        if type(capacity) is not int or not 1 <= capacity <= 64:
            raise ValueError("worker capacity must be 1 through 64")
        denial = session = None
        with self.transaction():
            now = self._now()
            try:
                self._verify(now, principal, "worker", {"label": label, "capacity": capacity}, nonce, signature,
                             kinds=("service",))
            except PermissionError as error:
                denial = str(error)
            if denial is None:
                session = os.urandom(16).hex()
                self.db.execute("INSERT INTO workers VALUES(?,?,?,?,'active')", (session, label, capacity, now))
                self.db.execute("INSERT INTO worker_principals VALUES(?,?)", (session, principal))
                self._audit(now, principal, "worker", None, "allow", {"label": label, "capacity": capacity})
        if denial:
            raise PermissionError(denial)
        return session

    def _op_bind(self, now, who, principal, resource, bound):
        identifier(principal), identifier(resource)
        if type(bound) is not bool:
            raise ValueError("invalid binding")
        p = self.db.execute("SELECT kind FROM principals WHERE id=?", (principal,)).fetchone()
        if p is None or p["kind"] != "service":
            raise ValueError("only service principals run resources")
        if bound:
            self.db.execute("INSERT OR IGNORE INTO bindings VALUES(?,?)", (principal, resource))
        else:
            self.db.execute("DELETE FROM bindings WHERE principal=? AND resource=?", (principal, resource))
        self._audit(now, who["id"], "bind", None, "allow", {"principal": principal, "resource": resource,
                                                            "bound": bound})

    def _executor_ok(self, worker, resource):
        return self.db.execute("""SELECT 1 FROM worker_principals w JOIN principals p ON p.id=w.principal
            JOIN bindings b ON b.principal=w.principal WHERE w.session=? AND p.active=1 AND p.kind='service'
            AND b.resource=?""", (worker, resource)).fetchone() is not None

    # ---------- signed HQ registry ----------
    def _op_resource(self, now, who, id, kind, provider, model, capabilities, quality, max_risk, data_max,
                     cost_per_call, window_ms, calls_per_window, needs_approval, approved):
        identifier(id), identifier(provider)
        if not isinstance(model, str) or not 0 < len(model) <= 128 or not model.isprintable():
            raise ValueError("invalid model name")
        if kind not in ("deterministic", "subscription", "api"):
            raise ValueError("invalid resource kind")
        caps = _caps(capabilities)
        if not (_int_in(quality, 1, 5) and _int_in(max_risk, 1, 3) and _int_in(data_max, 0, 2)
                and _int_in(cost_per_call, 0, 10**9) and _int_in(window_ms, 1, 31 * 86_400_000)
                and _int_in(calls_per_window, 1, 10**6) and type(needs_approval) is bool and type(approved) is bool):
            raise ValueError("invalid resource")
        old = self.db.execute("SELECT * FROM resources WHERE id=?", (id,)).fetchone()
        fields = (kind, provider, model, caps, quality, max_risk, data_max, cost_per_call, window_ms,
                  calls_per_window, int(needs_approval), int(approved))
        if old is not None and tuple(old)[1:13] == fields:
            return  # identical: no new version, so routed work is not sent back for a new decision
        version = 1 if old is None else old["version"] + 1
        self.db.execute("""INSERT INTO resources VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
            kind=excluded.kind,provider=excluded.provider,model=excluded.model,capabilities=excluded.capabilities,
            quality=excluded.quality,max_risk=excluded.max_risk,data_max=excluded.data_max,
            cost_per_call=excluded.cost_per_call,window_ms=excluded.window_ms,calls_per_window=excluded.calls_per_window,
            needs_approval=excluded.needs_approval,approved=excluded.approved,version=excluded.version""",
                        (id, kind, provider, model, caps, quality, max_risk, data_max, cost_per_call, window_ms,
                         calls_per_window, int(needs_approval), int(approved), version))
        self._audit(now, who["id"], "resource", None, "allow", {
            "id": id, "kind": kind, "provider": provider, "model": model, "capabilities": json.loads(caps),
            "quality": quality, "max_risk": max_risk, "data_max": data_max, "cost_per_call": cost_per_call,
            "window_ms": window_ms, "calls_per_window": calls_per_window, "needs_approval": needs_approval,
            "approved": approved, "version": version})

    def _op_task_kind(self, now, who, kind, capabilities, deterministic_ok, base_calls):
        identifier(kind)
        caps = _caps(capabilities)
        if type(deterministic_ok) is not bool or not _int_in(base_calls, 1, 100):
            raise ValueError("invalid task kind")
        old = self.db.execute("SELECT * FROM task_kinds WHERE kind=?", (kind,)).fetchone()
        if old is not None and (old["capabilities"], old["deterministic_ok"], old["base_calls"]) == (
                caps, int(deterministic_ok), base_calls):
            return  # identical: keep the version
        version = 1 if old is None else old["version"] + 1
        self.db.execute("""INSERT INTO task_kinds VALUES(?,?,?,?,?) ON CONFLICT(kind) DO UPDATE SET
            capabilities=excluded.capabilities,deterministic_ok=excluded.deterministic_ok,base_calls=excluded.base_calls,
            version=excluded.version""", (kind, caps, int(deterministic_ok), base_calls, version))
        self._audit(now, who["id"], "task_kind", None, "allow", {
            "kind": kind, "capabilities": json.loads(caps), "deterministic_ok": deterministic_ok,
            "base_calls": base_calls, "version": version})

    def _op_data_floor(self, now, who, unit, action, sensitivity, risk):
        identifier(unit), identifier(action)
        if not _int_in(sensitivity, 0, 2) or not _int_in(risk, 1, 3):
            raise ValueError("invalid floor")
        self.db.execute("""INSERT INTO data_floor VALUES(?,?,?,?) ON CONFLICT(unit,action) DO UPDATE
            SET sensitivity=excluded.sensitivity,risk=excluded.risk""", (unit, action, sensitivity, risk))
        self._audit(now, who["id"], "data_floor", None, "allow", {"unit": unit, "action": action,
                                                                  "sensitivity": sensitivity, "risk": risk})

    # ---------- selection ----------
    def _effective(self, unit, action, task):
        """Requester declarations can only be raised: HQ floors for data sensitivity and risk apply.
        With no floor row the task is secret and high risk (fail closed)."""
        floor = self.db.execute("SELECT sensitivity,risk FROM data_floor WHERE unit=? AND action=?",
                                (unit, action)).fetchone()
        task = dict(task)
        task["sensitivity"] = max(task["sensitivity"], 2 if floor is None else floor[0])
        task["risk"] = max(task["risk"], 3 if floor is None else floor[1])
        return task

    def _fits(self, res, task, calls=None):
        """Why `res` cannot take `task` now (None when it can). Used at selection, claim and renew."""
        kind = self.db.execute("SELECT * FROM task_kinds WHERE kind=?", (task["kind"],)).fetchone()
        if kind is None:
            return "unknown task kind"
        if not res["approved"]:
            return "not approved"
        if res["kind"] == "api" and res["cost_per_call"] == 0:
            return "cost unverified"  # a metered row with no price is never 'free' (BLOCKED_COST_UNVERIFIED)
        if not set(json.loads(kind["capabilities"])) <= set(json.loads(res["capabilities"])):
            return "missing capability"
        if res["quality"] < task["quality"]:
            return "quality too low"
        if res["max_risk"] < task["risk"]:
            return "risk too high"
        if res["data_max"] < task["sensitivity"]:
            return "data too sensitive"
        if calls is not None and calls > res["calls_per_window"]:
            return "task larger than window"
        return None

    def _available(self, res, calls, now):
        health = self.db.execute("SELECT open_until FROM resource_health WHERE resource=?", (res["id"],)).fetchone()
        if health is not None and health[0] > now:
            return False, health[0], "circuit open"
        if health is not None and health[0] > 0 and self.db.execute(
                """SELECT 1 FROM jobs j JOIN routes r ON r.job=j.id WHERE j.state='running' AND r.resource=?""",
                (res["id"],)).fetchone():
            # Half-open: after the cooldown one probe runs alone; its result closes or reopens the circuit.
            return False, now + PROBE_RECHECK_MS, "circuit half-open: probe running"
        start = now - now % res["window_ms"]
        used = self.db.execute("SELECT calls FROM resource_usage WHERE resource=? AND window_start=?",
                               (res["id"], start)).fetchone()
        if (used[0] if used else 0) + calls > res["calls_per_window"]:
            return False, start + res["window_ms"], "window exhausted"
        return True, now, None

    def select(self, now, task, allow_paid=True):
        """Return (resource row, calls, estimate, trace) or raise PermissionError (no eligible resource).
        trace["paid_fallback"] is True when a paid resource was chosen only because every eligible free
        one is unavailable right now (that switch needs a human)."""
        kind = self.db.execute("SELECT * FROM task_kinds WHERE kind=?", (task["kind"],)).fetchone()
        if kind is None:
            raise PermissionError("unknown task kind")
        calls = kind["base_calls"] * task["difficulty"]
        trace, eligible = [], []
        for res in self.db.execute("SELECT * FROM resources ORDER BY id").fetchall():
            why = self._fits(res, task, calls)
            if why is None and not allow_paid and res["cost_per_call"] > 0:
                why = "paid not allowed"
            if why:
                trace.append({"id": res["id"], "excluded": why})
            else:
                eligible.append(res)
        if kind["deterministic_ok"] and any(r["kind"] == "deterministic" for r in eligible):
            for res in eligible:
                if res["kind"] != "deterministic":
                    trace.append({"id": res["id"], "excluded": "deterministic code preferred"})
            eligible = [r for r in eligible if r["kind"] == "deterministic"]
        if not eligible:
            raise PermissionError("no eligible resource")
        ranked = []
        for res in eligible:
            stats = self.db.execute("SELECT runs,successes FROM resource_stats WHERE resource=? AND kind=?",
                                    (res["id"], task["kind"])).fetchone()
            runs, wins = (stats["runs"], stats["successes"]) if stats else (0, 0)
            rate = max(1, (wins + 1) * 1000 // (runs + 2))  # smoothed success rate, per mille (never 0)
            estimate = res["cost_per_call"] * calls
            ok, _, why = self._available(res, calls, now)
            ranked.append(((0 if ok else 1, estimate * 1000 // rate, -rate, res["id"]), res, estimate,
                           {"id": res["id"], "estimate": estimate, "success_pm": rate, "available": ok,
                            **({"unavailable": why} if why else {})}))
        ranked.sort(key=lambda item: item[0])
        _, best, estimate, _ = ranked[0]
        trace.extend(item[3] for item in ranked)
        fallback = best["cost_per_call"] > 0 and any(item[1]["cost_per_call"] == 0 for item in ranked)
        return best, calls, estimate, {"chosen": best["id"], "candidates": trace, "paid_fallback": fallback}

    # ---------- requests ----------
    @staticmethod
    def route_args(key, payload, unit, action, task, max_cost, allow_paid=False, **options):
        """What a requester signs (op 'route'): the task, the most it accepts to pay, and whether paid
        resources may be used at all (default: free resources only)."""
        if "depends_on" in options:
            options["depends_on"] = sorted(options["depends_on"])
        return {"key": key, "payload": payload, "unit": unit, "action": action, "task": task,
                "max_cost": max_cost, "allow_paid": allow_paid, "options": options}

    def request(self, *args, **kwargs):
        raise PermissionError("a Router takes only routed requests: use request_model")

    def request_model(self, key, payload, *, requester, unit, action, task, max_cost, nonce, signature,
                      allow_paid=False, **options):
        """Route and submit work. Returns (job, 'authorized'|'pending') or raises PermissionError."""
        task = check_task(task)
        if type(max_cost) is not int or max_cost < 0 or type(allow_paid) is not bool:
            raise ValueError("max_cost must be a non-negative integer, allow_paid a bool")
        args = self.route_args(key, payload, unit, action, task, max_cost, allow_paid, **options)

        def plan(now):
            self._pending_route = None
            effective = self._effective(unit, action, task)
            old = self.db.execute("""SELECT r.* FROM routes r JOIN jobs j ON j.id=r.job
                WHERE j.request_key=?""", (key,)).fetchone()
            if old is not None:
                # Idempotent only for the same request: the first route stands.
                flags = self.db.execute("SELECT allow_paid FROM route_flags WHERE job=?", (old["job"],)).fetchone()
                if (json.loads(old["task"]) != effective or old["max_cost"] != max_cost
                        or flags is None or bool(flags[0]) != allow_paid):
                    raise PermissionError("idempotency key conflict")  # audited, nonce burnt
                return old["estimate"]
            res, calls, estimate, trace = self.select(now, effective, allow_paid)
            if estimate > max_cost:
                raise PermissionError("estimate above max_cost")
            self._pending_route = (res, effective, calls, estimate, max_cost, trace, allow_paid)
            return estimate

        try:
            return self._admit(key, payload, requester, unit, action, options, "route", args, nonce, signature, plan)
        finally:
            self._pending_route = None

    def _plan_bind(self, now, job):
        if self._pending_route is None:
            return
        res, task, calls, estimate, max_cost, trace, allow_paid = self._pending_route
        self._pending_route = None
        if self.db.execute("SELECT 1 FROM routes WHERE job=?", (job,)).fetchone():
            return
        self.db.execute("INSERT INTO route_flags VALUES(?,?,?)", (job, int(allow_paid), int(trace["paid_fallback"])))
        kind_version = self.db.execute("SELECT version FROM task_kinds WHERE kind=?", (task["kind"],)).fetchone()[0]
        self.db.execute("""INSERT INTO routes(job,resource,resource_version,kind_version,task,calls,estimate,max_cost,
            reasons) VALUES(?,?,?,?,?,?,?,?,?)""", (job, res["id"], res["version"], kind_version, canonical(task),
                                                    calls, estimate, max_cost, canonical(trace)))
        self._audit(now, "router", "route", job, "allow", {"resource": res["id"], "version": res["version"],
                                                          "estimate": estimate, "trace": trace})

    def _route(self, job):
        return self.db.execute("SELECT * FROM routes WHERE job=?", (job,)).fetchone()

    def _bound(self, job):
        r = self._route(job)
        if r is None:
            return None
        flags = self.db.execute("SELECT * FROM route_flags WHERE job=?", (job,)).fetchone()
        return {"resource": r["resource"], "version": r["resource_version"], "kind_version": r["kind_version"],
                "allow_paid": bool(flags["allow_paid"]) if flags else None,
                "paid_fallback": bool(flags["paid_fallback"]) if flags else None,
                "calls": r["calls"],
                "task": json.loads(r["task"]), "max_cost": r["max_cost"]}

    def _extra_needs(self, job):
        r = self._route(job)
        if r is None:
            return False
        res = self.db.execute("SELECT needs_approval FROM resources WHERE id=?", (r["resource"],)).fetchone()
        flags = self.db.execute("SELECT paid_fallback FROM route_flags WHERE job=?", (job,)).fetchone()
        return (res is None or res[0] == 1 or json.loads(r["task"])["risk"] == 3
                or (flags is not None and flags[0] == 1))

    def explain(self, job):
        """The stored route and the reasons for it (trace of every candidate)."""
        r = self._route(job)
        return None if r is None else {"resource": r["resource"], "version": r["resource_version"],
                                       "estimate": r["estimate"], "calls": r["calls"], "reroutes": r["reroutes"],
                                       "task": json.loads(r["task"]), "reasons": json.loads(r["reasons"])}

    def reroute(self, job, *, requester, nonce, signature):
        """Re-selection for a job that is not running (e.g. its resource is down, withdrawn or changed),
        signed by the job's requester or by an HQ human. The new route is judged by policy again; a human
        approval does not carry over. Only voluntary reroutes count against MAX_REROUTES: a reroute
        forced by an HQ edit that invalidated the route is free (so HQ edits cannot strand work)."""
        identifier(requester)
        denial = result = None
        with self.transaction():
            now = self._now()
            try:
                self._verify(now, requester, "reroute", {"job": job}, nonce, signature,
                             kinds=("ai", "service", "human"))
            except PermissionError as error:
                denial = str(error)
            if denial is None:
                denial, result = self._reroute(now, job, requester)
                if denial:
                    self._audit(now, requester, "reroute", job, "deny", {"reason": denial})
        if denial:
            raise PermissionError(denial)
        return result

    def _is_hq_human(self, principal):
        return self.db.execute("SELECT 1 FROM principals WHERE id=? AND kind='human' AND unit='hq' AND active=1",
                               (principal,)).fetchone() is not None

    def _reroute(self, now, job, signer):
        r = self._route(job)
        a = self.db.execute("SELECT * FROM authorizations WHERE job=?", (job,)).fetchone()
        if r is None or a is None:
            return "not a routed job", None
        if a["requester"] != signer and not self._is_hq_human(signer):
            return "only the requester or HQ may reroute", None
        forced = self._route_invalid(r) is not None
        if not forced and r["reroutes"] >= MAX_REROUTES:
            return "reroute limit reached", None
        flags = self.db.execute("SELECT allow_paid FROM route_flags WHERE job=?", (job,)).fetchone()
        return self._apply_route(now, job, a, json.loads(r["task"]), r["max_cost"], signer, "reroute",
                                 count=not forced, allow_paid=bool(flags and flags[0]))

    def _op_adopt(self, now, who, job, task, max_cost, allow_paid):
        """HQ routes a job that was authorized before the router (Phase 2 request on this DB)."""
        task = check_task(task)
        if type(max_cost) is not int or max_cost < 0 or type(allow_paid) is not bool:
            raise ValueError("invalid max_cost or allow_paid")
        a = self.db.execute("SELECT * FROM authorizations WHERE job=?", (job,)).fetchone()
        if a is None or self._route(job) is not None:
            raise ValueError("only an authorized job without a route can be adopted")
        denial, result = self._apply_route(now, job, a, task, max_cost, who["id"], "adopt", count=False,
                                           allow_paid=allow_paid)
        if denial:
            self._audit(now, who["id"], "adopt", job, "deny", {"reason": denial})
            raise PermissionError(denial)
        return result

    def _apply_route(self, now, job, a, task, max_cost, actor, op, count, allow_paid):
        row = self.db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
        if self._killed():
            return "emergency stop engaged", None
        if self._halted():
            return "clock halted", None
        if row["state"] not in ("queued", "retry_wait", "blocked") or a["state"] in ("revoked", "denied"):
            return "job cannot be rerouted now", None
        task = self._effective(a["unit"], a["action"], task)
        try:
            res, calls, estimate, trace = self.select(now, task, allow_paid)
        except PermissionError as error:
            return str(error), None
        if estimate > max_cost:
            return "estimate above max_cost", None
        if not self._grant_ok(a["requester"], a["unit"], a["action"], estimate):
            return "no grant for unit/action/cost", None
        # Written only once nothing below can refuse, so a denied reroute/adopt changes no state.
        self.db.execute("""INSERT INTO route_flags VALUES(?,?,?) ON CONFLICT(job) DO UPDATE
            SET allow_paid=excluded.allow_paid,paid_fallback=excluded.paid_fallback""",
                        (job, int(allow_paid), int(trace["paid_fallback"])))
        kind_version = self.db.execute("SELECT version FROM task_kinds WHERE kind=?", (task["kind"],)).fetchone()[0]
        self.db.execute("""INSERT INTO routes(job,resource,resource_version,kind_version,task,calls,estimate,max_cost,
            reasons,reroutes) VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(job) DO UPDATE SET resource=excluded.resource,
            resource_version=excluded.resource_version,kind_version=excluded.kind_version,task=excluded.task,
            calls=excluded.calls,estimate=excluded.estimate,reasons=excluded.reasons,
            reroutes=reroutes+excluded.reroutes""",
                        (job, res["id"], res["version"], kind_version, canonical(task), calls, estimate, max_cost,
                         canonical(trace), int(count)))
        unknown = self.db.execute("SELECT 1 FROM reservations WHERE job=? AND state='unknown'", (job,)).fetchone()
        policy, version = self._policy()
        payload = json.loads(row["payload"])
        # A job that already ran keeps needing a human when it is held (unconfirmed effect or unknown cost)
        # or a human had to approve running it again: rerouting is never a way out of such a hold.
        needs = (a["action"] in policy["approval_actions"] or estimate > policy["auto_limit"]
                 or self._extra_needs(job) or unknown is not None
                 or (row["attempt"] > 0 and (row["state"] == "blocked" or a["state"] == "pending"
                                             or a["approver"] is not None)))
        state = "pending" if needs else "authorized"
        self.db.execute("""UPDATE authorizations SET cost=?,digest=?,policy_version=?,approver=NULL,approval=NULL,
            expires=NULL,held=NULL,state=? WHERE job=?""",
                        (estimate, self._digest(a["unit"], a["action"], estimate, payload, job), version, state, job))
        if needs and row["state"] in ("queued", "retry_wait"):
            self._release(row, "blocked", now, "approval required")
        elif not needs and row["state"] == "blocked":
            self._release(row, "queued", now, "rerouted")
        self._audit(now, actor, op, job, "pending" if needs else "allow",
                    {"resource": res["id"], "estimate": estimate, "trace": trace})
        return None, (res["id"], state)

    # ---------- execution-time enforcement ----------
    def _authorize_claim(self, row, worker, now):
        if self._killed():
            return super()._authorize_claim(row, worker, now)
        r = self._route(row["id"])
        if r is None:
            if self.db.execute("SELECT 1 FROM authorizations WHERE job=?", (row["id"],)).fetchone():
                return self._deny_claim(row, now, "no route", "pending")  # every Router job is routed
            return super()._authorize_claim(row, worker, now)
        why = self._route_invalid(r)
        if why:
            return self._deny_claim(row, now, why, "pending")
        res = self.db.execute("SELECT * FROM resources WHERE id=?", (r["resource"],)).fetchone()
        if r["estimate"] > 0 and self.db.execute("SELECT 1 FROM unit_budgets WHERE unit=? AND period=?",
                                                 (HQ_TOTAL, _period(now))).fetchone() is None:
            return self._deny_claim(row, now, "budget: no HQ total for period")  # paid model work fails closed
        if not self._executor_ok(worker, res["id"]):
            return "worker not bound to " + res["id"]  # left for a bound worker; nothing changes
        ok, until, why = self._available(res, r["calls"], now)
        if not ok:
            # Defer without consuming an attempt; the queue looks at other work meanwhile.
            if row["due"] < until:
                self.db.execute("UPDATE jobs SET due=? WHERE id=?", (until, row["id"]))
                self._event(row["id"], row["state"], row["state"], row["attempt"], now, "deferred: " + why)
            return "deferred: " + why
        reason = super()._authorize_claim(row, worker, now)
        if reason is None:
            start = now - now % res["window_ms"]
            self.db.execute("""INSERT INTO resource_usage VALUES(?,?,?) ON CONFLICT(resource,window_start)
                DO UPDATE SET calls=calls+excluded.calls""", (res["id"], start, r["calls"]))
        return reason

    def _route_invalid(self, r):
        """Why a stored route may not run now: resource gone, withdrawn or changed, or the task (with
        today's HQ floors and task kind) no longer fits it."""
        res = self.db.execute("SELECT * FROM resources WHERE id=?", (r["resource"],)).fetchone()
        if res is None or not res["approved"]:
            return "resource not approved"
        if res["version"] != r["resource_version"]:
            return "resource changed"
        kind = self.db.execute("SELECT version FROM task_kinds WHERE kind=?",
                               (json.loads(r["task"])["kind"],)).fetchone()
        if kind is None or kind[0] != r["kind_version"]:
            return "task kind changed"
        a = self.db.execute("SELECT unit,action FROM authorizations WHERE job=?", (r["job"],)).fetchone()
        task = json.loads(r["task"])
        if a is not None and self._effective(a["unit"], a["action"], task) != task:
            return "floor raised since routing"
        why = self._fits(res, task)
        return None if why is None else "route no longer fits: " + why

    def _op_approve(self, now, who, job, digest, policy_version, expires):
        r = self._route(job)
        why = self._route_invalid(r) if r is not None else None
        if why:
            self._audit(now, who["id"], "approve", job, "deny", {"reason": "reroute first: " + why})
            raise PermissionError("reroute first: " + why)
        return super()._op_approve(now, who, job, digest, policy_version, expires)

    def _clock_reconciled(self, now):
        super()._clock_reconciled(now)
        # Times taken under the suspect clock: never leave a resource closed or a window counted for longer
        # than a normal cooldown or window from the reconciled time.
        self.db.execute("UPDATE resource_health SET open_until=min(open_until,?) WHERE open_until>?",
                        (now + COOLDOWN_MS, now))
        self.db.execute("DELETE FROM resource_usage WHERE window_start>?", (now,))

    def _act_allowed(self, action, row, now):
        if not super()._act_allowed(action, row, now):
            return False
        r = self._route(row["id"]) if action == "renew" else None
        # A lease is only extended while the route is still valid and the executor is still bound and
        # active; an unbound executor may still report what it already did (complete/fail).
        return r is None or (self._route_invalid(r) is None and self._executor_ok(row["worker"], r["resource"]))

    def act(self, claim, action, result=None, *, cost=None, calls=None):
        """Like Controller.act; a routed 'complete' must also report how many calls the executor made.
        Calls above the route's bound, or a completion without a count, freeze the unit like a cost overrun."""
        if calls is not None and (type(calls) is not int or calls < 0):
            raise ValueError("invalid calls")
        self._report_calls = calls
        try:
            return super().act(claim, action, result, cost=cost)
        finally:
            self._report_calls = None

    def _released(self, row, state, now, reason):
        r = self._route(row["id"]) if row["state"] == "running" else None
        calls = self._report_calls
        saved = self._report_cost
        if r is not None and ((calls is None and state == "succeeded") or (calls is not None and calls > r["calls"])):
            # Any reported overrun (whatever the outcome) or a completion without a count: the money and
            # quota used are not known, so the attempt's cost is treated as unknown. That leaves an
            # 'unknown' reservation for this job, which only an HQ reconcile of this job can settle, and
            # the unit stays frozen until every such job is reconciled (no other job's reconcile clears it).
            a = self.db.execute("SELECT unit FROM authorizations WHERE job=?", (row["id"],)).fetchone()
            why = "calls unknown" if calls is None else "call overrun"
            self._freeze(a["unit"], _period(now), why)
            self._audit(now, "router", "calls", row["id"], "hold", {"bound": r["calls"], "reported": calls,
                                                                    "frozen": why})
            self._report_cost = None
        try:
            super()._released(row, state, now, reason)
        finally:
            self._report_cost = saved
        if row["state"] != "running" or state not in ("succeeded", "failed", "retry_wait"):
            return  # lost leases, reconciles and cancels say nothing about the resource's quality
        r = self._route(row["id"])
        if r is None:
            return
        kind = json.loads(r["task"])["kind"]
        win = state == "succeeded"
        cost = self._report_cost if win and self._report_cost is not None else 0
        self.db.execute("""INSERT INTO resource_stats VALUES(?,?,1,?,?) ON CONFLICT(resource,kind) DO UPDATE SET
            runs=runs+1,successes=successes+excluded.successes,cost_total=cost_total+excluded.cost_total""",
                        (r["resource"], kind, int(win), cost))
        if win:
            # A success closes the circuit, including a half-open one (its probe passed). A job that was already
            # running when the circuit opened does not close it early.
            self.db.execute("""INSERT INTO resource_health VALUES(?,0,0) ON CONFLICT(resource) DO UPDATE
                SET failures=0,open_until=CASE WHEN open_until<=? THEN 0 ELSE open_until END""", (r["resource"], now))
            return
        if not self._circuit_counts(row, state, now):
            return  # blamed on something other than the resource (Phase 5 hub): no circuit strike
        self.db.execute("""INSERT INTO resource_health VALUES(?,1,0) ON CONFLICT(resource) DO UPDATE
            SET failures=failures+1""", (r["resource"],))
        h = self.db.execute("SELECT failures,open_until FROM resource_health WHERE resource=?", (r["resource"],)).fetchone()
        half_open = 0 < h[1] <= now  # cooled down but not yet closed by a success: this failure was the probe
        if h[0] >= FAILURES_TO_OPEN or half_open:
            until = now + self._cooldown(r["resource"], now)
            self.db.execute("UPDATE resource_health SET failures=0,open_until=? WHERE resource=?",
                            (until, r["resource"]))
            self._audit(now, "router", "circuit", None, "hold", {"resource": r["resource"], "until": until})

    def _cooldown(self, resource, now):
        """Hook: how long the circuit stays open this time. Router: always COOLDOWN_MS."""
        return COOLDOWN_MS

    def _circuit_counts(self, row, state, now):
        """Hook: does this failed attempt count against its resource's circuit? Router: always."""
        return True

    def evaluate(self):
        """Per resource and task kind: runs, success rate (per mille), average settled cost."""
        return [{"resource": s["resource"], "kind": s["kind"], "runs": s["runs"],
                 "success_pm": s["successes"] * 1000 // s["runs"] if s["runs"] else None,
                 "avg_cost": s["cost_total"] // s["successes"] if s["successes"] else None}
                for s in self.db.execute("SELECT * FROM resource_stats ORDER BY resource,kind")]


def demo():
    """Mock run: three resources, a few tasks, one failing resource. Prints a one-line summary."""
    import tempfile
    from .policy import sign

    clock = {"wall": 1_796_000_000_000, "mono": 1_000}
    keys = {"owner": b"o" * 32, "agent": b"a" * 32, "exec": b"e" * 32}
    nonce = iter(range(10**6))
    with tempfile.TemporaryDirectory() as directory:
        q = Router(directory, keys=keys, owner="owner", clock=lambda: clock["wall"],
                   monotonic=lambda: clock["mono"], boot=lambda: "demo")
        try:
            def admin(op, **args):
                n = f"d{next(nonce)}"
                q.admin("owner", op, args, n, sign(keys["owner"], op, args, n, q.instance))

            q.bootstrap("owner", "hq")
            admin("principal", id="agent", kind="ai", unit="lab")
            admin("grant", principal="agent", unit="lab", action="work", max_cost=1_000)
            admin("budget", unit="lab", period="2026-11", cap=10_000)
            admin("policy", approval_actions=[], auto_limit=500)
            admin("data_floor", unit="lab", action="work", sensitivity=0, risk=1)
            admin("budget", unit="_all", period="2026-11", cap=10_000)
            admin("task_kind", kind="tally", capabilities=["arith"], deterministic_ok=True, base_calls=1)
            admin("task_kind", kind="draft", capabilities=["text"], deterministic_ok=False, base_calls=2)
            for rid, kind, caps, quality, cost in (("code", "deterministic", ["arith"], 5, 0),
                                                   ("sub", "subscription", ["text"], 3, 0),
                                                   ("api", "api", ["text"], 5, 10)):
                admin("resource", id=rid, kind=kind, provider="mock", model=rid, capabilities=caps, quality=quality,
                      max_risk=3, data_max=2, cost_per_call=cost, window_ms=60_000, calls_per_window=100,
                      needs_approval=False, approved=True)
            admin("principal", id="exec", kind="service", unit="hq")
            for rid in ("code", "sub", "api"):
                admin("bind", principal="exec", resource=rid, bound=True)
            n = f"w{next(nonce)}"
            worker = q.register_worker("exec", "mock", 4, n, sign(keys["exec"], "worker", {"label": "mock", "capacity": 4},
                                                                  n, q.instance))
            plan = [("t1", "tally", 1), ("d1", "draft", 3), ("d2", "draft", 5), ("t2", "tally", 1)]
            for key, kind, quality in plan:
                task = {"kind": kind, "difficulty": 1, "risk": 1, "quality": quality, "sensitivity": 0}
                args = Router.route_args(key, {"value": 1}, "lab", "work", task, 100, True)
                n = f"r{next(nonce)}"
                q.request_model(key, {"value": 1}, requester="agent", unit="lab", action="work", task=task,
                                max_cost=100, nonce=n, signature=sign(keys["agent"], "route", args, n, q.instance),
                                allow_paid=True)
            done = 0
            while True:
                claim = q.claim(worker)
                if claim is None:
                    break
                route = q.explain(claim[0])
                q.act(claim, "complete", claim[3] + 1, cost=route["estimate"], calls=route["calls"])  # mock: exact
                done += 1
                clock["wall"] += 10
                clock["mono"] += 10
            used = sorted({q.explain(j)["resource"] for (j,) in q.db.execute("SELECT job FROM routes")})
            spent = q.budget("lab", "2026-11")["spent"]
            print(f"router demo: {done} done, resources {','.join(used)}, spent {spent}, "
                  f"audit {'ok' if q.verify_audit() else 'BROKEN'}")
            return done
        finally:
            q.close()


if __name__ == "__main__":
    demo()
