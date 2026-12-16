"""Phase 5 project connection for the synthetic executor (Claude, 2026-12-07).

Every affiliate (unit) is connected to the HQ queue from the organisation registry (registry/units.yaml), not
from code. This module adds, on top of the Router (Phase 3/4), only what connecting many projects needs:

- Registry-based connection: `plan_links(units, current)` turns registry rows into link changes (pure,
  deterministic). HQ applies a plan with one signed `link_plan` op; the plan carries the registry version and
  is refused if it was computed from a different link state (no blind overwrite).
  registry active -> connected, paused -> paused, anything else -> disconnected. A unit missing from the plan
  keeps its link (a registry read failure must not disconnect everyone).
- Access: a unit takes new work only while `connected`. paused/disconnected/quarantined units get no new
  requests or claims; a lease of such a unit is not renewed (what was done can still be reported). When links
  exist, a unit without a link row is closed (fail closed).
- Disconnection drains: waiting jobs of the unit are revoked (cancelled) and audited; running jobs finish or
  lose their lease; nothing of the unit is deleted (audit, reports and budgets stay).
- Failure isolation: per-unit fault counter. Consecutive failed jobs or rejected reports (FAULT_LIMIT) put that
  unit alone in `quarantined`; other units are untouched. Only a signed HQ `reconnect` lifts it (a registry
  disconnect and re-listing lands back in quarantine while the fault streak is open). Closed units' jobs are
  filtered out of claim() so their backlog cannot starve others; work that was running when a unit closed is
  drained when it comes back as retry/blocked. Quarantined units cannot report.
- Common data contract `hq.report.v1` (`validate_report`): exact keys, bounded text, cost null = unknown (never
  0). Reports are signed by an active ai/service principal of that unit; (unit, run_id) is unique, so a
  re-sent report is a no-op and a different body under a used run_id is refused (no duplicate effects).
- Duplicate execution: request keys are already unique per queue; a unit link adds that disconnected units
  cannot re-submit. One executor per task kind stays an operation gate (G-P4-SINGLE).

Nothing here talks to a real repository, account or model: units, reports and costs are synthetic data.
"""
import hashlib
import json
import re

from .policy import canonical
from .queue import identifier
from .router import COOLDOWN_MS, Router

CONTRACT = "hq.report.v1"
REPORT_KEYS = {"contract", "unit", "run_id", "at", "state", "done", "todo", "blocked", "cost_usd", "evidence"}
REPORT_STATES = ("정상", "진행 중", "막힘")
MAX_TEXT = 160
MAX_EVIDENCE = 10
EVIDENCE_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,99}#\d{1,7}")  # fullmatch only
FAULT_LIMIT = 3
# G-P5-BACKOFF (12-07 review): a circuit that keeps reopening (often on UNKNOWN failures nobody is proven
# responsible for) is not probed again at the same pace. Each reopen within the window doubles the cooldown up to
# a cap, and from ESCALATE_AFTER reopens HQ gets an exception (audit 'circuit_escalate' + console banner) instead
# of an endless silent loop. Recovery stays limited: one probe at a time (Phase 3 half-open), nothing reset.
BACKOFF_WINDOW_MS = 6 * 3_600_000
BACKOFF_MAX_MS = 3_600_000
ESCALATE_AFTER = 4
PROBE_TURN_MS = 5_000  # half-open: how long the unit that broke the circuit waits for another unit's probe
RECHECK_MS = 60_000  # a closed unit's waiting job is looked at again after this (never blocks other units)
MAX_AT = 2 ** 53
AT_SKEW_MS = 10 * 60_000  # a report may not claim a time further ahead than this
BLAME_WINDOW_MS = 10 * 60_000  # evidence window for failure attribution
BLAMES = ("RESOURCE", "EXECUTOR", "UNIT", "TASK", "QUOTA", "CONTROL", "UNKNOWN")
COUNTS_FOR_UNIT = ("UNIT",)                  # unit quarantine streak
COUNTS_FOR_CIRCUIT = ("RESOURCE", "UNKNOWN")  # resource circuit (unknown = safe hold of the shared resource)
LINK_OF = {"active": "connected", "paused": "paused"}  # every other registry status -> disconnected
LINK_STATES = ("connected", "paused", "disconnected", "quarantined")


def validate_report(body):
    """Errors in a report under contract hq.report.v1 (empty list = valid)."""
    if not isinstance(body, dict):
        return ["report must be an object"]
    errors = []
    keys = set(body)
    if keys != REPORT_KEYS:
        missing, extra = sorted(REPORT_KEYS - keys), sorted(keys - REPORT_KEYS)
        if missing:
            errors.append("missing " + ",".join(missing))
        if extra:
            errors.append("unknown " + ",".join(extra))
        return errors
    if body["contract"] != CONTRACT:
        errors.append("contract must be " + CONTRACT)
    for key in ("unit", "run_id"):
        try:
            identifier(body[key])
        except (ValueError, TypeError):
            errors.append("invalid " + key)
    if type(body["at"]) is not int or not 0 <= body["at"] < MAX_AT:
        errors.append("at must be a non-negative integer (ms)")
    if body["state"] not in REPORT_STATES:
        errors.append("state must be one of " + "/".join(REPORT_STATES))
    for key in ("done", "todo", "blocked"):
        v = body[key]
        if not isinstance(v, str) or len(v) > MAX_TEXT or not v.isprintable():
            errors.append(key + " must be printable text up to %d characters" % MAX_TEXT)
    cost = body["cost_usd"]
    if cost is not None and (type(cost) not in (int, float) or cost != cost or cost < 0 or cost > 1e6):
        errors.append("cost_usd must be null (unknown) or a number >= 0")
    ev = body["evidence"]
    if (not isinstance(ev, list) or len(ev) > MAX_EVIDENCE
            or not all(isinstance(x, str) and EVIDENCE_RE.fullmatch(x) for x in ev)):
        errors.append("evidence must be up to %d 'repo#number' strings" % MAX_EVIDENCE)
    return errors


def unit_key(registry_id):
    """Registry id (lowercase, digits, '.', '-') -> queue unit name. '.' becomes '_' (never used in registry
    ids), so the mapping is one-to-one."""
    if not isinstance(registry_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,63}", registry_id):
        raise ValueError("invalid registry id")
    return registry_id.replace(".", "_")


def _version(registry_version):
    if not isinstance(registry_version, str) or not 0 < len(registry_version) <= 64 or not registry_version.isprintable():
        raise ValueError("invalid registry_version")


def plan_links(units, current):
    """Registry rows -> link changes. `units`: [{id, status}] (registry ids), `current`: {unit: state} (queue
    unit names, see unit_key).
    Returns [{unit, to, from}] for changes only, sorted by unit. Quarantine is kept unless the registry
    takes the unit out (disconnect); lifting it is a separate signed reconnect."""
    seen, out = set(), []
    for u in units:
        uid = unit_key(u["id"])
        if uid in seen:
            raise ValueError("duplicate unit in registry: " + uid)
        seen.add(uid)
        if uid == "hq" or uid.startswith("_"):
            continue  # HQ is not an affiliate; reserved names never connect
        to = LINK_OF.get(u.get("status"), "disconnected")
        was = current.get(uid)
        if was == "quarantined" and to != "disconnected":
            continue
        if was != to:
            out.append({"unit": uid, "to": to, "from": was})
    return sorted(out, key=lambda x: x["unit"])


def links_digest(current):
    return hashlib.sha256(canonical(dict(sorted(current.items()))).encode()).hexdigest()


class Hub(Router):
    """Router + Phase 5 unit links, reports and fault isolation."""
    # Outcomes are evidence for lessons and evaluations (Phase 7), so they are kept long enough to re-check and
    # replay them; attribution itself only reads the last BLAME_WINDOW_MS.
    OUTCOME_RETENTION_MS = 90 * 24 * 3_600_000
    # Automatic quarantine scope (Phase 8 review 12-07): until blame evidence is shown comparable on real
    # records (gate G-P5-EVIDENCE, verified in cutover C3), an automatic quarantine only stops new work, like a
    # pause: waiting work is kept (not revoked) and running work may finish. "full" (revoke waiting work, end
    # running leases) is the activation ISOLATION (registry/stages.json) and needs that evidence and approval gate G-P5-ISOLATE first.
    ISOLATION = "limited"

    linked = True
    admin_ops = Router.admin_ops + ("link_plan", "reconnect")
    hq_only = Router.hq_only + ("link_plan", "reconnect")

    # ---------- links ----------
    def links(self):
        return {r["unit"]: r["state"] for r in self.db.execute("SELECT unit,state FROM unit_links ORDER BY unit")}

    def _op_link_plan(self, now, who, plan, registry_version, base):
        """Apply a plan from plan_links. `base` = links_digest of the state the plan was computed from."""
        _version(registry_version)
        if base != links_digest(self.links()):
            self._audit(now, who["id"], "link_plan", None, "deny", {"reason": "links changed since plan"})
            raise PermissionError("links changed since the plan was made: plan again")
        if not isinstance(plan, list) or len(plan) > 1000:
            raise ValueError("invalid plan")
        seen = set()
        for step in plan:
            if not isinstance(step, dict) or set(step) != {"unit", "to", "from"}:
                raise ValueError("invalid plan step")
            identifier(step["unit"])
            if step["unit"] in seen or step["unit"] == "hq" or step["unit"].startswith("_"):
                raise ValueError("invalid plan unit")
            seen.add(step["unit"])
            if step["from"] != self.links().get(step["unit"]) or step["to"] == step["from"]:
                raise ValueError("plan step does not start from the current link state")
            if step["to"] not in ("connected", "paused", "disconnected"):
                raise ValueError("a plan cannot quarantine or lift quarantine")
            if self.links().get(step["unit"]) == "quarantined" and step["to"] != "disconnected":
                raise ValueError("quarantine is lifted only by reconnect")
        for step in plan:
            to, reason = step["to"], "registry"
            if to != "disconnected" and self._faults_open(step["unit"]):
                # Disconnected out of quarantine and listed again: back to quarantine, not to work.
                to, reason = "quarantined", "faults pending reconnect; registry " + to
            self._set_link(now, who["id"], step["unit"], to, registry_version, reason)
        self._audit(now, who["id"], "link_plan", None, "allow", {"registry_version": registry_version,
                                                                 "changes": len(plan)})

    def _op_reconnect(self, now, who, unit, registry_version):
        """Lift a quarantine after HQ looked at the faults. Back to connected; fault streak reset."""
        identifier(unit)
        _version(registry_version)
        if self.links().get(unit) != "quarantined":
            raise ValueError("unit is not quarantined")
        faults = self.db.execute("SELECT consecutive,total,last_reason FROM unit_faults WHERE unit=?", (unit,)).fetchone()
        self.db.execute("UPDATE unit_faults SET consecutive=0 WHERE unit=?", (unit,))
        back = self._after_quarantine(unit)
        self._set_link(now, who["id"], unit, back, registry_version, "reconnect")
        self._audit(now, who["id"], "reconnect", None, "allow", {
            "unit": unit, "registry_version": registry_version,
            "to": back, "faults_reset": faults["consecutive"] if faults else 0, "last_reason": faults["last_reason"] if faults else None})

    def _after_quarantine(self, unit):
        """The registry-derived state a quarantine was entered from (paused stays paused after reconnect)."""
        row = self.db.execute("SELECT reason FROM unit_links WHERE unit=?", (unit,)).fetchone()
        return "paused" if row and (row[0] or "").endswith("; registry paused") else "connected"

    def _faults_open(self, unit):
        row = self.db.execute("SELECT consecutive FROM unit_faults WHERE unit=?", (unit,)).fetchone()
        return row is not None and row[0] >= FAULT_LIMIT

    def _set_link(self, now, actor, unit, state, registry_version, reason):
        self.db.execute("""INSERT INTO unit_links VALUES(?,?,?,?,?) ON CONFLICT(unit) DO UPDATE SET
            state=excluded.state,registry_version=excluded.registry_version,since=excluded.since,reason=excluded.reason""",
                        (unit, state, registry_version, now, reason))
        if state == "disconnected" or (state == "quarantined" and (self.ISOLATION == "full" or actor != "hub")):
            self._drain(now, unit, state)
        elif state == "connected":  # deferred waiting work of this unit is due again now
            self.db.execute("""UPDATE jobs SET due=min(due,?) WHERE state IN ('queued','retry_wait')
                AND id IN (SELECT job FROM authorizations WHERE unit=?)""", (now, unit))
        self._audit(now, actor, "link", None, "allow", {"unit": unit, "state": state, "reason": reason})

    def _drain(self, now, unit, state):
        """Waiting work of a closed unit is revoked (kept in audit); running work finishes or loses its lease."""
        rows = self.db.execute("""SELECT j.* FROM jobs j JOIN authorizations a ON a.job=j.id
            WHERE a.unit=? AND j.state IN ('queued','retry_wait','blocked') ORDER BY j.id""", (unit,)).fetchall()
        for row in rows:
            row = self.db.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone()
            if row["state"] not in ("queued", "retry_wait", "blocked"):
                continue  # already cancelled by a parent's cascade in this loop
            self.db.execute("UPDATE authorizations SET state='revoked' WHERE job=?", (row["id"],))
            self._release(row, "cancelled", now, "unit " + state)

    def _admit_denial(self, unit, options):
        why = self._unit_closed(unit)
        if why:
            return why
        for parent in (options or {}).get("depends_on", ()):
            # A dependency across units would let one unit's quarantine or disconnect cancel another unit's
            # work through the queue's cascade (no audit, no isolation). Units depend only on their own work.
            if isinstance(parent, int) and self._job_unit(parent) != unit:
                return "dependency on another unit's job"
        return None

    def _unit_closed(self, unit):
        if self.db.execute("SELECT 1 FROM unit_links LIMIT 1").fetchone() is None:
            return "no units connected"  # a Hub DB connects units from the registry first
        row = self.db.execute("SELECT state FROM unit_links WHERE unit=?", (unit,)).fetchone()
        if row is None:
            return "unit not connected"
        return None if row[0] == "connected" else "unit " + row[0]

    # ---------- execution-time checks ----------
    def _claim_filter(self):
        # Closed units' jobs are not candidates at all, so any backlog of a paused or unlinked unit can never
        # use up claim()'s bounded candidate scan and starve other units. hq_pref() narrows one fair-share pass
        # to one unit (see claim); it is a value set by this object, never caller text.
        return super()._claim_filter() + """ AND NOT EXISTS (SELECT 1 FROM authorizations a WHERE a.job=j.id AND coalesce(
            (SELECT l.state FROM unit_links l WHERE l.unit=a.unit),'none')!='connected')
            AND (hq_pref() IS NULL OR EXISTS (SELECT 1 FROM authorizations a2 WHERE a2.job=j.id AND a2.unit=hq_pref()))"""

    # ---------- fair share (Phase 8: no unit monopolises the executors) ----------
    _prefer = None

    FAIR_LOOKBACK = 5000  # recent events read to find each unit's last claim (bounded cost per claim)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.db.create_function("hq_pref", 0, lambda: self._prefer)

    def _fair_order(self):
        """Connected units with waiting work, the one served longest ago first (never served = first). Empty when
        fewer than two units wait (plain FIFO is then already fair)."""
        rows = self.db.execute("""SELECT a.unit, (SELECT max(e.id) FROM events e JOIN authorizations a3 ON a3.job=e.job
                WHERE a3.unit=a.unit AND e.reason='claimed'
                AND e.id > (SELECT coalesce(max(id),0) FROM events) - ?) AS last
            FROM authorizations a JOIN jobs j ON j.id=a.job JOIN unit_links l ON l.unit=a.unit AND l.state='connected'
            WHERE j.state IN ('queued','retry_wait') GROUP BY a.unit""", (self.FAIR_LOOKBACK,)).fetchall()
        if len(rows) < 2:
            return []
        return [r[0] for r in sorted(rows, key=lambda r: (-1 if r[1] is None else r[1], r[0]))]

    def _runnable_units(self, worker):
        """Units with a job this worker could take right now (due already, route bound to the worker's principal).
        A unit whose work is waiting for a window, a later retry or another resource would only cost a futile write
        transaction in the fair-share loop, so claim() skips it there; the final plain claim still sees everything."""
        return {r[0] for r in self.db.execute("""SELECT DISTINCT a.unit FROM authorizations a JOIN jobs j ON j.id=a.job
            JOIN unit_links l ON l.unit=a.unit AND l.state='connected'
            JOIN routes r ON r.job=j.id JOIN worker_principals w ON w.session=?
            JOIN bindings b ON b.principal=w.principal AND b.resource=r.resource
            WHERE j.state IN ('queued','retry_wait') AND j.due<=?""", (worker, self.clock()))}

    def claim(self, worker):
        """Round robin between units that have work waiting: each pass offers the claim to one unit, the one
        served longest ago first, so one unit's backlog cannot hold every executor while another unit waits.
        Work-conserving: if no preferred unit's job can run now, the claim falls back to plain order."""
        order = self._fair_order()
        if order:
            runnable = self._runnable_units(worker)
            order = [u for u in order if u in runnable] if len(runnable) >= 2 else []
        for unit in order:
            self._prefer = unit
            try:
                c = super().claim(worker)
            finally:
                self._prefer = None
            if c is not None:
                return c
        return super().claim(worker)

    def _job_unit(self, job):
        a = self.db.execute("SELECT unit FROM authorizations WHERE job=?", (job,)).fetchone()
        return a["unit"] if a else None

    # G8 at the execution boundary (hq_core/glue.py installs it): a callable (job, worker) -> None | reason. When set,
    # a runner that did not come through the glue cannot take work: the job stays queued, nothing changes.
    boundary = None

    def _authorize_claim(self, row, worker, now):
        if self.boundary is not None:
            why = self.boundary(row["id"], worker)
            if why:
                return "boundary: " + why
        unit = self._job_unit(row["id"])
        if unit is not None and not self._killed():
            why = self._unit_closed(unit)
            if why:
                # Move it back so a closed unit's backlog never hides other units' work from claim()
                # (claim looks at a bounded number of candidates). No attempt is consumed.
                until = now + RECHECK_MS
                if row["due"] < until:
                    self.db.execute("UPDATE jobs SET due=? WHERE id=?", (until, row["id"]))
                    self._event(row["id"], row["state"], row["state"], row["attempt"], now, "deferred: " + why)
                return "deferred: " + why
            why = self._probe_turn(row, unit, now)
            if why:
                until = now + PROBE_TURN_MS
                if row["due"] < until:
                    self.db.execute("UPDATE jobs SET due=? WHERE id=?", (until, row["id"]))
                    self._event(row["id"], row["state"], row["state"], row["attempt"], now, "deferred: " + why)
                return "deferred: " + why
        return super()._authorize_claim(row, worker, now)

    def _probe_turn(self, row, unit, now):
        """Half-open probe rotation: the unit whose unattributed failure last hit the resource does not take
        the probe while another connected unit has work waiting there. One unit's backlog therefore cannot
        keep a shared circuit open for everyone (its probe failures would be judged on no new evidence)."""
        r = self._route(row["id"])
        if r is None:
            return None
        h = self.db.execute("SELECT open_until FROM resource_health WHERE resource=?", (r["resource"],)).fetchone()
        if h is None or not 0 < h[0] <= now:
            return None
        last = self.db.execute("""SELECT unit FROM unit_outcomes WHERE resource=? AND ok=0
            AND blame IN ('RESOURCE','UNKNOWN') ORDER BY id DESC LIMIT 1""", (r["resource"],)).fetchone()
        if last is None or last[0] != unit:
            return None
        if row["due"] > h[0]:
            return None  # already yielded once in this half-open period: take the probe now (no endless yield)
        other = self.db.execute("""SELECT 1 FROM jobs j JOIN routes rt ON rt.job=j.id JOIN authorizations a ON a.job=j.id
            JOIN unit_links l ON l.unit=a.unit AND l.state='connected'
            WHERE rt.resource=? AND a.unit!=? AND j.state IN ('queued','retry_wait') AND j.due<=?
            AND NOT EXISTS (SELECT 1 FROM dependencies d JOIN jobs p ON p.id=d.parent
                            WHERE d.job=j.id AND p.state!='succeeded') LIMIT 1""",
                                (r["resource"], unit, now)).fetchone()
        return "probe turn of another unit" if other else None

    def _act_allowed(self, action, row, now):
        if not super()._act_allowed(action, row, now):
            return False
        if action == "renew":
            unit = self._job_unit(row["id"])
            # paused stops new work only; a running lease may finish (no lost lease, no frozen budget)
            ok = (None, "unit paused") + (("unit quarantined",) if self.ISOLATION != "full" else ())
            return unit is None or self._unit_closed(unit) in ok
        return True

    def _released(self, row, state, now, reason):
        was_running = row["state"] == "running"
        lost = was_running and state == "blocked" and reason == "expired"  # lease lost (Phase 2 blocks it)
        failed = was_running and (state in ("failed", "retry_wait") or lost)
        saved = getattr(self, "_blame", None)
        self._blame = self._attribute(row, state, now, reason) if failed else None
        try:
            super()._released(row, state, now, reason)  # Router consults _circuit_counts() for the circuit
            blame = self._blame
        finally:
            self._blame = saved
        if was_running and (state in ("succeeded", "failed", "retry_wait") or lost):
            self._outcome(row, state, now, blame)
        if was_running and state in ("retry_wait", "blocked"):
            unit = self._job_unit(row["id"])
            if unit is not None and self._unit_closed(unit) in (("unit disconnected", "unit quarantined")
                                                                  if self.ISOLATION == "full" else ("unit disconnected",)):
                # Work that was running at disconnect does not wait to run again later: drain it too.
                self._drain(now, unit, self.links()[unit])
        if not was_running or not (state in ("succeeded", "failed", "retry_wait") or lost):
            return  # cancels and other blocks say nothing about the unit's health
        unit = self._job_unit(row["id"])
        if unit is None:
            return
        if state == "succeeded":
            self._fault(now, unit, None)
        elif blame in COUNTS_FOR_UNIT:
            self._fault(now, unit, "job failed (UNIT)")
        elif blame == "CONTROL":
            # Common-control integrity is broken: stop everything (the safe direction); HQ releases it.
            self.db.execute("""UPDATE control_state SET kill_reason='control_integrity',kill_by='hub',kill_at=?
                WHERE id=1 AND kill_at IS NULL""", (now,))
            self._audit(now, "hub", "kill", row["id"], "allow", {"reason": "control integrity", "unit": unit})

    # ---------- failure attribution (G-P5-BLAME) ----------
    def _circuit_counts(self, row, state, now):
        return getattr(self, "_blame", None) in COUNTS_FOR_CIRCUIT

    def _attribute(self, row, state, now, reason):
        """Who a failed attempt is blamed on, from execution records only (never from the failure text or an
        executor's own claim). Deterministic; anything not proven is UNKNOWN (held, blamed on nobody's unit)."""
        unit = self._job_unit(row["id"])
        r = self._route(row["id"])
        if unit is None or r is None:
            return "CONTROL"  # every Hub job is authorized and routed before it can run
        res, worker, since = r["resource"], row["worker"], now - BLAME_WINDOW_MS
        if reason == "expired":
            w = self.db.execute("SELECT state FROM workers WHERE session=?", (worker,)).fetchone()
            if w is not None and w[0] == "lost":
                return "EXECUTOR"  # the executor went silent; the work itself said nothing
            if self._killed() or self._unit_closed(unit) or self._route_invalid(r) \
                    or not self._executor_ok(worker, res):
                return "UNKNOWN"  # HQ itself refused the renew (stop, closed unit, changed route or binding)
            # The executor stayed alive but the job hung: judge it like any other final failure below.
        # QUOTA is enforced before a claim (the window is reserved, the job is deferred without using an
        # attempt), so a running job cannot fail from quota; window fullness is never taken as an excuse.

        def last(where, *args):
            # Order by record id (insertion order), not time: several outcomes can share one clock reading.
            v = self.db.execute("SELECT max(id) FROM unit_outcomes WHERE at>=? AND " + where, (since,) + args).fetchone()[0]
            return -1 if v is None else v
        RES_FAIL = "ok=0 AND coalesce(blame,'') IN ('RESOURCE','UNKNOWN')"  # failures that speak about the resource
        EXE_FAIL = "ok=0 AND coalesce(blame,'') IN ('EXECUTOR','RESOURCE','UNKNOWN')"  # never a unit's own fault
        # The shared resource failed for others too and has not worked since: a proven RESOURCE failure of
        # another unit, or unattributed failures from at least two other units (one unit cannot vouch alone).
        ok_res = last("resource=? AND ok=1", res)
        if last("resource=? AND unit!=? AND ok=0 AND blame='RESOURCE'", res, unit) > ok_res:
            return "RESOURCE"
        others = self.db.execute("SELECT count(DISTINCT unit) FROM unit_outcomes WHERE at>=? AND id>? AND resource=? "
                                 "AND unit!=? AND " + RES_FAIL, (since, ok_res, res, unit)).fetchone()[0]
        if others >= 2:
            return "RESOURCE"
        # The executor failed for another unit while the resource worked elsewhere.
        worker_fail = last("worker=? AND unit!=? AND " + EXE_FAIL, worker, unit)
        if worker_fail >= 0 and last("resource=? AND worker!=? AND ok=1", res, worker) >= 0 \
                and last("worker=? AND ok=1", worker) < worker_fail:
            return "EXECUTOR"
        # Both proven healthy: the resource worked for another unit and the executor worked, each after its
        # last failure. Then the attempt is the unit's (final failure) or the task's (a retry is left).
        res_ok = last("resource=? AND unit!=? AND ok=1", res, unit)
        exe_ok = last("worker=? AND ok=1", worker)
        if res_ok >= 0 and exe_ok >= 0 and res_ok >= last("resource=? AND unit!=? AND " + RES_FAIL, res, unit) \
                and exe_ok >= last("worker=? AND unit!=? AND " + EXE_FAIL, worker, unit):
            return "UNIT" if state in ("failed", "blocked") else "TASK"
        return "UNKNOWN"

    def _outcome(self, row, state, now, blame):
        r = self._route(row["id"])
        unit = self._job_unit(row["id"])
        if unit is None:
            return
        self.db.execute("DELETE FROM unit_outcomes WHERE at<?", (now - self.OUTCOME_RETENTION_MS,))
        self.db.execute("INSERT INTO unit_outcomes(at,job,unit,resource,worker,ok,blame) VALUES(?,?,?,?,?,?,?)",
                        (now, row["id"], unit, r["resource"] if r else None, row["worker"], int(state == "succeeded"),
                         blame))
        if blame is not None:
            self._audit(now, "hub", "blame", row["id"], "hold", {"unit": unit, "blame": blame,
                                                                  "resource": r["resource"] if r else None})

    def _reopens(self, resource, now):
        return self.db.execute("""SELECT count(*) FROM audit WHERE op='circuit' AND at>?
            AND json_extract(detail,'$.resource')=?""", (now - BACKOFF_WINDOW_MS, resource)).fetchone()[0]

    def _cooldown(self, resource, now):
        k = self._reopens(resource, now)          # earlier openings in the window (this one not yet recorded)
        if k + 1 >= ESCALATE_AFTER:
            causes = {b: n for b, n in self.db.execute("""SELECT blame,count(*) FROM unit_outcomes WHERE resource=?
                AND ok=0 AND at>? AND blame IS NOT NULL GROUP BY blame""", (resource, now - BACKOFF_WINDOW_MS))}
            self._audit(now, "hub", "circuit_escalate", None, "hold",
                        {"resource": resource, "reopens": k + 1, "causes": causes})
        return min(COOLDOWN_MS * 2 ** min(k, 16), BACKOFF_MAX_MS)

    def circuit_alerts(self, now=None):
        """Resources escalated within the backoff window (for the console and HQ review)."""
        now = self._now() if now is None else now
        rows = self.db.execute("""SELECT json_extract(detail,'$.resource') r,max(json_extract(detail,'$.reopens')) n
            FROM audit WHERE op='circuit_escalate' AND at>? GROUP BY r ORDER BY r""", (now - BACKOFF_WINDOW_MS,))
        return [{"resource": r, "reopens": n} for r, n in rows]

    def blame_summary(self, unit=None):
        """Failures by attribution kept in unit_outcomes (last 24 hours; for the console and HQ review)."""
        q = "SELECT unit,blame,count(*) n FROM unit_outcomes WHERE ok=0"
        rows = self.db.execute(q + (" AND unit=?" if unit else "") + " GROUP BY unit,blame ORDER BY unit,blame",
                               (unit,) if unit else ()).fetchall()
        return [dict(r) for r in rows]

    # ---------- faults (isolation) ----------
    def _fault(self, now, unit, reason):
        """reason None = a success (resets the streak). FAULT_LIMIT in a row quarantines this unit only."""
        if reason is None:
            self.db.execute("UPDATE unit_faults SET consecutive=0 WHERE unit=?", (unit,))
            return
        self.db.execute("""INSERT INTO unit_faults VALUES(?,1,1,?) ON CONFLICT(unit) DO UPDATE SET
            consecutive=consecutive+1,total=total+1,last_reason=excluded.last_reason""", (unit, reason[:120]))
        n = self.db.execute("SELECT consecutive FROM unit_faults WHERE unit=?", (unit,)).fetchone()[0]
        link = self.links().get(unit)
        if n >= FAULT_LIMIT and link in ("connected", "paused"):
            version = self.db.execute("SELECT registry_version FROM unit_links WHERE unit=?", (unit,)).fetchone()[0]
            self._set_link(now, "hub", unit, "quarantined", version, "faults: " + reason[:80] + "; registry " + link)

    # ---------- reports (common data contract) ----------
    def report(self, principal, body, nonce, signature):
        """A unit's signed report under hq.report.v1. Returns 'stored' or 'duplicate'; raises on refusal.
        A refused report counts as a fault of the claimed unit only when the signer belongs to that unit."""
        identifier(principal)
        refusal = fault_unit = None
        result = "stored"
        with self.transaction():
            now = self._now()
            if self._uncontrolled():
                raise PermissionError("this DB needs a Hub connection")
            try:
                self._verify(now, principal, "report", body, nonce, signature, kinds=("ai", "service"))
            except PermissionError as error:
                refusal = str(error)
            except (TypeError, ValueError):
                refusal = "unreadable report"
            if refusal is None:
                who = self.db.execute("SELECT unit FROM principals WHERE id=?", (principal,)).fetchone()
                errors = validate_report(body)
                if errors:
                    refusal = "contract: " + "; ".join(errors)
                    fault_unit = who["unit"]
                elif body["unit"] != who["unit"]:
                    refusal = "signer does not belong to this unit"
                else:
                    closed = self._unit_closed(body["unit"])
                    if closed in ("unit disconnected", "unit quarantined", "unit not connected", "no units connected"):
                        refusal = closed  # paused units may still report what was done
                    elif body["at"] > now + AT_SKEW_MS:
                        refusal, fault_unit = "contract: at is in the future", body["unit"]
                if refusal is None:
                    digest = hashlib.sha256(canonical(body).encode()).hexdigest()
                    old = self.db.execute("SELECT digest FROM unit_reports WHERE unit=? AND run_id=?",
                                          (body["unit"], body["run_id"])).fetchone()
                    if old is not None and old[0] == digest:
                        result = "duplicate"
                    elif old is not None:
                        refusal, fault_unit = "run_id already used with a different report", body["unit"]
                    else:
                        self.db.execute("INSERT INTO unit_reports VALUES(?,?,?,?,?,?)",
                                        (body["unit"], body["run_id"], body["at"], canonical(body), digest, now))
                        self._audit(now, principal, "report", None, "allow", {"unit": body["unit"],
                                                                              "run_id": body["run_id"]})
            if refusal is not None:
                if refusal not in ("signature rejected", "nonce already used"):
                    self._audit(now, principal, "report", None, "deny", {"reason": refusal[:200]})
                if fault_unit is not None and self.links().get(fault_unit) is not None:
                    self._fault(now, fault_unit, "report refused")
        if refusal is not None:
            raise PermissionError(refusal)
        return result

    def reports(self, unit):
        return [json.loads(r["body"]) for r in self.db.execute(
            "SELECT body FROM unit_reports WHERE unit=? ORDER BY at,run_id", (unit,))]
