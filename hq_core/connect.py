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
from .router import Router

CONTRACT = "hq.report.v1"
REPORT_KEYS = {"contract", "unit", "run_id", "at", "state", "done", "todo", "blocked", "cost_usd", "evidence"}
REPORT_STATES = ("정상", "진행 중", "막힘")
MAX_TEXT = 160
MAX_EVIDENCE = 10
EVIDENCE_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,99}#\d{1,7}")  # fullmatch only
FAULT_LIMIT = 3
RECHECK_MS = 60_000  # a closed unit's waiting job is looked at again after this (never blocks other units)
MAX_AT = 2 ** 53
AT_SKEW_MS = 10 * 60_000  # a report may not claim a time further ahead than this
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
        if state in ("disconnected", "quarantined"):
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
        # use up claim()'s bounded candidate scan and starve other units.
        return """NOT EXISTS (SELECT 1 FROM authorizations a WHERE a.job=j.id AND coalesce(
            (SELECT l.state FROM unit_links l WHERE l.unit=a.unit),'none')!='connected')"""

    def _job_unit(self, job):
        a = self.db.execute("SELECT unit FROM authorizations WHERE job=?", (job,)).fetchone()
        return a["unit"] if a else None

    def _authorize_claim(self, row, worker, now):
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
        return super()._authorize_claim(row, worker, now)

    def _act_allowed(self, action, row, now):
        if not super()._act_allowed(action, row, now):
            return False
        if action == "renew":
            unit = self._job_unit(row["id"])
            # paused stops new work only; a running lease may finish (no lost lease, no frozen budget)
            return unit is None or self._unit_closed(unit) in (None, "unit paused")
        return True

    def _released(self, row, state, now, reason):
        was_running = row["state"] == "running"
        super()._released(row, state, now, reason)
        if was_running and state in ("retry_wait", "blocked"):
            unit = self._job_unit(row["id"])
            if unit is not None and self._unit_closed(unit) in ("unit disconnected", "unit quarantined"):
                # Work that was running at disconnect does not wait to run again later: drain it too.
                self._drain(now, unit, self.links()[unit])
        if not was_running or state not in ("succeeded", "failed", "retry_wait"):
            return  # cancels and blocks say nothing about the unit's health
        unit = self._job_unit(row["id"])
        if unit is not None:
            self._fault(now, unit, None if state == "succeeded" else "job " + ("failed" if state == "failed" else "retry"))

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
