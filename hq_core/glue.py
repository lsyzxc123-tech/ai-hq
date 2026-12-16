"""Operating glue G1~G8 (docs/OPS_GLUE_DESIGN.md), synthetic only: nothing here is connected to an operating queue,
ledger, model or server. It calls the existing parts and adds only the order and the refusals between them:

  G1 record first (the ledger error is not swallowed) · G2 the Hub takes work only after the ledger claim ·
  G3 one full fingerprint (the ledger SHA is its first 40 characters, a record key, never what is verified) ·
  G4 a refusal before the run closes the attempt as not started; an unknown outcome never does ·
  G5 success is reported only after every check passed · G6 conditions are checked again just before the runner takes
  the job · G7 an unknown outcome is never run again before a human settles it · G8 one runner per task kind,
  enforced where the runner takes work (`Hub.boundary`), not only inside this function.

The ledger module is passed in (no import of dashboard/): it must offer claim/claim_at, finish, read, verify.
Limit: a process that holds the Hub object can still call claim directly or unset `boundary`; only host-level
separation (the C2 `keys` check) closes that.
"""

class NotExecuted(Exception):
    """A runner raises this when it is certain nothing external happened. Any other exception = unknown outcome."""


class RunnerTable:
    """G8: one runner per task kind. A move is retire → register, never two at once."""

    def __init__(self):
        self.by_kind = {}

    def register(self, kind, runner):
        cur = self.by_kind.get(kind)
        if cur not in (None, runner):
            raise PermissionError("kind %s is already run by %s" % (kind, cur))
        self.by_kind[kind] = runner

    def retire(self, kind, runner):
        if self.by_kind.get(kind) == runner:
            del self.by_kind[kind]

    def allowed(self, kind, runner):
        return self.by_kind.get(kind) == runner


class Run:
    """What the glue needs to know about one approved task."""

    def __init__(self, task, job, target, sha, fingerprint, estimate_usd, kind="publish"):
        self.task, self.job, self.target, self.sha = task, job, target, sha
        self.fingerprint, self.estimate_usd, self.kind = fingerprint, estimate_usd, kind
        self.attempt = self.claim = None
        self.status, self.why = "APPROVED", ""


class Glue:
    def __init__(self, hub, ledger, ledger_path, runners, now=None):
        self.hub, self.ledger, self.path, self.runners, self.now = hub, ledger, ledger_path, runners, now
        self._permit = set()                 # jobs the glue has cleared for exactly one claim
        hub.boundary = self._boundary

    # ---- G8 ----
    def _boundary(self, job, worker):
        return None if job in self._permit else "not through the glue"

    def _open_attempt(self, run):
        rows = [r for r in self.ledger.read(self.path) if r.get("kind") == "실행" and r.get("task") == run.task
                and r.get("attempt") == run.attempt]
        return bool(rows) and rows[-1].get("state") == "RUNNING"

    def boundary_ok(self, run, runner):
        if not self.runners.allowed(run.kind, runner):
            return False, "runner not registered for this kind"
        if not self._open_attempt(run):
            return False, "no open attempt in the ledger"
        return True, ""

    # ---- G3 ----
    def full_digest(self, job):
        row = self.hub.db.execute("SELECT digest FROM authorizations WHERE job=?", (job,)).fetchone()
        return row[0] if row else None

    def _at(self):
        return None if self.now is None else self.now().strftime("%Y-%m-%dT%H:%M:%SZ")

    def _close(self, run, state, why):
        try:
            self.ledger.finish(run.task, run.attempt, state, run.target, run.sha, why[:60], path=self.path, at=self._at())
            return True
        except (self.ledger.LedgerError, OSError):
            return False

    def execute(self, run, runner, worker, work, between=None):
        """One attempt by `runner`, which holds Hub worker session `worker`. `work(claim)` → (int result, cost, calls) and may raise NotExecuted."""
        if self.full_digest(run.job) != run.fingerprint:                         # G3
            run.status, run.why = "REFUSED", "full fingerprint differs"
            return run
        used = {r.get("attempt") for r in self.ledger.read(self.path) if r.get("kind") == "실행" and r.get("task") == run.task}
        run.attempt = "%s-a%d" % (run.task, len(used) + 1)
        args = (run.task, run.target, run.sha, run.attempt, run.estimate_usd)
        ok, why = self.ledger.claim(*args, path=self.path) if self.now is None else \
            self.ledger.claim_at(*args, self.now(), path=self.path)              # G1·G2: record first, ledger claim
        if not ok:
            run.status, run.why = "REFUSED", why
            return run
        if between:
            between()                                                            # (test hook) conditions change here
        ok, why = self.boundary_ok(run, runner)                                  # G8 inside the glue
        if not ok:
            self._close(run, "FAILED", "boundary refused (not started)")        # G4
            run.status, run.why = "BOUNDARY_REFUSED", why
            return run
        self._permit.add(run.job)       # one claim at a time per Glue (single caller by contract; no threads here)
        try:
            c = self.hub.claim(worker)                                           # G6: the Hub re-checks everything now
        except (TimeoutError, OSError) as error:                                 # G7: no answer = unknown
            run.status, run.why = "UNKNOWN_OUTCOME", type(error).__name__
            return run
        finally:
            self._permit.discard(run.job)
        if c is None or c[0] != run.job:                                         # a clear refusal: not started
            if c is not None:
                self.hub.act(c, "block")
            self._close(run, "FAILED", "hub refused (not started)")              # G4
            run.status, run.why = "NOT_STARTED", "the Hub did not take the job"
            return run
        run.claim = c
        try:
            result, cost, calls = work(c)
        except NotExecuted as error:
            self.hub.act(c, "fail", cost=0, calls=0)
            self._close(run, "FAILED", "not executed: %s" % error)
            run.status, run.why = "NOT_STARTED", str(error)
            return run
        except BaseException as error:                                           # G7: the effect may have happened
            self.hub.act(c, "block")                                             # blocked: never retried by itself
            run.status, run.why = "UNKNOWN_OUTCOME", type(error).__name__        # ledger stays RUNNING
            if not isinstance(error, Exception):                                 # KeyboardInterrupt / SystemExit: record, then let it end the process
                raise
            return run
        self.hub.act(c, "complete", result, cost=cost, calls=calls)
        run.status = "EXECUTED"
        return run

    # ---- G5 ----
    def checks(self, run, expect_result):
        """The checks that must all hold before success is written or reported."""
        db = self.hub.db
        job = db.execute("SELECT state FROM jobs WHERE id=?", (run.job,)).fetchone()
        res = db.execute("SELECT value FROM results WHERE job=?", (run.job,)).fetchone()
        rsv = db.execute("SELECT state FROM reservations WHERE job=? ORDER BY generation DESC LIMIT 1", (run.job,)).fetchone()
        return {"hub audit chain": bool(self.hub.verify_audit()), "ledger chain": bool(self.ledger.verify(self.path)[0]),
                "job succeeded": bool(job and job[0] == "succeeded"), "settled": bool(rsv and rsv[0] == "settled"),
                "result": bool(res and res[0] == expect_result)}

    def finish(self, run, expect_result, report):
        """Write COMPLETED and call report() only if every check passed; otherwise leave the attempt open."""
        if run.status != "EXECUTED":                                             # once: a second call must not report again or overwrite
            run.why = "finish needs an EXECUTED run, not %s" % run.status
            return run
        bad = [k for k, v in self.checks(run, expect_result).items() if not v]
        if bad:
            run.status, run.why = "UNVERIFIED", ", ".join(bad)
            return run
        try:
            self.ledger.finish(run.task, run.attempt, "COMPLETED", run.target, run.sha, "done", path=self.path,
                               at=self._at())
        except (self.ledger.LedgerError, OSError) as error:
            run.status, run.why = "UNVERIFIED", "completion not recorded: %s" % type(error).__name__
            return run
        report(run)
        run.status = "REPORTED"
        return run
