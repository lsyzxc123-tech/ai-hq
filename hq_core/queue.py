"""Each Queue owns one SQLite connection. Use a directory on local storage."""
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


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', value):
        raise ValueError("invalid identifier")
    return value


class Queue:
    def __init__(self, directory, clock=None, timeout=2):
        path = Path(directory).resolve() / "synthetic-queue.sqlite3"
        if path.is_symlink() or path.resolve() != path:
            raise ValueError("redirected database")
        if str(path).startswith(("//", chr(92) * 2)):
            raise ValueError("local filesystem required")
        self.clock = clock if clock is not None else lambda: time.time_ns() // 1_000_000
        self.db = sqlite3.connect(path, isolation_level=None, timeout=timeout)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("PRAGMA foreign_keys=ON")
            application = self.db.execute("PRAGMA application_id").fetchone()[0]
            if application != 1213280561 and (application or self.db.execute(
                    "SELECT 1 FROM sqlite_master LIMIT 1").fetchone()):
                raise ValueError("unrecognized database")
            if os.name == "nt":
                import ctypes
                volume = ctypes.create_unicode_buffer(32768)
                kernel = ctypes.windll.kernel32
                if not kernel.GetVolumePathNameW(str(path), volume, len(volume)) or kernel.GetDriveTypeW(volume.value) != 3:
                    raise ValueError("local fixed volume required")
                if self.db.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
                    raise RuntimeError("WAL unavailable")
            elif self.db.execute("PRAGMA journal_mode").fetchone()[0] == "wal":
                raise ValueError("unverified WAL volume")
            with self.transaction():
                version = self.db.execute("PRAGMA user_version").fetchone()[0]
                if version == 0:
                    self.db.execute("PRAGMA application_id=1213280561")
                    for statement in SCHEMA:
                        self.db.execute(statement)
                    self.db.execute("PRAGMA user_version=1")
                elif version != 1:
                    raise ValueError("unsupported schema version")
        except BaseException:
            self.db.close()
            raise

    @contextmanager
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def close(self):
        self.db.close()

    def _now(self):
        # Never resurrect an observed expired lease after a clock adjustment.
        return self.db.execute("UPDATE clock_floor SET last_ms=max(last_ms,?) RETURNING last_ms",
                               (self.clock(),)).fetchone()[0]

    def _event(self, job, previous, state, generation, now, reason):
        self.db.execute("INSERT INTO events(job,previous,state,generation,at,reason) VALUES(?,?,?,?,?,?)",
                        (job, previous, state, generation, now, reason))

    def submit(self, key, payload):
        identifier(key)
        if not isinstance(payload, dict) or set(payload) != {"value"}:
            raise ValueError("expected a synthetic value")
        value = payload["value"]
        if type(value) is not int or abs(value) > 1_000_000:
            raise ValueError("invalid synthetic integer")
        encoded = json.dumps({"value": value}, separators=(",", ":"))
        with self.transaction():
            row = self.db.execute("SELECT id,payload FROM jobs WHERE request_key=?", (key,)).fetchone()
            if row:
                if row["payload"] != encoded:
                    raise ValueError("idempotency key conflict")
                return row["id"]
            now = self._now()
            job = self.db.execute("INSERT INTO jobs(request_key,payload,state,due) VALUES(?,?,'queued',?)",
                                  (key, encoded, now)).lastrowid
            self._event(job, None, "queued", 0, now, "submitted")
            return job

    def claim(self, worker):
        identifier(worker)
        with self.transaction():
            now = self._now()
            row = self.db.execute("""SELECT * FROM jobs WHERE state IN ('queued','retry_wait')
                                    AND due<=? ORDER BY due,id LIMIT 1""", (now,)).fetchone()
            if row is None:
                return None
            generation = row["attempt"] + 1
            self.db.execute("UPDATE jobs SET state='running',worker=?,expires=?,attempt=? WHERE id=?",
                            (worker, now + 30_000, generation, row["id"]))
            self._event(row["id"], row["state"], "running", generation, now, "claimed")
            return row["id"], worker, generation, json.loads(row["payload"])["value"]

    def _release(self, row, state, now, reason):
        delay = 1000 * 2 ** (row["attempt"] - 1) if state == "retry_wait" else 0
        self.db.execute("UPDATE jobs SET state=?,due=?,worker=NULL,expires=NULL WHERE id=?",
                        (state, now + delay, row["id"]))
        self._event(row["id"], row["state"], state, row["attempt"], now, reason)

    def act(self, claim, action, result=None):
        if action not in {"renew","complete","retry","fail","block"}:
            raise ValueError("invalid action")
        job, worker, generation, _ = claim
        with self.transaction():
            now = self._now()
            row = self.db.execute("""SELECT * FROM jobs WHERE id=? AND state='running'
                                  AND worker=? AND attempt=? AND expires>?""",
                                  (job, worker, generation, now)).fetchone()
            if row is None:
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
                state = "retry_wait" if action == "retry" and generation < 3 else "failed"
            self._release(row, state, now, action)
            return True

    def recover(self):
        with self.transaction():
            now = self._now()
            rows = self.db.execute("""SELECT * FROM jobs WHERE state='running' AND expires<=?
                                    ORDER BY expires,id LIMIT 64""", (now,)).fetchall()
            for row in rows:
                self._release(row, "retry_wait" if row["attempt"] < 3 else "failed", now, "expired")
            return len(rows)

    def cancel(self, job):
        with self.transaction():
            row = self.db.execute("SELECT * FROM jobs WHERE id=? AND state IN ('queued','retry_wait')",
                                  (job,)).fetchone()
            if row is None:
                return False
            self._release(row, "cancelled", self._now(), "cancel")
            return True
