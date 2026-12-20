"""Each Queue owns one SQLite connection. Use a directory on a verified local volume (Windows fixed or Linux ext4/xfs)."""
import os
import json
import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

SCHEMA = (
    """CREATE TABLE jobs (
        id INTEGER PRIMARY KEY, request_key TEXT NOT NULL UNIQUE, payload TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('queued','running','retry_wait','succeeded','failed','cancelled','blocked')),
        due INTEGER NOT NULL, attempt INTEGER NOT NULL DEFAULT 0,
        worker TEXT, expires INTEGER,
        CHECK ((state='running') = (worker IS NOT NULL)),
        CHECK ((state='running') = (expires IS NOT NULL)))""",
    "CREATE INDEX ready_jobs ON jobs(state,due,id)",
    """CREATE TABLE events (id INTEGER PRIMARY KEY, job INTEGER NOT NULL REFERENCES jobs,
        previous TEXT, state TEXT NOT NULL, generation INTEGER NOT NULL, at INTEGER NOT NULL, reason TEXT NOT NULL)""",
    "CREATE TABLE results (job INTEGER PRIMARY KEY REFERENCES jobs, value INTEGER NOT NULL)",
    "CREATE TABLE clock_floor (last_ms INTEGER NOT NULL)",
    "INSERT INTO clock_floor VALUES (0)",
)


TASK_SCHEMA = (
    """CREATE TABLE task_options (job INTEGER PRIMARY KEY REFERENCES jobs,
        priority INTEGER NOT NULL DEFAULT 0 CHECK(priority BETWEEN 0 AND 9),
        cancel_requested INTEGER NOT NULL DEFAULT 0 CHECK(cancel_requested IN (0,1)))""",
    """CREATE TABLE dependencies (job INTEGER NOT NULL REFERENCES jobs, parent INTEGER NOT NULL REFERENCES jobs,
        PRIMARY KEY(job,parent), CHECK(job != parent))""",
    "CREATE INDEX dependents ON dependencies(parent)",
    """CREATE TABLE approvals (request TEXT PRIMARY KEY, job INTEGER NOT NULL REFERENCES jobs,
        version INTEGER NOT NULL, expires INTEGER NOT NULL, consumed INTEGER NOT NULL DEFAULT 0)""",
)


WORKER_SCHEMA = (
    """CREATE TABLE workers (session TEXT PRIMARY KEY, label TEXT NOT NULL, capacity INTEGER NOT NULL,
        heartbeat INTEGER NOT NULL, state TEXT NOT NULL CHECK(state IN ('active','draining','stopped','lost')))""",
    "CREATE INDEX worker_jobs ON jobs(worker,state)",
    "CREATE TABLE budgets (job INTEGER PRIMARY KEY REFERENCES jobs, attempts INTEGER NOT NULL CHECK(attempts BETWEEN 1 AND 16))",
)
WORKER_TTL = 30_000
SCAN_CAP = 256  # rows the claim scan reads before falling back to a full sort

# Phase 1B-3: wall-clock anomaly guard. One row records the last wall/monotonic/boot observation.
CLOCK_SCHEMA = (
    """CREATE TABLE clock_guard (id INTEGER PRIMARY KEY CHECK(id=1), boot TEXT, wall_ms INTEGER, mono_ms INTEGER,
        ref_offset INTEGER, ref_mono INTEGER, halted TEXT, stable_since INTEGER)""",
    """CREATE TABLE clock_log (id INTEGER PRIMARY KEY, at INTEGER NOT NULL, kind TEXT NOT NULL, detail TEXT NOT NULL)""",
)
CLOCK_SKEW_MS = 2_000      # wall vs monotonic disagreement tolerated, per gap and in total since the reference ...
CLOCK_DRIFT_PER_MS = 10_000  # ... or 100 ppm of monotonic time (oscillator drift), whichever is larger
CLOCK_REF_WINDOW_MS = 600_000  # the drift reference rolls forward every 10 min while healthy, so the
                               # allowance never grows with uptime (at most ~2 s per window, ~0.3 %)
CLOCK_STABLE_MS = 5_000    # consistent observations required before an approved resume


# Phase 2: control plane (hq_core/policy.py). Once enforce=1, only a policy Controller may claim,
# resume or issue approvals; a plain Queue on the same DB is refused (bypass blocking).
CONTROL_SCHEMA = (
    """CREATE TABLE control_state (id INTEGER PRIMARY KEY CHECK(id=1), enforce INTEGER NOT NULL DEFAULT 0
        CHECK(enforce IN (0,1)), policy_version INTEGER NOT NULL DEFAULT 0, policy TEXT NOT NULL DEFAULT '{}',
        kill_reason TEXT, kill_by TEXT, kill_at INTEGER, audit_head TEXT NOT NULL DEFAULT '', audit_count INTEGER NOT NULL DEFAULT 0,
        instance TEXT NOT NULL DEFAULT '')""",
    """CREATE TABLE principals (id TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN ('human','ai','service')),
        unit TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)), managed_by TEXT NOT NULL DEFAULT 'hq')""",
    """CREATE TABLE grants (principal TEXT NOT NULL REFERENCES principals, unit TEXT NOT NULL, action TEXT NOT NULL,
        max_cost INTEGER NOT NULL CHECK(max_cost >= -1), granted_by TEXT NOT NULL, granter_unit TEXT NOT NULL,
        PRIMARY KEY(principal,unit,action))""",
    """CREATE TABLE authorizations (job INTEGER PRIMARY KEY REFERENCES jobs, requester TEXT NOT NULL, unit TEXT NOT NULL,
        action TEXT NOT NULL, cost INTEGER NOT NULL CHECK(cost >= 0), digest TEXT NOT NULL, policy_version INTEGER NOT NULL,
        approval TEXT, approver TEXT, expires INTEGER,
        state TEXT NOT NULL CHECK(state IN ('pending','authorized','revoked','denied')), held TEXT)""",
    """CREATE TABLE unit_budgets (unit TEXT NOT NULL, period TEXT NOT NULL, cap INTEGER NOT NULL CHECK(cap >= 0),
        reserved INTEGER NOT NULL DEFAULT 0, spent INTEGER NOT NULL DEFAULT 0, frozen TEXT, PRIMARY KEY(unit,period))""",
    """CREATE TABLE reservations (job INTEGER NOT NULL REFERENCES jobs, generation INTEGER NOT NULL, unit TEXT NOT NULL,
        period TEXT NOT NULL, amount INTEGER NOT NULL, actual INTEGER,
        state TEXT NOT NULL CHECK(state IN ('reserved','settled','unknown','released')), PRIMARY KEY(job,generation))""",
    "CREATE TABLE used_nonces (signer TEXT NOT NULL, nonce TEXT NOT NULL, at INTEGER NOT NULL, PRIMARY KEY(signer,nonce))",
    """CREATE TABLE audit (id INTEGER PRIMARY KEY, at INTEGER NOT NULL, actor TEXT NOT NULL, op TEXT NOT NULL,
        job INTEGER, decision TEXT NOT NULL, detail TEXT NOT NULL, prev TEXT NOT NULL, hash TEXT NOT NULL)""",
    """CREATE TRIGGER audit_append_only_u BEFORE UPDATE ON audit BEGIN SELECT RAISE(ABORT,'audit is append-only'); END""",
    """CREATE TRIGGER audit_append_only_d BEFORE DELETE ON audit BEGIN SELECT RAISE(ABORT,'audit is append-only'); END""",
)


# Phase 3: model router (hq_core/router.py). Execution resources, task kinds, the route chosen for each
# job (bound into the Phase 2 authorization digest), usage windows, health and per-kind outcome stats.
ROUTER_SCHEMA = (
    """CREATE TABLE resources (id TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN ('deterministic','subscription','api')),
        provider TEXT NOT NULL, model TEXT NOT NULL, capabilities TEXT NOT NULL, quality INTEGER NOT NULL CHECK(quality BETWEEN 1 AND 5),
        max_risk INTEGER NOT NULL CHECK(max_risk BETWEEN 1 AND 3), data_max INTEGER NOT NULL CHECK(data_max BETWEEN 0 AND 2),
        cost_per_call INTEGER NOT NULL CHECK(cost_per_call >= 0), window_ms INTEGER NOT NULL CHECK(window_ms > 0),
        calls_per_window INTEGER NOT NULL CHECK(calls_per_window > 0), needs_approval INTEGER NOT NULL CHECK(needs_approval IN (0,1)),
        approved INTEGER NOT NULL CHECK(approved IN (0,1)), version INTEGER NOT NULL)""",
    """CREATE TABLE task_kinds (kind TEXT PRIMARY KEY, capabilities TEXT NOT NULL, deterministic_ok INTEGER NOT NULL
        CHECK(deterministic_ok IN (0,1)), base_calls INTEGER NOT NULL CHECK(base_calls BETWEEN 1 AND 100),
        version INTEGER NOT NULL)""",
    """CREATE TABLE data_floor (unit TEXT NOT NULL, action TEXT NOT NULL, sensitivity INTEGER NOT NULL
        CHECK(sensitivity BETWEEN 0 AND 2), risk INTEGER NOT NULL CHECK(risk BETWEEN 1 AND 3), PRIMARY KEY(unit,action))""",
    """CREATE TABLE routes (job INTEGER PRIMARY KEY REFERENCES jobs, resource TEXT NOT NULL, resource_version INTEGER NOT NULL,
        kind_version INTEGER NOT NULL,
        task TEXT NOT NULL, calls INTEGER NOT NULL, estimate INTEGER NOT NULL, max_cost INTEGER NOT NULL, reasons TEXT NOT NULL,
        reroutes INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE resource_usage (resource TEXT NOT NULL, window_start INTEGER NOT NULL, calls INTEGER NOT NULL,
        PRIMARY KEY(resource,window_start))""",
    """CREATE TABLE resource_health (resource TEXT PRIMARY KEY, failures INTEGER NOT NULL, open_until INTEGER NOT NULL)""",
    """CREATE TABLE resource_stats (resource TEXT NOT NULL, kind TEXT NOT NULL, runs INTEGER NOT NULL, successes INTEGER NOT NULL,
        cost_total INTEGER NOT NULL, PRIMARY KEY(resource,kind))""",
)


# Phase 4: executors bound to resources, and per-route flags (paid permission, paid fallback).
EXECUTOR_SCHEMA = (
    """CREATE TABLE worker_principals (session TEXT PRIMARY KEY REFERENCES workers, principal TEXT NOT NULL)""",
    """CREATE TABLE bindings (principal TEXT NOT NULL, resource TEXT NOT NULL, PRIMARY KEY(principal,resource))""",
    """CREATE TABLE route_flags (job INTEGER PRIMARY KEY REFERENCES jobs, allow_paid INTEGER NOT NULL
        CHECK(allow_paid IN (0,1)), paid_fallback INTEGER NOT NULL CHECK(paid_fallback IN (0,1)))""",
)


# Phase 5: units (affiliates) connected from the registry, their reports under one data contract, and faults.
CONNECT_SCHEMA = (
    """CREATE TABLE unit_links (unit TEXT PRIMARY KEY, state TEXT NOT NULL
        CHECK(state IN ('connected','paused','disconnected','quarantined')),
        registry_version TEXT NOT NULL, since INTEGER NOT NULL, reason TEXT)""",
    """CREATE TABLE unit_reports (unit TEXT NOT NULL, run_id TEXT NOT NULL, at INTEGER NOT NULL, body TEXT NOT NULL,
        digest TEXT NOT NULL, received INTEGER NOT NULL, PRIMARY KEY(unit,run_id))""",
    """CREATE TABLE unit_faults (unit TEXT PRIMARY KEY, consecutive INTEGER NOT NULL, total INTEGER NOT NULL,
        last_reason TEXT)""",
)
BLAME_SCHEMA = (
    """CREATE TABLE unit_outcomes (id INTEGER PRIMARY KEY, at INTEGER NOT NULL, job INTEGER NOT NULL, unit TEXT NOT NULL,
    resource TEXT, worker TEXT, ok INTEGER NOT NULL CHECK(ok IN (0,1)), blame TEXT CHECK(blame IS NULL OR blame IN
    ('RESOURCE','EXECUTOR','UNIT','TASK','QUOTA','CONTROL','UNKNOWN')))""",
    """CREATE INDEX unit_outcomes_at ON unit_outcomes(at)""")


def _default_monotonic():
    # Linux CLOCK_BOOTTIME keeps counting through suspend, so a sleep is not mistaken for a jump.
    boottime = getattr(time, "CLOCK_BOOTTIME", None)
    if boottime is not None:
        return time.clock_gettime_ns(boottime) // 1_000_000
    return time.monotonic_ns() // 1_000_000


def _default_boot():
    # Linux exposes a per-boot UUID; elsewhere a reset monotonic clock marks the restart.
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip() or None
    except OSError:
        return None


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', value):
        raise ValueError("invalid identifier")
    return value


LINUX_LOCAL_FS = ("ext4", "xfs")  # verified single-host block filesystems; anything else is refused
REMOTE_BLOCK = ("/dev/loop", "/dev/nbd", "/dev/rbd", "/dev/drbd")  # image files and network block devices


def _mount_of(directory):
    """(mount_id, dev, fstype, source, options) of the mount holding directory, from /proc/self/mountinfo."""
    def unescape(text):
        return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), text)
    best = None
    # surrogateescape: a non-UTF-8 mount name elsewhere must not make every queue unreadable.
    for line in Path("/proc/self/mountinfo").read_text(encoding="utf-8", errors="surrogateescape").splitlines():
        left, sep, right = line.partition(" - ")
        fields, tail = left.split(), right.split()
        if not sep or len(fields) < 6 or len(tail) < 2:
            raise ValueError("unreadable mount table")
        point = Path(unescape(fields[4]))
        if (point == directory or point in directory.parents) and (best is None or len(point.parts) >= len(best[0].parts)):
            major, minor = (int(x) for x in fields[2].split(":"))
            best = (point, int(fields[0]), os.makedev(major, minor), tail[0], unescape(tail[1]), fields[5].split(","))
    if best is None:
        raise ValueError("no mount for queue directory")
    return best[1:]


def _check_linux_volume(directory):
    # Fail closed: only a read-write ext4/xfs mount backed by a local block device, whose
    # device number matches the directory (no bind/overlay/network/FUSE redirection).
    _, dev, fstype, source, options = _mount_of(directory)
    if (fstype not in LINUX_LOCAL_FS or not source.startswith("/dev/") or source.startswith(REMOTE_BLOCK)
            or "rw" not in options
            or os.stat(directory).st_dev != dev):
        raise ValueError("verified local Linux volume required")


def _queue_path(directory):
    directory = Path(directory).resolve(strict=True)
    if os.name == "nt":
        import ctypes
        if str(directory).startswith(chr(92) * 2):
            raise ValueError("verified local Windows fixed volume required")
        volume = ctypes.create_unicode_buffer(32768)
        kernel = ctypes.windll.kernel32
        if not kernel.GetVolumePathNameW(str(directory), volume, len(volume)) or kernel.GetDriveTypeW(volume.value) != 3:
            raise ValueError("local fixed volume required")
    elif os.uname().sysname == "Linux":
        _check_linux_volume(directory)
    else:
        raise ValueError("unsupported platform")
    path = directory / "synthetic-queue.sqlite3"
    for suffix in ("", "-wal", "-shm", "-journal"):
        entry = Path(str(path) + suffix)
        if entry.is_symlink() or entry.resolve() != entry:
            raise ValueError("redirected database")
        try:
            links = entry.stat().st_nlink
        except FileNotFoundError:
            continue
        if links != 1:
            raise ValueError("linked database")
    return path


def _rename_noreplace(source, target):
    """Publish source at target only if target does not exist (FileExistsError otherwise).

    Windows rename already refuses an existing target. POSIX rename silently replaces it,
    which would let a late initializer overwrite a published queue, so Linux uses
    renameat2(RENAME_NOREPLACE) and any other platform fails closed.
    """
    if os.name == "nt":
        os.rename(source, target)
        return
    import ctypes
    # Linux-only constants (errno/sys stay out of hq_core's import allowlist): EEXIST=17, ENOSYS=38.
    EEXIST, ENOSYS, AT_FDCWD, RENAME_NOREPLACE = 17, 38, -100, 1
    if os.uname().sysname != "Linux":
        raise OSError(ENOSYS, "no-replace rename unavailable")
    renameat2 = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
    if renameat2 is None:
        raise OSError(ENOSYS, "renameat2 unavailable")
    if renameat2(AT_FDCWD, os.fsencode(str(source)), AT_FDCWD, os.fsencode(str(target)), RENAME_NOREPLACE) != 0:
        code = ctypes.get_errno()
        # OSError(EEXIST, ...) is constructed as FileExistsError.
        raise OSError(code, os.strerror(code), str(target))


def _publish_empty_queue(path):
    # The no-replace rename publishes a complete file and fails if a competitor won.
    import tempfile
    fd, stage = tempfile.mkstemp(prefix=".hq-init-", dir=path.parent)
    os.close(fd)
    try:
        db = sqlite3.connect(stage, isolation_level=None)
        try:
            db.execute("BEGIN IMMEDIATE")
            db.execute("PRAGMA application_id=1213280561")
            for statement in SCHEMA:
                db.execute(statement)
            db.execute("PRAGMA user_version=1")
            db.commit()
            if db.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
                raise RuntimeError("WAL unavailable")
        finally:
            db.close()
        try:
            _rename_noreplace(stage, path)
        except FileExistsError:
            pass
    finally:
        Path(stage).unlink(missing_ok=True)


class Queue:
    def __init__(self, directory, clock=None, timeout=2, *, lock_retries=0, allow_unregistered=False,
                 monotonic=None, boot=None, anchor=None):
        if type(lock_retries) is not int or not 0 <= lock_retries <= 3:
            raise ValueError("lock retry budget must be 0 through 3")
        if type(allow_unregistered) is not bool:
            raise ValueError("allow_unregistered must be a bool")
        self.lock_retries = lock_retries
        # Phase 1A callers claimed by bare name. Only legacy tests may opt in; the default
        # lets only registered, active, live workers under capacity take work.
        self.allow_unregistered = allow_unregistered
        path = _queue_path(directory)
        if not path.exists():
            _publish_empty_queue(path)
        # The clock guard always runs with the real clocks. A test that injects only a wall clock
        # (Phase 1A/1B fixtures) keeps the previous behaviour; injecting `monotonic` enables the guard.
        self.guard = clock is None or monotonic is not None
        self.clock = clock if clock is not None else lambda: time.time_ns() // 1_000_000
        self.monotonic = monotonic if monotonic is not None else _default_monotonic
        self.boot = boot if boot is not None else (_default_boot if clock is None else (lambda: None))
        # G-P2-RESTORE: an optional anchor file OUTSIDE the queue directory holds the highest write position seen. A
        # DB restored from an older copy is below it → the queue halts by itself (see _anchor_anomaly).
        self.anchor = None
        if anchor is not None:
            self.anchor = Path(anchor).resolve()
            if self.anchor.parent == path.resolve().parent or path.resolve().parent in self.anchor.parents:
                raise ValueError("anchor must live outside the queue directory")
            if not self.guard:
                raise ValueError("anchor needs the clock guard")
        self.db = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, isolation_level=None, timeout=timeout)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("PRAGMA foreign_keys=ON")
            with self.transaction():
                if self.db.execute("PRAGMA application_id").fetchone()[0] != 1213280561:
                    raise ValueError("unrecognized database")
                version = self.db.execute("PRAGMA user_version").fetchone()[0]
                if version not in (1, 2, 3, 4, 5, 6, 7, 8, 9):
                    raise ValueError("unsupported schema version")
                actual = {row[0] for row in self.db.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL")}
                expected = {sql for sql in SCHEMA if sql.startswith("CREATE")}
                if version >= 2:
                    expected.update(TASK_SCHEMA)
                if version >= 3:
                    expected.update(WORKER_SCHEMA)
                if version >= 4:
                    expected.update(CLOCK_SCHEMA)
                if version >= 5:
                    expected.update(CONTROL_SCHEMA)
                if version >= 6:
                    expected.update(ROUTER_SCHEMA)
                if version >= 7:
                    expected.update(EXECUTOR_SCHEMA)
                if version >= 8:
                    expected.update(CONNECT_SCHEMA)
                if version >= 9:
                    expected.update(BLAME_SCHEMA)
                if actual != expected:
                    raise ValueError("invalid queue schema")
                if self.db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                    raise ValueError("unexpected journal mode")
                if version == 1:
                    for statement in TASK_SCHEMA:
                        self.db.execute(statement)
                    self.db.execute("PRAGMA user_version=2")
                if version < 3:
                    for statement in WORKER_SCHEMA:
                        self.db.execute(statement)
                    self.db.execute("PRAGMA user_version=3")
                if version < 4:
                    for statement in CLOCK_SCHEMA:
                        self.db.execute(statement)
                    self.db.execute("INSERT INTO clock_guard(id) VALUES(1)")
                    self.db.execute("PRAGMA user_version=4")
                if self.db.execute("SELECT count(*) FROM clock_guard").fetchone()[0] != 1:
                    raise ValueError("invalid clock guard")
                if version < 5:
                    for statement in CONTROL_SCHEMA:
                        self.db.execute(statement)
                    self.db.execute("INSERT INTO control_state(id) VALUES(1)")
                    self.db.execute("PRAGMA user_version=5")
                if self.db.execute("SELECT count(*) FROM control_state").fetchone()[0] != 1:
                    raise ValueError("invalid control state")
                if version < 6:
                    for statement in ROUTER_SCHEMA:
                        self.db.execute(statement)
                    self.db.execute("PRAGMA user_version=6")
                if version < 7:
                    for statement in EXECUTOR_SCHEMA:
                        self.db.execute(statement)
                    self.db.execute("PRAGMA user_version=7")
                if version < 8:
                    for statement in CONNECT_SCHEMA:
                        self.db.execute(statement)
                    self.db.execute("PRAGMA user_version=8")
                if version < 9:
                    for statement in BLAME_SCHEMA:
                        self.db.execute(statement)
                    self.db.execute("PRAGMA user_version=9")
            if self.anchor is not None and not self.anchor.exists():
                pos = self._anchor_position()
                if not any(pos.values()):      # a brand-new queue: first anchor. An existing queue needs adopt_anchor()
                    self._anchor_write(pos)
        except BaseException:
            self.db.close()
            raise

    # ---- restore detection (G-P2-RESTORE) ----
    def _anchor_position(self):
        def top(sql):
            try:
                return self.db.execute(sql).fetchone()[0] or 0
            except sqlite3.OperationalError:
                return 0
        return {"events": top("SELECT max(id) FROM events"), "clock": top("SELECT max(id) FROM clock_log"),
                "audit": top("SELECT max(id) FROM audit")}

    def _anchor_read(self):
        """None when the file does not exist; ValueError when it cannot be trusted."""
        try:
            raw = self.anchor.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except (OSError, UnicodeDecodeError) as error:
            raise ValueError("anchor unreadable") from error
        try:
            a = json.loads(raw)
        except (ValueError, RecursionError) as error:
            raise ValueError("anchor corrupt") from error
        if not isinstance(a, dict) or set(a) != {"events", "clock", "audit"} or any(type(v) is not int or v < 0 for v in a.values()):
            raise ValueError("anchor corrupt")
        return a

    def _anchor_write(self, pos):
        tmp = self.anchor.with_name(".%s.%d.tmp" % (self.anchor.name, os.getpid()))
        with open(tmp, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(pos, sort_keys=True))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, self.anchor)

    def _anchor_anomaly(self):
        """Inside _observe: the reason to halt, or None. Fail closed: a lost or damaged anchor halts too."""
        try:
            a = self._anchor_read()
        except ValueError:
            return "anchor lost"
        pos = self._anchor_position()
        if a is None:
            return "anchor lost" if any(pos.values()) else None
        return "restore" if any(pos[k] < a[k] for k in pos) else None

    def _anchor_sync(self):
        """After a commit: move the anchor forward (never back, never while halted, never from a DB that is behind it)."""
        try:
            if self._halted():
                return
            a = self._anchor_read()
            pos = self._anchor_position()
            if a is not None and pos != a and all(pos[k] >= a[k] for k in pos):
                self._anchor_write(pos)
        except (ValueError, OSError, sqlite3.Error):
            pass       # the anchor only lags; the next observation decides (a lagging anchor weakens detection, never allows more)

    def adopt_anchor(self, reason):
        """Operator step for a queue that already has history and no anchor file (first deployment). Never replaces one."""
        identifier(reason)
        if self.anchor is None:
            raise ValueError("no anchor configured")
        if self.anchor.exists():
            raise ValueError("anchor exists: it is moved only by an approved resume")
        with self.transaction():
            if self._enforced() or self._uncontrolled():
                raise PermissionError("adopt the anchor before policy enforcement starts")
            now = self._now()
            self._clock_log(now, "anchor", "adopt:" + reason)
            self._anchor_write(self._anchor_position())

    @contextmanager
    def transaction(self):
        for attempt in range(self.lock_retries + 1):
            try:
                self.db.execute("BEGIN IMMEDIATE")
                break
            except sqlite3.OperationalError as error:
                code = getattr(error, "sqlite_errorcode", 0) & 255
                if code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or attempt == self.lock_retries:
                    raise
                time.sleep(0.01 * 2 ** attempt)
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        if self.anchor is not None:
            self._anchor_sync()

    def close(self):
        self.db.close()

    def _now(self):
        wall = self.clock()
        if self._observe(wall) if self.guard else self._halted():
            # Halted (seen here or by any other connection): queue time stays frozen, so a suspect
            # forward jump never poisons the floor.
            return self.db.execute("SELECT last_ms FROM clock_floor").fetchone()[0]
        if not self.guard and self._enforced():
            # Under enforcement only guarded connections may move queue time: an unchecked wall clock
            # pushed forward would expire approvals and leases and shift the budget month.
            return self.db.execute("SELECT last_ms FROM clock_floor").fetchone()[0]
        # Never resurrect an observed expired lease after a clock adjustment.
        return self.db.execute("UPDATE clock_floor SET last_ms=max(last_ms,?) RETURNING last_ms",
                               (wall,)).fetchone()[0]

    def _observe(self, wall):
        """Compare wall and monotonic progress (inside the caller's transaction).

        Two checks: the step since the last observation, and the total wall-minus-monotonic offset
        since the reference taken at first use or at the last approved resume, so that many small
        steps cannot add up unnoticed. A jump, a reset monotonic clock, a changed or lost boot id
        halts new claims, lease expiry and approval consumption. The halt is written in the same
        transaction as the observation: a crash before commit leaves the old baseline, so the next
        observation sees the anomaly again.
        """
        mono, boot = self.monotonic(), self.boot()
        if type(wall) is not int or type(mono) is not int or not (boot is None or isinstance(boot, str)):
            raise ValueError("invalid clock observation")
        g = self.db.execute("SELECT * FROM clock_guard WHERE id=1").fetchone()
        halted, stable, ref_offset, ref_mono = g["halted"], g["stable_since"], g["ref_offset"], g["ref_mono"]
        anomaly = None
        if self.anchor is not None and halted not in ("restore", "anchor lost"):
            anomaly = self._anchor_anomaly()      # also while halted for another reason: a copy taken during a halt is still a restore
        if anomaly is None and g["wall_ms"] is not None:
            if g["boot"] is not None and g["boot"] != boot:
                anomaly = "restart"  # includes a boot id that can no longer be read
            elif mono < g["mono_ms"]:
                anomaly = "restart"
            else:
                gap = mono - g["mono_ms"]
                if abs((wall - g["wall_ms"]) - gap) > max(CLOCK_SKEW_MS, gap // CLOCK_DRIFT_PER_MS):
                    anomaly = "clock jump"
                elif abs((wall - mono) - ref_offset) > max(CLOCK_SKEW_MS, (mono - ref_mono) // CLOCK_DRIFT_PER_MS):
                    anomaly = "clock drift"  # also during stabilization: a fast clock is not "stable"
        if g["wall_ms"] is None or anomaly or (halted is None and mono - ref_mono >= CLOCK_REF_WINDOW_MS):
            ref_offset, ref_mono = wall - mono, mono  # drift is measured again from this point
        if anomaly:
            if halted is None or anomaly in ("restore", "anchor lost"):
                halted = anomaly
                self._clock_log(wall, "halt", anomaly)
            stable = None
        elif halted is not None and stable is None:
            stable = mono
        self.db.execute("""UPDATE clock_guard SET boot=?,wall_ms=?,mono_ms=?,ref_offset=?,ref_mono=?,
            halted=?,stable_since=? WHERE id=1""", (boot, wall, mono, ref_offset, ref_mono, halted, stable))
        return halted is not None

    def _clock_log(self, at, kind, detail):
        self.db.execute("INSERT INTO clock_log(at,kind,detail) VALUES(?,?,?)", (at, kind, detail))

    controlled = False  # a policy Controller sets this; see hq_core/policy.py
    routed = False      # a Router sets this; see hq_core/router.py
    linked = False      # a Hub sets this; see hq_core/connect.py
    _admitting = False  # set by Controller while it submits a checked request

    def _enforced(self):
        return self.db.execute("SELECT enforce FROM control_state WHERE id=1").fetchone()[0] == 1

    def _uncontrolled(self):
        """True when the DB enforces policy but this connection is not a Controller, or the DB is
        router-owned (a resource is registered) and this connection is not a Router, or units are connected
        (Phase 5) and this connection is not a Hub: refuse to act."""
        return ((not self.controlled and self._enforced())
                or (not self.routed and self.db.execute("SELECT 1 FROM resources LIMIT 1").fetchone() is not None)
                or (not self.linked and self.db.execute("SELECT 1 FROM unit_links LIMIT 1").fetchone() is not None))

    def _authorize_claim(self, row, worker, now):
        """Controller hook: return None to allow, or a reason after moving the job out of the ready set."""
        return None

    def _act_allowed(self, action, row, now):
        """Controller hook: refuse an action on a valid lease (e.g. renew during an emergency stop)."""
        return True

    def _clock_reconciled(self, now):
        """Controller hook, inside resume_clock's transaction after leases are reconciled."""

    def _expired_state(self, row, default):
        """Controller hook: state for a lease that expired in recover()."""
        return default

    def _released(self, row, state, now, reason):
        """Controller hook, called inside every release."""

    def _halted(self):
        # The DB flag is shared: a connection without its own guard still honours a halt seen by another.
        return self.db.execute("SELECT halted FROM clock_guard WHERE id=1").fetchone()[0] is not None

    def clock_status(self):
        """Observe the clocks now and report {halted, stable_ms, running}."""
        with self.transaction():
            self._now()
            g = self.db.execute("SELECT * FROM clock_guard WHERE id=1").fetchone()
            running = self.db.execute("SELECT count(*) FROM jobs WHERE state='running'").fetchone()[0]
        stable = None if g["stable_since"] is None or g["mono_ms"] is None else g["mono_ms"] - g["stable_since"]
        return {"halted": g["halted"], "stable_ms": stable, "running": running}

    def halt_clock(self, reason):
        """Operator halt, e.g. after restoring the DB from a backup or a VM snapshot: these roll the
        state back without any clock evidence, so the operator must halt before workers start.
        For a restore use mark_restore instead: it records the cause even when the queue is already halted,
        and only a recorded restore makes the next resume hold waiting work."""
        identifier(reason)
        with self.transaction():
            now = self._now()
            if not self.guard:
                raise ValueError("clock guard disabled")
            if self.db.execute("UPDATE clock_guard SET halted=?,stable_since=NULL WHERE id=1 AND halted IS NULL",
                               ("manual:" + reason,)).rowcount:
                self._clock_log(now, "halt", "manual:" + reason)
                return True
            return False

    def mark_restore(self, reason):
        """Record that this DB was restored from an older copy (backup, VM snapshot, copy to a new host).

        Call it after the copy is in place and before any worker starts. Unlike halt_clock it also works when
        the queue is already halted (a copy moved to a new host is first seen as 'restart'), so the restore
        cause is never lost to an earlier halt. The mark stays until the next approved resume, which then
        holds every waiting job (see resume_clock): nothing in the copy tells a job that never ran from one
        that finished after the copy was taken.
        """
        identifier(reason)
        with self.transaction():
            now = self._now()
            if not self.guard:
                raise ValueError("clock guard disabled")
            self.db.execute("UPDATE clock_guard SET halted='manual:restore',stable_since=NULL WHERE id=1 AND halted IS NULL")
            self._clock_log(now, "restore", reason)
            return True

    def _restore_since_resume(self):
        """True when a restore was seen (anchor) or declared (mark_restore) since the last approved resume."""
        last = self.db.execute("SELECT coalesce(max(id),0) FROM clock_log WHERE kind='resume'").fetchone()[0]
        return self.db.execute("""SELECT 1 FROM clock_log WHERE id>? AND (kind='restore'
            OR (kind='halt' AND detail IN ('restore','anchor lost'))) LIMIT 1""", (last,)).fetchone() is not None

    def resume_clock(self, request):
        """Approved resume after a clock anomaly. Returns False unless halted and stable long enough.

        Clock stability alone does not decide: every running lease taken under the suspect clock is
        moved to 'blocked' (its external effect is unconfirmed, so it is never re-run automatically;
        it needs the usual versioned approval), old generations can no longer write, approvals issued
        under the suspect clock are revoked, queue time is re-based on the now-stable wall clock
        (no lease is left to resurrect), due times are clamped to it, live workers get a fresh
        heartbeat, and the drift reference restarts from this observation.
        """
        identifier(request)
        with self.transaction():
            return self._resume_clock(self._now(), request)

    def _resume_clock(self, now, request):
        g = self.db.execute("SELECT * FROM clock_guard WHERE id=1").fetchone()
        if (not self.guard or g["halted"] is None or g["stable_since"] is None or self._uncontrolled()
                or g["mono_ms"] - g["stable_since"] < CLOCK_STABLE_MS):
            return False
        rows = self.db.execute("SELECT * FROM jobs WHERE state='running' ORDER BY id").fetchall()
        if self.db.execute("SELECT 1 FROM clock_log WHERE kind='resume' AND json_extract(detail,'$.request')=?",
                           (request,)).fetchone():
            return False  # a resume request is used once
        for row in rows:
            self._release(row, "cancelled" if self._cancel_requested(row["id"]) else "blocked", now,
                          "clock reconcile")
        pending = []
        if self._restore_since_resume():
            # An older copy forgets work that finished after it was taken: its request keys and results went back
            # with it, so a job that already ran (and had its external effect) is 'queued' again. Nothing in the
            # copy tells those apart, so after a restore no waiting job runs by itself: each needs the usual
            # versioned approval once a human has checked the outside record (ledger, target system).
            pending = self.db.execute("SELECT * FROM jobs WHERE state IN ('queued','retry_wait') ORDER BY id").fetchall()
            for row in pending:
                self._release(row, "blocked", now, "restore reconcile")
        revoked = self.db.execute("UPDATE approvals SET consumed=2 WHERE consumed=0").rowcount
        now = g["wall_ms"]
        self.db.execute("UPDATE clock_floor SET last_ms=?", (now,))
        self.db.execute("UPDATE jobs SET due=min(due,?) WHERE state IN ('queued','retry_wait')", (now,))
        self.db.execute("UPDATE workers SET heartbeat=? WHERE state IN ('active','draining')", (now,))
        self._clock_reconciled(now)
        self.db.execute("""UPDATE clock_guard SET halted=NULL,stable_since=NULL,
            ref_offset=wall_ms-mono_ms,ref_mono=mono_ms WHERE id=1""")
        self._clock_log(now, "resume", json.dumps({"request": request, "was": g["halted"], "reconciled": len(rows),
                                                   "held": len(pending), "revoked": revoked}, separators=(",", ":")))
        if self.anchor is not None:      # the only way the anchor moves back: an approved resume of a halted queue
            self._anchor_write(self._anchor_position())
        return True

    def _event(self, job, previous, state, generation, now, reason):
        self.db.execute("INSERT INTO events(job,previous,state,generation,at,reason) VALUES(?,?,?,?,?,?)",
                        (job, previous, state, generation, now, reason))

    def submit(self, key, payload, *, priority=0, depends_on=(), max_attempts=3):
        identifier(key)
        if type(max_attempts) is not int or not 1 <= max_attempts <= 16:
            raise ValueError("job attempt budget must be 1 through 16")
        parents = set(depends_on)
        if any(type(parent) is not int or parent <= 0 for parent in parents):
            raise ValueError("invalid prerequisite")
        if type(priority) is not int or not 0 <= priority <= 9:
            raise ValueError("priority must be an integer from 0 through 9")
        if not isinstance(payload, dict) or set(payload) != {"value"}:
            raise ValueError("expected a synthetic value")
        value = payload["value"]
        if type(value) is not int or abs(value) > 1_000_000:
            raise ValueError("invalid synthetic integer")
        encoded = json.dumps({"value": value}, separators=(",", ":"))
        with self.transaction():
            if not self._admitting and (self._enforced() or self._uncontrolled()):
                # Under enforcement only checked requests create jobs, so a request key cannot be taken
                # in advance by an unsigned caller.
                raise PermissionError("submit through a signed request")
            row = self.db.execute("""SELECT id,payload,coalesce(priority,0) AS priority FROM jobs
                                  LEFT JOIN task_options ON job=id WHERE request_key=?""", (key,)).fetchone()
            if row:
                existing = {r[0] for r in self.db.execute("SELECT parent FROM dependencies WHERE job=?", (row["id"],))}
                if (row["payload"] != encoded or row["priority"] != priority or existing != parents
                        or self._budget(row["id"]) != max_attempts):
                    raise ValueError("idempotency key conflict")
                return row["id"]
            now = self._now()
            job = self.db.execute("INSERT INTO jobs(request_key,payload,state,due) VALUES(?,?,'queued',?)",
                                  (key, encoded, now)).lastrowid
            self._event(job, None, "queued", 0, now, "submitted")
            self.db.execute("INSERT INTO task_options(job,priority) VALUES(?,?)", (job,priority))
            if max_attempts != 3:
                self.db.execute("INSERT INTO budgets VALUES(?,?)", (job,max_attempts))
            for parent in sorted(parents):
                source = self.db.execute("SELECT state FROM jobs WHERE id=? AND id!=?", (parent,job)).fetchone()
                if source is None:
                    raise ValueError("unknown prerequisite")
                self.db.execute("INSERT INTO dependencies VALUES(?,?)", (job,parent))
            failed = self.db.execute("""SELECT state FROM dependencies JOIN jobs ON id=parent
                WHERE job=? AND state IN ('failed','cancelled') ORDER BY parent LIMIT 1""", (job,)).fetchone()
            if failed:
                child = self.db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
                self._release(child,failed[0],now,"dependency")
            return job

    def add_dependency(self, job, parent):
        """Add a prerequisite before either execution or dispatch of the dependent."""
        with self.transaction():
            if self._uncontrolled():
                raise ValueError("policy enforced: dependencies are set at request time")
            child = self.db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
            source = self.db.execute("SELECT state FROM jobs WHERE id=?", (parent,)).fetchone()
            if child is None or child["state"] != "queued" or child["attempt"] or source is None:
                raise ValueError("dependency requires an existing parent and unstarted child")
            cycle = self.db.execute("""WITH RECURSIVE ancestors(id) AS (
                VALUES(?) UNION SELECT d.parent FROM dependencies d JOIN ancestors a ON d.job=a.id)
                SELECT 1 FROM ancestors WHERE id=?""", (parent,job)).fetchone()
            if cycle:
                raise ValueError("cyclic dependency")
            self.db.execute("INSERT OR IGNORE INTO dependencies VALUES(?,?)", (job,parent))
            if source["state"] in ("failed","cancelled"):
                self._release(child, source["state"], self._now(), "dependency")

    def issue_approval(self, request, job, version, expires):
        identifier(request)
        if any(type(v) is not int for v in (job,version,expires)):
            raise ValueError("invalid approval parameters")
        with self.transaction():
            old = self.db.execute("SELECT job,version,expires FROM approvals WHERE request=?", (request,)).fetchone()
            if old:
                if tuple(old) != (job,version,expires):
                    raise ValueError("approval key conflict")
                return
            target = self.db.execute("SELECT 1 FROM jobs WHERE id=? AND state='blocked' AND attempt=?",
                                     (job,version)).fetchone()
            now = self._now()
            if self._halted():
                raise ValueError("clock halted: approvals cannot be issued")
            if self._enforced():
                raise ValueError("policy enforced: use a signed Controller approval")
            if not target or now >= expires:
                raise ValueError("invalid approval target, version or expiration")
            self.db.execute("INSERT INTO approvals(request,job,version,expires) VALUES(?,?,?,?)",
                            (request,job,version,expires))

    def resume(self, request, job, version):
        identifier(request)
        if type(job) is not int or type(version) is not int:
            raise ValueError("invalid approval target or version")
        with self.transaction():
            now = self._now()
            if self._halted() or self._uncontrolled():
                return False  # never consume an approval against a suspect clock
            row = self.db.execute("""SELECT j.* FROM jobs j JOIN approvals a ON a.job=j.id
                WHERE a.request=? AND j.id=? AND a.version=? AND j.attempt=a.version
                AND j.state='blocked' AND a.expires>? AND a.consumed=0""",
                (request,job,version,now)).fetchone()
            if row is None:
                return False
            self.db.execute("UPDATE approvals SET consumed=1 WHERE request=?", (request,))
            self._release(row,"queued",now,"approved")
            return True

    def request_cancel(self, job):
        with self.transaction():
            if self._uncontrolled():
                return False
            row = self.db.execute("SELECT attempt FROM jobs WHERE id=? AND state='running'", (job,)).fetchone()
            if row is None:
                return False
            changed = self.db.execute("""INSERT INTO task_options(job,cancel_requested) VALUES(?,1)
                ON CONFLICT(job) DO UPDATE SET cancel_requested=1 WHERE cancel_requested=0""", (job,)).rowcount
            if changed:
                self._event(job,"running","running",row["attempt"],self._now(),"cancel requested")
            return True

    def claim(self, worker):
        identifier(worker)
        with self.transaction():
            now = self._now()
            if self._halted():
                return None
            registered = self.db.execute("SELECT * FROM workers WHERE session=?", (worker,)).fetchone()
            if registered is None and not self.allow_unregistered:
                return None
            if registered:
                live = self.db.execute("SELECT count(*) FROM jobs WHERE state='running' AND worker=?",
                                       (worker,)).fetchone()[0]
                if (registered["state"] != "active" or registered["heartbeat"] + WORKER_TTL <= now
                        or live >= registered["capacity"]):
                    return None
            if self._uncontrolled():
                return None
            skipped = []
            for _ in range(64):
                # A candidate the hook declines without moving it (e.g. not for this worker) is skipped,
                # so it cannot hide the work behind it from this claim.
                row = self._best_ready(now, skipped)
                if row is None or self._authorize_claim(row, worker, now) is None:
                    break
                skipped.append(row["id"])
            else:
                return None
            if row is None:
                return None
            generation = row["attempt"] + 1
            self.db.execute("UPDATE jobs SET state='running',worker=?,expires=?,attempt=? WHERE id=?",
                            (worker, now + 30_000, generation, row["id"]))
            self._event(row["id"], row["state"], "running", generation, now, "claimed")
            self._claimed(row["id"], generation, now)
            return row["id"], worker, generation, json.loads(row["payload"])["value"]

    def _best_ready(self, now, skipped):
        """The ready job with the smallest (due - 1000*priority, id), without sorting the backlog.

        Priority is 0..9, so a job's key is at least due-9000. Rows are read in (due, id) order from the
        ready_jobs index (one cursor per state, merged) and the scan stops once a row's due-9000 is past
        the best key found: no later row can beat it. Same winner as ORDER BY key,id; cost is the rows
        within 9 s of the oldest ready job instead of the whole backlog."""
        sql = ("SELECT j.*, coalesce(o.priority,0) AS prio FROM jobs j LEFT JOIN task_options o ON o.job=j.id "
               "WHERE j.state=? AND j.due<=? AND NOT EXISTS "
               "(SELECT 1 FROM dependencies d JOIN jobs p ON p.id=d.parent WHERE d.job=j.id AND p.state!='succeeded') "
               "AND j.id NOT IN (SELECT value FROM json_each(?)) AND " + self._claim_filter() +
               " ORDER BY j.due,j.id")
        encoded = json.dumps(skipped)
        cursors = [self.db.execute(sql, (state, now, encoded)) for state in ("queued", "retry_wait")]
        best, seen, finished = None, 0, True
        def merged():
            heads = [cursor.fetchone() for cursor in cursors]
            while any(heads):
                pick = min((i for i, h in enumerate(heads) if h), key=lambda i: (heads[i]["due"], heads[i]["id"]))
                yield heads[pick]
                heads[pick] = cursors[pick].fetchone()
        for row in merged():
            if best is not None and row["due"] - 9000 > best[0]:
                break
            seen += 1
            if seen > SCAN_CAP:
                finished = False  # a burst of near-equal due times: let SQL sort it instead
                break
            key = (row["due"] - row["prio"] * 1000, row["id"])
            if best is None or key < (best[0], best[1]):
                best = (key[0], key[1], row)
        for cursor in cursors:
            cursor.close()
        if finished:
            return best[2] if best else None
        return self.db.execute("""SELECT j.* FROM jobs j LEFT JOIN task_options o ON o.job=j.id
            WHERE j.state IN ('queued','retry_wait') AND j.due<=? AND NOT EXISTS
            (SELECT 1 FROM dependencies d JOIN jobs p ON p.id=d.parent WHERE d.job=j.id AND p.state!='succeeded')
            AND j.id NOT IN (SELECT value FROM json_each(?)) AND """ + self._claim_filter() + """
            ORDER BY j.due-coalesce(o.priority,0)*1000,j.id LIMIT 1""", (now, encoded)).fetchone()

    def _claim_filter(self):
        """Extra SQL condition on candidate job j for claim() (a fixed string, never user data). Default: none."""
        return "1"

    def _claimed(self, job, generation, now):
        """Controller hook: the job is now running under this generation (same transaction)."""

    def _release(self, row, state, now, reason):
        delay = 1000 * 2 ** (row["attempt"] - 1) if state == "retry_wait" else 0
        self.db.execute("UPDATE jobs SET state=?,due=?,worker=NULL,expires=NULL WHERE id=?",
                        (state, now + delay, row["id"]))
        if row["worker"]:
            self.db.execute("""UPDATE workers SET state='stopped' WHERE session=? AND state='draining'
                            AND NOT EXISTS (SELECT 1 FROM jobs WHERE worker=? AND state='running')""",
                            (row["worker"],row["worker"]))
        self._event(row["id"], row["state"], state, row["attempt"], now, reason)
        self._released(row, state, now, reason)
        if state in ("failed","cancelled"):
            descendants = self.db.execute("""WITH RECURSIVE affected(id) AS (
                SELECT job FROM dependencies WHERE parent=? UNION
                SELECT d.job FROM dependencies d JOIN affected a ON d.parent=a.id)
                SELECT j.* FROM jobs j JOIN affected a ON a.id=j.id
                WHERE j.state IN ('queued','retry_wait','blocked')""",
                (row["id"],)).fetchall()
            for child in descendants:
                # A child waiting to retry or for approval can never run once a parent will not succeed.
                self.db.execute("UPDATE jobs SET state=?,due=? WHERE id=?", (state,now,child["id"]))
                self._event(child["id"],child["state"],state,child["attempt"],now,"dependency")

    def act(self, claim, action, result=None):
        if action not in {"renew","complete","retry","fail","block"}:
            raise ValueError("invalid action")
        job, worker, generation, _ = claim
        with self.transaction():
            now = self._now()
            if self._halted() or self._uncontrolled():
                return False  # no write is trusted under a suspect clock; reconcile decides
            stale = self.db.execute("""SELECT 1 FROM workers WHERE session=?
                AND (state IN ('stopped','lost') OR heartbeat<=?)""", (worker,now-WORKER_TTL)).fetchone()
            if stale:
                return False
            row = self.db.execute("""SELECT * FROM jobs WHERE id=? AND state='running'
                                  AND worker=? AND attempt=? AND expires>?""",
                                  (job, worker, generation, now)).fetchone()
            if row is None:
                return False
            if self._cancel_requested(job):
                self._release(row,"cancelled",now,"cooperative cancel")
                return False
            if not self._act_allowed(action, row, now):
                return False
            if action == "renew":
                self.db.execute("UPDATE jobs SET expires=? WHERE id=?", (now + 30_000, job))
                return True
            if action == "complete":
                if type(result) is not int:
                    raise ValueError("expected integer result")
                self.db.execute("INSERT INTO results VALUES(?,?)", (job, result))
                state = "succeeded"
            elif action == "block":
                state = "blocked"
            else:
                state = "retry_wait" if action == "retry" and generation < self._budget(job) else "failed"
            self._release(row, state, now, action)
            return True

    def recover(self):
        with self.transaction():
            now = self._now()
            if self._halted() or self._uncontrolled():
                return 0  # never expire leases against a suspect clock (or outside the Controller)
            self.db.execute("""UPDATE workers SET state='lost' WHERE state IN ('active','draining')
                            AND heartbeat<=?""", (now-WORKER_TTL,))
            rows = self.db.execute("""SELECT * FROM jobs WHERE state='running' AND
                                    (expires<=? OR worker IN (SELECT session FROM workers WHERE state='lost'))
                                    ORDER BY expires,id LIMIT 64""", (now,)).fetchall()
            for row in rows:
                state = "retry_wait" if row["attempt"] < self._budget(row["id"]) else "failed"
                state = self._expired_state(row, state)
                self._release(row, "cancelled" if self._cancel_requested(row["id"]) else state, now, "expired")
            return len(rows)

    def _budget(self, job):
        row = self.db.execute("SELECT attempts FROM budgets WHERE job=?", (job,)).fetchone()
        return row[0] if row else 3

    def register(self, label, capacity=1):
        identifier(label)
        if type(capacity) is not int or not 1 <= capacity <= 64:
            raise ValueError("worker capacity must be 1 through 64")
        session = os.urandom(16).hex()
        with self.transaction():
            self.db.execute("INSERT INTO workers VALUES(?,?,?,?,'active')",
                            (session,label,capacity,self._now()))
        return session

    def heartbeat(self, session):
        with self.transaction():
            now = self._now()
            return bool(self.db.execute("""UPDATE workers SET heartbeat=? WHERE session=?
                AND state IN ('active','draining') AND heartbeat>?""", (now,session,now-WORKER_TTL)).rowcount)

    def drain(self, session):
        with self.transaction():
            now = self._now()
            return bool(self.db.execute("""UPDATE workers SET state=CASE WHEN EXISTS
                (SELECT 1 FROM jobs WHERE worker=? AND state='running') THEN 'draining' ELSE 'stopped' END
                WHERE session=? AND state IN ('active','draining') AND heartbeat>?""",
                (session,session,now-WORKER_TTL)).rowcount)

    def purge_workers(self, older_than_ms):
        """Delete worker rows that are stopped or lost and silent for `older_than_ms`; returns how many.

        The table otherwise grows by one row per registration for ever. Rows that still own a running job,
        and live ones, are never touched. Job history is not affected (finished jobs keep no worker)."""
        if type(older_than_ms) is not int or older_than_ms < WORKER_TTL:
            raise ValueError("retention must be an integer of at least the worker TTL")
        with self.transaction():
            now = self._now()
            if self._halted() or self._uncontrolled():
                return 0  # no cleanup against a suspect clock (or outside the Controller)
            old = """SELECT session FROM workers WHERE state IN ('stopped','lost') AND heartbeat<=?
                     AND NOT EXISTS (SELECT 1 FROM jobs WHERE worker=workers.session AND state='running')"""
            self.db.execute("DELETE FROM worker_principals WHERE session IN (" + old + ")", (now - older_than_ms,))
            return self.db.execute("DELETE FROM workers WHERE session IN (" + old + ")",
                                   (now - older_than_ms,)).rowcount

    def retention_report(self, older_than_ms):
        """Read-only: how many finished jobs (and their events) are older than the retention, and the table sizes.
        Nothing is deleted here: removing job history needs an approved export-then-delete procedure."""
        if type(older_than_ms) is not int or older_than_ms <= 0:
            raise ValueError("retention must be a positive integer")
        cutoff = self._now() - older_than_ms
        jobs = self.db.execute("""SELECT count(*) FROM jobs WHERE state IN ('succeeded','failed','cancelled')
            AND due<=? AND NOT EXISTS (SELECT 1 FROM dependencies d JOIN jobs c ON c.id=d.job
                WHERE d.parent=jobs.id AND c.state NOT IN ('succeeded','failed','cancelled'))""", (cutoff,)).fetchone()[0]
        return {"jobs_total": self.db.execute("SELECT count(*) FROM jobs").fetchone()[0],
                "finished_older_than_retention": jobs,
                "events": self.db.execute("SELECT count(*) FROM events").fetchone()[0],
                "workers": self.db.execute("SELECT count(*) FROM workers").fetchone()[0]}

    def worker_status(self, session):
        rows = self.db.execute("""SELECT w.*, j.id AS job FROM workers w
            LEFT JOIN jobs j ON j.worker=w.session AND j.state='running' WHERE w.session=? ORDER BY j.id""",
            (session,)).fetchall()
        if not rows:
            return None
        return {"session":session, "label":rows[0]["label"], "state":rows[0]["state"],
                "capacity":rows[0]["capacity"], "heartbeat":rows[0]["heartbeat"],
                "jobs":[row["job"] for row in rows if row["job"] is not None]}

    def run_synthetic(self, session, limit=1):
        if type(limit) is not int or not 1 <= limit <= 256:
            raise ValueError("synthetic step limit must be 1 through 256")
        completed = 0
        for _ in range(limit):
            if not self.heartbeat(session):
                break
            claim = self.claim(session)
            if claim is None:
                break
            if self.act(claim, "complete", claim[3] * 2):
                completed += 1
        return completed

    def _cancel_requested(self, job):
        return self.db.execute("SELECT 1 FROM task_options WHERE job=? AND cancel_requested=1", (job,)).fetchone()

    def cancel(self, job):
        with self.transaction():
            if self._uncontrolled():
                return False
            row = self.db.execute("SELECT * FROM jobs WHERE id=? AND state IN ('queued','retry_wait','blocked')",
                                  (job,)).fetchone()
            if row is None:
                return False
            self._release(row, "cancelled", self._now(), "cancel")
            return True
