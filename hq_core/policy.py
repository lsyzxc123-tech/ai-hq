"""Phase 2 control plane for the synthetic executor (Claude, 2026-12-06).

A Controller is a Queue that decides, deterministically and inside the same SQLite transaction as the
state change, whether work may be requested, approved, claimed and paid for.

- Principals are human, ai or service and belong to one unit (affiliate). Rights are explicit grants of
  (principal, unit, action, max_cost); nothing is inherited across units.
- Signed operations (policy, principals, grants, budgets, approvals, revocation, kill release, clock
  resume) carry an HMAC over a canonical message with a single-use nonce and the deployment's random
  instance id. Requests are signed by the requester's own key, so a caller cannot claim another identity. Verifier keys are given to the Controller by
  the trusted host process, never stored in the DB, and only human principals may sign. An AI principal
  can request work and pull the emergency stop, but cannot approve, grant or raise budgets.
- Every authorization is bound to the policy version and a digest of (unit, action, cost, payload).
  Changing either invalidates it. Approvals expire and are re-checked when the job is claimed.
- Budgets are per unit and calendar month (UTC). Claim reserves the declared cost atomically; completion
  settles the actual cost. Unknown cost, an overrun, or a lease lost before settlement freezes the unit
  until a signed reconcile, and the reservation keeps counting against the cap.
- The audit table is append-only (triggers) and hash-chained; verify_audit() detects edits and the
  head/count kept in control_state detects a truncated tail.
- Once enforce=1, a plain Queue on the same DB can no longer claim, act, resume or issue approvals.
"""
import hashlib
import hmac
import json
import os
import time

from .queue import Queue, identifier

REQUEST_KINDS = ("ai", "service", "human")
MAX_APPROVAL_MS = 7 * 86_400_000  # an approval lives at most a week of queue time
HQ_TOTAL = "_all"  # budget row for the whole HQ (all units together) per period
HQ_ONLY = ("policy", "budget", "reconcile", "release_kill", "resume_clock")  # HQ humans only


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def sign(key, op, args, nonce, instance):
    """Signature a trusted signer computes for a signed operation (helper for tools and tests).
    `instance` is the control plane's random id (Controller.instance), so a signature made for one
    deployment cannot be replayed on another built the same way."""
    return hmac.new(key, canonical({"op": op, "args": args, "nonce": nonce, "instance": instance}).encode(),
                    hashlib.sha256).hexdigest()


def _period(now_ms):
    return time.strftime("%Y-%m", time.gmtime(now_ms // 1000))


class Controller(Queue):
    controlled = True
    admin_ops = ("principal", "grant", "policy", "budget", "reconcile", "release_kill", "revoke", "resume_clock")
    hq_only = HQ_ONLY
    _report_cost = None
    _last_now = 0

    def __init__(self, directory, *, keys, owner, **kwargs):
        if not isinstance(keys, dict) or not all(isinstance(k, str) and isinstance(v, bytes) and len(v) >= 16
                                                  for k, v in keys.items()):
            raise ValueError("verifier keys must map principal ids to secrets of at least 16 bytes")
        self._keys = dict(keys)
        self._owner = identifier(owner)  # host config names the one principal allowed to bootstrap
        super().__init__(directory, **kwargs)
        if not self.guard:
            # A Controller must observe the clocks itself (the halt flag alone is not enough to keep
            # its own floor honest), so injecting a wall clock without a monotonic one is refused.
            self.db.close()
            raise ValueError("a Controller needs the clock guard: pass monotonic= with clock=")

    @property
    def instance(self):
        return self.db.execute("SELECT instance FROM control_state WHERE id=1").fetchone()[0]

    # ---------- audit ----------
    def _audit(self, now, actor, op, job, decision, detail):
        st = self.db.execute("SELECT audit_head,audit_count FROM control_state WHERE id=1").fetchone()
        body = canonical({"at": now, "actor": actor, "op": op, "job": job, "decision": decision,
                          "detail": detail, "prev": st["audit_head"]})
        digest = hashlib.sha256(body.encode()).hexdigest()
        self.db.execute("INSERT INTO audit(at,actor,op,job,decision,detail,prev,hash) VALUES(?,?,?,?,?,?,?,?)",
                        (now, actor, op, job, decision, canonical(detail), st["audit_head"], digest))
        self.db.execute("UPDATE control_state SET audit_head=?,audit_count=audit_count+1 WHERE id=1", (digest,))

    def verify_audit(self):
        """True only if every record chains to the previous one and the head/count match."""
        prev, count = "", 0
        for r in self.db.execute("SELECT * FROM audit ORDER BY id"):
            try:
                detail = json.loads(r["detail"])
            except (TypeError, ValueError):
                return False  # a record that does not parse is tampering, not a crash
            body = canonical({"at": r["at"], "actor": r["actor"], "op": r["op"], "job": r["job"],
                              "decision": r["decision"], "detail": detail, "prev": prev})
            if r["prev"] != prev or hashlib.sha256(body.encode()).hexdigest() != r["hash"]:
                return False
            prev, count = r["hash"], count + 1
        st = self.db.execute("SELECT audit_head,audit_count FROM control_state WHERE id=1").fetchone()
        return st["audit_head"] == prev and st["audit_count"] == count

    # ---------- signatures ----------
    def _verify(self, now, signer, op, args, nonce, signature, kinds=("human",)):
        """Check a signature by an active principal of `kinds` and burn the nonce.
        Raises PermissionError (audited) when invalid."""
        identifier(nonce)
        who = self.db.execute("SELECT * FROM principals WHERE id=?", (signer,)).fetchone()
        key = self._keys.get(signer)
        instance = self.instance
        good = (who is not None and who["active"] == 1 and who["kind"] in kinds and key is not None
                and instance != "" and isinstance(signature, str)
                and hmac.compare_digest(sign(key, op, args, nonce, instance), signature))
        if not good:
            self._audit(now, str(signer), op, None, "deny", {"reason": "bad signature or signer"})
            raise PermissionError("signature rejected")
        if self.db.execute("INSERT OR IGNORE INTO used_nonces VALUES(?,?,?)", (signer, nonce, now)).rowcount == 0:
            self._audit(now, signer, op, None, "deny", {"reason": "replayed nonce"})
            raise PermissionError("nonce already used")
        return who

    def _signed(self, signer, op, args, nonce, signature):
        """Run a signed operation. A denial is committed with its audit record and burnt nonce
        (operations check before they write), so a refused attempt cannot be replayed or hidden."""
        identifier(signer)  # bounded before anything is written to the audit
        denial = None
        with self.transaction():
            now = self._now()
            try:
                self._last_now = now
                who = self._verify(now, signer, op, args, nonce, signature)
                if op in self.hq_only and who["unit"] != "hq":
                    self._audit(now, who["id"], op, None, "deny", {"reason": "HQ only"})
                    raise PermissionError("only HQ may do this")
                return now, who, getattr(self, "_op_" + op)(now, who, **args)
            except PermissionError as error:
                denial = error
            except (ValueError, TypeError) as error:
                # Operations validate before they write, so committing keeps only the audit + burnt nonce.
                self._audit(now, str(signer), op, None, "deny", {"reason": "invalid: " + str(error)})
                denial = error
        raise denial

    def bootstrap(self, owner, unit):
        """First human owner on an empty control plane; turns enforcement on. Only possible once."""
        identifier(owner)
        identifier(unit)
        if owner != self._owner or owner not in self._keys:
            raise PermissionError("only the configured owner may bootstrap")
        with self.transaction():
            now = self._now()
            if self.db.execute("SELECT count(*) FROM principals").fetchone()[0]:
                raise PermissionError("already bootstrapped")
            self.db.execute("INSERT INTO principals VALUES(?,?,?,1,'hq')", (owner, "human", unit))
            self.db.execute("UPDATE control_state SET enforce=1,policy_version=1,policy=?,instance=? WHERE id=1",
                            (canonical({"approval_actions": [], "auto_limit": 0}), os.urandom(16).hex()))
            self._audit(now, owner, "bootstrap", None, "allow", {"unit": unit})

    # ---------- signed administration ----------
    def admin(self, signer, op, args, nonce, signature):
        if op not in self.admin_ops:
            raise ValueError("unknown operation")
        return self._signed(signer, op, args, nonce, signature)[2]

    def _admit_denial(self, unit, options):
        """Hook: why this unit may not get this new work now (None = may). Default: the unit-closed check."""
        return self._unit_closed(unit)

    def _unit_closed(self, unit):
        """Why a unit may not take new work now (Phase 5 hub: not connected). None = open."""
        return None

    def _owner_check(self, who, unit):
        # A human may administer its own unit; the HQ unit ('hq') administers every unit.
        if who["unit"] not in ("hq", unit):
            self._audit(self._last_now, who["id"], "admin", None, "deny", {"reason": "cross-unit", "unit": unit})
            raise PermissionError("signer may not administer this unit")

    def _op_principal(self, now, who, id, kind, unit, active=True):
        identifier(id), identifier(unit)
        if kind not in ("human", "ai", "service") or type(active) is not bool:
            raise ValueError("invalid principal")
        self._owner_check(who, unit)
        old = self.db.execute("SELECT * FROM principals WHERE id=?", (id,)).fetchone()
        reason = None
        if old is not None and old["kind"] != kind:
            reason = "kind cannot change"
        elif old is not None and who["unit"] != "hq" and old["unit"] != who["unit"]:
            reason = "cross-unit principal"
        elif who["unit"] != "hq" and (kind == "human" or unit == "hq"):
            reason = "only HQ manages human or HQ principals"
        elif (old is not None and who["unit"] != "hq" and old["managed_by"] == "hq"
              and (unit != old["unit"] or active and not old["active"])):
            reason = "set by HQ: a unit may only deactivate it"  # deactivating is the safe direction
        if reason:
            self._audit(now, who["id"], "principal", None, "deny", {"reason": reason, "id": id})
            raise PermissionError(reason)
        if id == who["id"]:
            self._audit(now, who["id"], "principal", None, "deny", {"reason": "self-change"})
            raise PermissionError("signer may not change itself")
        manager = "hq" if who["unit"] == "hq" or (old is not None and old["managed_by"] == "hq") else who["unit"]
        self.db.execute("""INSERT INTO principals VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE
            SET kind=excluded.kind,unit=excluded.unit,active=excluded.active,managed_by=excluded.managed_by""",
                        (id, kind, unit, int(active), manager))
        if old is not None and old["unit"] != unit:
            # Rights do not travel with a principal moved to another unit.
            self.db.execute("DELETE FROM grants WHERE principal=?", (id,))
        self._audit(now, who["id"], "principal", None, "allow", {"id": id, "kind": kind, "unit": unit,
                                                                 "active": active})

    def _op_grant(self, now, who, principal, unit, action, max_cost):
        identifier(principal), identifier(unit), identifier(action)
        if type(max_cost) is not int or max_cost < -1:
            raise ValueError("invalid grant")
        self._owner_check(who, unit)
        if principal == who["id"]:
            self._audit(now, who["id"], "grant", None, "deny", {"reason": "self-grant"})
            raise PermissionError("signer may not grant itself")
        if action == "approve" and who["unit"] != "hq":
            self._audit(now, who["id"], "grant", None, "deny", {"reason": "approve rights are HQ-only"})
            raise PermissionError("only HQ grants approve rights")
        target = self.db.execute("SELECT * FROM principals WHERE id=?", (principal,)).fetchone()
        if target is None:
            raise ValueError("unknown principal")
        old = self.db.execute("SELECT * FROM grants WHERE principal=? AND unit=? AND action=?",
                              (principal, unit, action)).fetchone()
        reason = None
        if who["unit"] != "hq" and target["unit"] != who["unit"]:
            reason = "unit may only grant its own principals"
        elif who["unit"] != "hq" and old is not None and old["granter_unit"] == "hq" and max_cost >= old["max_cost"]:
            reason = "set by HQ: a unit may only lower it"  # lowering or revoking is the safe direction
        if reason:
            self._audit(now, who["id"], "grant", None, "deny", {"reason": reason, "principal": principal})
            raise PermissionError(reason)
        # A revoke (-1) stays as a tombstone so a lower level cannot quietly re-add what HQ removed.
        keep_hq = old is not None and old["granter_unit"] == "hq" and who["unit"] != "hq"
        self.db.execute("""INSERT INTO grants VALUES(?,?,?,?,?,?) ON CONFLICT(principal,unit,action)
            DO UPDATE SET max_cost=excluded.max_cost,granted_by=excluded.granted_by,granter_unit=excluded.granter_unit""",
                        (principal, unit, action, max_cost, old["granted_by"] if keep_hq else who["id"],
                         "hq" if keep_hq else who["unit"]))
        self._audit(now, who["id"], "grant", None, "allow", {"principal": principal, "unit": unit,
                                                             "action": action, "max_cost": max_cost})

    def _op_policy(self, now, who, approval_actions, auto_limit):
        if (not isinstance(approval_actions, list) or type(auto_limit) is not int or auto_limit < 0):
            raise ValueError("invalid policy")
        for action in approval_actions:
            identifier(action)
        doc = canonical({"approval_actions": sorted(set(approval_actions)), "auto_limit": auto_limit})
        self.db.execute("UPDATE control_state SET policy=?,policy_version=policy_version+1 WHERE id=1", (doc,))
        version = self.db.execute("SELECT policy_version FROM control_state WHERE id=1").fetchone()[0]
        self._audit(now, who["id"], "policy", None, "allow", {"version": version, "policy": json.loads(doc)})

    def _op_budget(self, now, who, unit, period, cap):
        identifier(unit)
        if type(cap) is not int or cap < 0 or not isinstance(period, str) or len(period) != 7:
            raise ValueError("invalid budget")
        self._owner_check(who, unit)
        self.db.execute("""INSERT INTO unit_budgets(unit,period,cap) VALUES(?,?,?) ON CONFLICT(unit,period)
            DO UPDATE SET cap=excluded.cap""", (unit, period, cap))
        self._audit(now, who["id"], "budget", None, "allow", {"unit": unit, "period": period, "cap": cap})
        self._requeue_unit(now, unit)

    def _op_reconcile(self, now, who, job, generation, actual):
        """Human settles an unknown/overrun reservation with the confirmed cost and unfreezes the unit."""
        if type(actual) is not int or actual < 0:
            raise ValueError("invalid actual cost")
        r = self.db.execute("SELECT * FROM reservations WHERE job=? AND generation=? AND state='unknown'",
                            (job, generation)).fetchone()
        if r is None:
            raise ValueError("no unknown reservation")
        self._owner_check(who, r["unit"])
        self.db.execute("UPDATE reservations SET state='settled',actual=? WHERE job=? AND generation=?",
                        (actual, job, generation))
        self.db.execute("UPDATE unit_budgets SET reserved=reserved-?,spent=spent+? WHERE unit=? AND period=?",
                        (r["amount"], actual, r["unit"], r["period"]))
        if not self.db.execute("SELECT 1 FROM reservations WHERE unit=? AND state='unknown'", (r["unit"],)).fetchone():
            self.db.execute("UPDATE unit_budgets SET frozen=NULL WHERE unit=?", (r["unit"],))
        self._audit(now, who["id"], "reconcile", job, "allow", {"generation": generation, "actual": actual})
        self._requeue_unit(now, r["unit"])

    def _requeue_unit(self, now, unit):
        """After a budget change or reconcile, authorized jobs that were held at claim may try again."""
        # Only jobs held by a budget check: a job blocked for any other reason (an unconfirmed external
        # effect, a lost lease, a legacy hold) is never released by a budget or reconcile operation.
        rows = self.db.execute("""SELECT j.* FROM jobs j JOIN authorizations a ON a.job=j.id
            WHERE (a.unit=? OR ?=?) AND a.state='authorized' AND a.held='budget' AND j.state='blocked'""",
                               (unit, unit, HQ_TOTAL)).fetchall()
        for row in rows:
            self.db.execute("UPDATE authorizations SET held=NULL WHERE job=?", (row["id"],))
            self._release(row, "queued", now, "requeued")

    def _freeze(self, unit, period, why):
        self.db.execute("""INSERT INTO unit_budgets(unit,period,cap,frozen) VALUES(?,?,0,?)
            ON CONFLICT(unit,period) DO UPDATE SET frozen=coalesce(frozen,excluded.frozen)""", (unit, period, why))

    def _op_release_kill(self, now, who):
        self.db.execute("UPDATE control_state SET kill_reason=NULL,kill_by=NULL,kill_at=NULL WHERE id=1")
        self._audit(now, who["id"], "release_kill", None, "allow", {})

    def _op_resume_clock(self, now, who, request):
        """Signed (HQ) resume after a clock anomaly; see Queue.resume_clock for what it reconciles."""
        identifier(request)
        done = self._resume_clock(now, request)
        self._audit(now, who["id"], "resume_clock", None, "allow" if done else "noop", {"request": request})
        return done

    def resume_clock(self, request):
        raise PermissionError("use a signed resume_clock (HQ)")

    def _op_revoke(self, now, who, job):
        a = self.db.execute("SELECT * FROM authorizations WHERE job=?", (job,)).fetchone()
        if a is None:
            raise ValueError("unknown job")
        self._owner_check(who, a["unit"])
        self.db.execute("UPDATE authorizations SET state='revoked' WHERE job=?", (job,))
        row = self.db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
        if row["state"] == "running":
            self.db.execute("""INSERT INTO task_options(job,cancel_requested) VALUES(?,1)
                ON CONFLICT(job) DO UPDATE SET cancel_requested=1""", (job,))
        elif row["state"] in ("queued", "retry_wait", "blocked"):
            self._release(row, "cancelled", now, "revoked")
        self._audit(now, who["id"], "revoke", job, "allow", {})

    # ---------- emergency stop ----------
    def kill(self, actor, reason):
        """Any active principal may stop everything (the safe direction). Release needs an HQ signature."""
        identifier(actor)
        identifier(reason)
        with self.transaction():
            now = self._now()
            who = self.db.execute("SELECT * FROM principals WHERE id=? AND active=1", (actor,)).fetchone()
            if who is None:
                self._audit(now, actor, "kill", None, "deny", {"reason": "unknown principal"})
                return False
            self.db.execute("UPDATE control_state SET kill_reason=?,kill_by=?,kill_at=? WHERE id=1 AND kill_at IS NULL",
                            (reason, actor, now))
            self._audit(now, actor, "kill", None, "allow", {"reason": reason})
            return True

    def _killed(self):
        return self.db.execute("SELECT kill_at FROM control_state WHERE id=1").fetchone()[0] is not None

    # ---------- requests and approvals ----------
    def _policy(self):
        st = self.db.execute("SELECT policy,policy_version FROM control_state WHERE id=1").fetchone()
        return json.loads(st["policy"]), st["policy_version"]

    def _digest(self, unit, action, cost, payload, job=None):
        doc = {"unit": unit, "action": action, "cost": cost, "payload": payload}
        bound = self._bound(job) if job is not None else None
        if bound:
            doc["bound"] = bound  # e.g. the routed model resource (Phase 3): switching it changes the digest
        return hashlib.sha256(canonical(doc).encode()).hexdigest()

    # ---------- extension hooks (Phase 3 router) ----------
    def _bound(self, job):
        """Extra facts bound into the job's authorization digest."""
        return None

    def _extra_needs(self, job):
        """True when this job needs a human approval regardless of the policy thresholds."""
        return False

    def _approver_ok(self, approver, unit, cost):
        p = self.db.execute("SELECT * FROM principals WHERE id=? AND active=1 AND kind='human'", (approver,)).fetchone()
        return p is not None and (p["unit"] == "hq" or self._grant_ok(approver, unit, "approve", cost))

    def _made_by(self, signer, requester, unit, action):
        p = self.db.execute("SELECT managed_by FROM principals WHERE id=?", (requester,)).fetchone()
        g = self.db.execute("SELECT granted_by FROM grants WHERE principal=? AND unit=? AND action=?",
                            (requester, unit, action)).fetchone()
        audit = self.db.execute("""SELECT 1 FROM audit WHERE actor=? AND decision='allow' AND (
            (op='principal' AND json_extract(detail,'$.id')=?) OR
            (op='grant' AND json_extract(detail,'$.principal')=? AND json_extract(detail,'$.unit')=?
             AND json_extract(detail,'$.action')=?))""", (signer, requester, requester, unit, action)).fetchone()
        return (g is not None and g["granted_by"] == signer) or audit is not None or p is None

    def _grant_ok(self, principal, unit, action, cost):
        g = self.db.execute("""SELECT g.max_cost FROM grants g JOIN principals p ON p.id=g.principal
            WHERE g.principal=? AND g.unit=? AND g.action=? AND p.active=1""", (principal, unit, action)).fetchone()
        return g is not None and cost <= g["max_cost"]

    @staticmethod
    def request_args(key, payload, unit, action, cost, **options):
        """What a requester signs (op 'request'), job options (priority, depends_on, max_attempts) included."""
        if "depends_on" in options:
            options["depends_on"] = sorted(options["depends_on"])
        return {"key": key, "payload": payload, "unit": unit, "action": action, "cost": cost, "options": options}

    def request(self, key, payload, *, requester, unit, action, cost, nonce, signature, **options):
        """Submit work on behalf of a principal, who proves its identity by signing request_args() with
        its own key (any kind; keys are configured by the trusted host). Returns (job, 'authorized'|
        'pending') or raises PermissionError."""
        if type(cost) is not int or cost < 0:
            raise ValueError("cost must be a non-negative integer (smallest currency unit)")
        args = self.request_args(key, payload, unit, action, cost, **options)
        return self._admit(key, payload, requester, unit, action, options, "request", args, nonce, signature,
                           lambda now: cost)

    def _plan_bind(self, now, job):
        """Hook, inside the authorization transaction before the digest is computed."""

    def _admit(self, key, payload, requester, unit, action, options, op, args, nonce, signature, plan):
        identifier(unit), identifier(action), identifier(requester), identifier(key)
        if unit.startswith("_"):
            raise ValueError("reserved unit name")
        denial = cost = None
        with self.transaction():
            now = self._now()
            if self._uncontrolled():
                raise PermissionError("this DB needs a Router connection")
            try:
                self._verify(now, requester, op, args, nonce, signature, kinds=REQUEST_KINDS)
            except PermissionError as error:
                denial = str(error)
            if denial:
                pass
            elif self._killed():
                denial = "emergency stop engaged"
            elif self._admit_denial(unit, options):
                denial = self._admit_denial(unit, options)  # Phase 5 hub: closed unit, cross-unit dependency
            else:
                try:
                    cost = plan(now)  # the declared cost, or the router's estimate for the chosen resource
                except PermissionError as error:
                    denial = str(error)
            if denial is None and not self._grant_ok(requester, unit, action, cost):
                denial = "no grant for unit/action/cost"
            if denial and denial not in ("signature rejected", "nonce already used"):  # those are audited
                self._audit(now, requester, "request", None, "deny", {"unit": unit, "action": action,
                                                                      "cost": cost, "reason": denial})
        if denial:
            raise PermissionError(denial)
        self._admitting = True
        try:
            job = self.submit(key, payload, **options)
        finally:
            self._admitting = False
        with self.transaction():
            now = self._now()
            policy, version = self._policy()
            self._plan_bind(now, job)
            digest = self._digest(unit, action, cost, payload, job)
            old = self.db.execute("SELECT * FROM authorizations WHERE job=?", (job,)).fetchone()
            if old is not None:
                if (old["requester"], old["unit"], old["action"], old["cost"], old["digest"]) != (
                        requester, unit, action, cost, digest):
                    raise ValueError("idempotency key conflict")
                return job, old["state"]
            row = self.db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
            needs = action in policy["approval_actions"] or cost > policy["auto_limit"] or self._extra_needs(job)
            if row["attempt"] > 0 and row["state"] not in ("succeeded", "failed", "cancelled"):
                # A job that already ran before enforcement has an unconfirmed external effect:
                # only a human approval may let it run again.
                needs = True
            state = "pending" if needs else "authorized"
            self.db.execute("""INSERT INTO authorizations(job,requester,unit,action,cost,digest,policy_version,state)
                VALUES(?,?,?,?,?,?,?,?)""", (job, requester, unit, action, cost, digest, version, state))
            if needs and row["state"] in ("queued", "retry_wait"):
                self._release(row, "blocked", now, "approval required")
            elif not needs and row["state"] == "blocked" and row["attempt"] == 0:
                self._release(row, "queued", now, "authorized")  # orphan held before its authorization
            self._audit(now, requester, "request", job, "pending" if needs else "allow",
                        {"unit": unit, "action": action, "cost": cost, "digest": digest, "policy": version})
            return job, state

    def approve(self, signer, job, expires, nonce, signature):
        """Human approval bound to the job's digest, policy version and an expiry (queue time, ms)."""
        a = self.db.execute("SELECT digest FROM authorizations WHERE job=?", (job,)).fetchone()
        if a is None:
            raise ValueError("unknown job")
        args = {"job": job, "digest": a["digest"], "policy_version": self._policy()[1], "expires": expires}
        return self._signed(signer, "approve", args, nonce, signature)[2]

    def _op_approve(self, now, who, job, digest, policy_version, expires):
        a = self.db.execute("SELECT * FROM authorizations WHERE job=?", (job,)).fetchone()
        _, version = self._policy()
        reason = None
        if a["state"] != "pending":
            reason = "not awaiting approval"
        elif a["requester"] == who["id"]:
            reason = "self-approval"
        elif self.db.execute("SELECT state FROM jobs WHERE id=?", (job,)).fetchone()[0] == "running":
            reason = "job still running under a lease taken before this approval"
        elif a["digest"] != digest or policy_version != version:
            reason = "target or policy changed"
        elif self._halted():
            reason = "clock halted"
        elif type(expires) is not int or expires <= now or expires > now + MAX_APPROVAL_MS:
            reason = "expiry outside (now, now + 7 days]"
        elif not self._approver_ok(who["id"], a["unit"], a["cost"]):
            reason = "signer lacks approve grant for unit/cost"
        elif who["unit"] != "hq" and self._made_by(who["id"], a["requester"], a["unit"], a["action"]):
            reason = "approver created or granted the requester"  # two people, not one person twice
        if reason:
            self._audit(now, who["id"], "approve", job, "deny", {"reason": reason})
            raise PermissionError(reason)
        self.db.execute("""UPDATE authorizations SET state='authorized',approver=?,approval=?,expires=?,
            policy_version=? WHERE job=?""", (who["id"], digest, expires, version, job))
        row = self.db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
        if row["state"] == "blocked":
            self._release(row, "queued", now, "approved")
        self._audit(now, who["id"], "approve", job, "allow", {"expires": expires})
        return True

    # ---------- execution-time enforcement (hooks from Queue) ----------
    def _deny_claim(self, row, now, reason, auth_state=None):
        if auth_state:
            self.db.execute("UPDATE authorizations SET state=? WHERE job=?", (auth_state, row["id"]))
        held = "budget" if reason.startswith(("budget", "no budget")) else None
        self.db.execute("UPDATE authorizations SET held=? WHERE job=?", (held, row["id"]))
        self._release(row, "blocked", now, "policy: " + reason)
        self._audit(now, "engine", "claim", row["id"], "deny", {"reason": reason})
        return reason

    def _still_auto(self, a):
        policy, _ = self._policy()
        return a["approver"] is None and not (a["action"] in policy["approval_actions"]
                                              or a["cost"] > policy["auto_limit"] or self._extra_needs(a["job"]))

    def _authorize_claim(self, row, worker, now):
        if self._killed():
            return "killed"  # leave the job as it is; nothing is claimed while stopped
        a = self.db.execute("SELECT * FROM authorizations WHERE job=?", (row["id"],)).fetchone()
        if a is None:
            return self._deny_claim(row, now, "no authorization")
        if a["state"] != "authorized":
            return self._deny_claim(row, now, "authorization " + a["state"])
        _, version = self._policy()
        payload = json.loads(row["payload"])
        if a["policy_version"] != version:
            if self._still_auto(a):
                # Auto-authorized and still automatic under the new policy: re-bind and go on.
                self.db.execute("UPDATE authorizations SET policy_version=? WHERE job=?", (version, row["id"]))
            else:
                # Re-bind to the current policy and ask for a new approval under it.
                self.db.execute("UPDATE authorizations SET policy_version=?,expires=NULL,approver=NULL WHERE job=?",
                                (version, row["id"]))
                return self._deny_claim(row, now, "policy changed", "pending")
        if self._digest(a["unit"], a["action"], a["cost"], payload, row["id"]) != a["digest"]:
            return self._deny_claim(row, now, "target changed", "denied")
        if a["expires"] is not None and a["expires"] <= now:
            return self._deny_claim(row, now, "approval expired", "pending")
        if not self._grant_ok(a["requester"], a["unit"], a["action"], a["cost"]):
            return self._deny_claim(row, now, "grant withdrawn", "denied")
        if a["approver"] is not None and not self._approver_ok(a["approver"], a["unit"], a["cost"]):
            return self._deny_claim(row, now, "approver no longer valid", "pending")
        frozen = self.db.execute("SELECT frozen FROM unit_budgets WHERE unit=? AND frozen IS NOT NULL LIMIT 1",
                                 (a["unit"],)).fetchone()
        if frozen:
            return self._deny_claim(row, now, "budget frozen: " + frozen[0])
        period = _period(now)
        b = self.db.execute("SELECT * FROM unit_budgets WHERE unit=? AND period=?", (a["unit"], period)).fetchone()
        if a["cost"] > 0 and b is None:
            return self._deny_claim(row, now, "no budget for period")
        if b is not None and b["frozen"]:
            return self._deny_claim(row, now, "budget frozen: " + b["frozen"])
        if b is not None and b["reserved"] + b["spent"] + a["cost"] > b["cap"]:
            return self._deny_claim(row, now, "budget exceeded")
        total = self.db.execute("SELECT cap FROM unit_budgets WHERE unit=? AND period=?", (HQ_TOTAL, period)).fetchone()
        if total is not None and a["cost"] > 0:
            used = self.db.execute("""SELECT coalesce(sum(reserved+spent),0) FROM unit_budgets
                WHERE period=? AND unit!=?""", (period, HQ_TOTAL)).fetchone()[0]
            if used + a["cost"] > total["cap"]:
                return self._deny_claim(row, now, "budget exceeded (HQ total)")
        if b is not None:
            self.db.execute("UPDATE unit_budgets SET reserved=reserved+? WHERE unit=? AND period=?",
                            (a["cost"], a["unit"], period))
        self._pending_reservation = (a["unit"], period, a["cost"] if b is not None else 0)
        return None

    def _claimed(self, job, generation, now):
        unit, period, amount = self._pending_reservation
        self.db.execute("INSERT INTO reservations VALUES(?,?,?,?,?,NULL,'reserved')",
                        (job, generation, unit, period, amount))
        self._audit(now, "engine", "claim", job, "allow", {"generation": generation, "reserved": amount})

    def _expired_state(self, row, default):
        # A lost lease of controlled work has an unconfirmed external effect: never auto-retry it.
        if self.db.execute("SELECT 1 FROM authorizations WHERE job=?", (row["id"],)).fetchone():
            return "blocked"
        return default

    def _released(self, row, state, now, reason):
        r = self.db.execute("SELECT * FROM reservations WHERE job=? AND generation=? AND state='reserved'",
                            (row["id"], row["attempt"])).fetchone()
        if row["state"] != "running":
            return
        if r is None:
            cost = self._report_cost
            a = self.db.execute("SELECT unit FROM authorizations WHERE job=?", (row["id"],)).fetchone()
            if (a is not None and (cost is None or cost > 0)) or (a is None and cost):
                # A lease that never reserved budget (taken before enforcement) ended with a cost that
                # nothing settles: freeze the unit until HQ reconciles.
                unit = a["unit"] if a else "unassigned"
                self.db.execute("INSERT OR IGNORE INTO reservations VALUES(?,?,?,?,?,?,'unknown')",
                                (row["id"], row["attempt"], unit, _period(now), 0, cost))
                self._freeze(unit, _period(now), "unreserved cost")
                self._audit(now, "engine", "settle", row["id"], "hold", {"actual": cost, "frozen": "unreserved cost"})
            return
        if state == "succeeded" or (state in ("retry_wait", "failed") and self._report_cost is not None):
            # A worker that reports the actual cost of a failed attempt settles it like a success;
            # an overrun still freezes the unit (see _settle).
            self._settle(row, r, now)
            return
        # Lost lease, clock reconcile, failure or cancel before a confirmed cost: the money may be spent.
        self.db.execute("UPDATE reservations SET state='unknown' WHERE job=? AND generation=?",
                        (row["id"], row["attempt"]))
        self._freeze(r["unit"], r["period"], "unknown cost")
        self.db.execute("UPDATE authorizations SET state='pending',expires=NULL WHERE job=? AND state='authorized'",
                        (row["id"],))
        self._audit(now, "engine", "release", row["id"], "hold", {"state": state, "reason": reason,
                                                                  "reservation": "unknown"})

    def act(self, claim, action, result=None, *, cost=None):
        """Like Queue.act; 'complete' reports the actual cost (int) or None when it is unknown.
        Settlement happens in the same transaction as the completion."""
        if cost is not None and (type(cost) is not int or cost < 0):
            raise ValueError("invalid cost")
        self._report_cost = cost
        try:
            return super().act(claim, action, result)
        finally:
            self._report_cost = None

    def _act_allowed(self, action, row, now):
        """Renewal re-checks the stop and the authorization, so withdrawn rights end the run at the
        next checkpoint (the lease then expires and the job is held, never auto-retried)."""
        if action != "renew":
            return True
        if self._killed():
            return False
        a = self.db.execute("SELECT * FROM authorizations WHERE job=?", (row["id"],)).fetchone()
        if a is None:
            return False  # a lease taken before enforcement is not extended; it expires and is held
        return (a["state"] == "authorized" and (a["policy_version"] == self._policy()[1] or self._still_auto(a))
                and (a["expires"] is None or a["expires"] > now)
                and self._grant_ok(a["requester"], a["unit"], a["action"], a["cost"])
                and (a["approver"] is None or self._approver_ok(a["approver"], a["unit"], a["cost"])))

    def _settle(self, row, r, now):
        cost = self._report_cost
        job, generation = row["id"], row["attempt"]
        if cost is None or cost > r["amount"]:
            frozen = "unknown cost" if cost is None else "overrun"
            self.db.execute("UPDATE reservations SET state='unknown',actual=? WHERE job=? AND generation=?",
                            (cost, job, generation))
            self._freeze(r["unit"], r["period"], frozen)
            self._audit(now, "engine", "settle", job, "hold", {"reserved": r["amount"], "actual": cost,
                                                               "frozen": frozen})
        else:
            self.db.execute("UPDATE reservations SET state='settled',actual=? WHERE job=? AND generation=?",
                            (cost, job, generation))
            self.db.execute("UPDATE unit_budgets SET reserved=reserved-?,spent=spent+? WHERE unit=? AND period=?",
                            (r["amount"], cost, r["unit"], r["period"]))
            self._audit(now, "engine", "settle", job, "allow", {"reserved": r["amount"], "actual": cost})

    def resume(self, request, job, version):
        raise PermissionError("use approve(): controlled jobs need a signed approval")

    def cancel(self, job):
        raise PermissionError("use a signed revoke")

    def request_cancel(self, job):
        raise PermissionError("use a signed revoke")

    def add_dependency(self, job, parent):
        raise PermissionError("dependencies are fixed at request time")

    def _clock_reconciled(self, now):
        # Approvals were judged against a suspect clock: every one goes back to pending.
        n = self.db.execute("""UPDATE authorizations SET state='pending',expires=NULL
            WHERE approver IS NOT NULL AND state='authorized'""").rowcount
        self._audit(now, "engine", "clock_reconcile", None, "hold", {"approvals_reset": n})

    def budget(self, unit, period):
        r = self.db.execute("SELECT * FROM unit_budgets WHERE unit=? AND period=?", (unit, period)).fetchone()
        return None if r is None else dict(r)
