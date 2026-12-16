"""A1 부분 이전·롤백 리허설 하네스 (합성 전용, 운영 접속 0).

docs/A1_CUTOVER.md 5절 원칙을 임시 SQLite·가짜 예약으로 보이는 얇은 하네스다. 새 엔진을 만들지 않는다:
  - 업무 대기열·임대(lease)·세대 번호·시계 감시·멱등 요청 키 = 기존 `hq_core.queue.Queue`
  - 한 작업 종류 = 한 실행기 검사 = 기존 `hq_core.glue.RunnerTable` (G8)
이 파일이 더하는 것은 순서와 거부뿐이다:
  1. 주인 표(작업 종류 → github | a1, 단계 active | stopped). 읽을 때마다 검사, 못 읽거나 주인이 0·2 명이면 None (fail-closed).
  2. 실행 경계: 대기열이 일을 내주기 직전(`_authorize_claim`)에 주인 표를 다시 읽는다 (G8). 효과 직전에 한 번 더 (G6).
  3. 외부 효과 기록소: 멱등키(종류+요청 키+입력 지문) 1회만, 세대 번호(fencing token)가 내려가면 거부.
  4. 이전 순서 = 그림자 N회 일치 → 정지 → 이전 → 재개. 롤백도 정지 → 이전 → 재개. 실행기 장애 때 주인을 바꾸지 않는다.
한계: 두 실행기가 한 SQLite 파일을 같이 본다(실제로는 서버가 다름). 대기열 객체를 쥔 프로세스는 부모 `Queue.claim` 을
직접 부를 수 있다 — 호스트 분리(C2 keys)만 막는다 (glue.py 와 같은 한계).
"""
import hashlib
import json
import sqlite3
from pathlib import Path

from hq_core.glue import RunnerTable
from hq_core.queue import Queue

RUNNERS = ("github", "a1")
PHASES = ("active", "stopped")
SHADOW_MIN = 3  # 합성 리허설용 그림자 일치 횟수 (운영 N 은 이 파일이 정하지 않는다)


def fingerprint(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def idem_key(kind, request_key, payload):
    return "%s:%s:%s" % (kind, request_key, fingerprint(payload))


def _connect(path):
    db = sqlite3.connect(Path(path).as_uri() + "?mode=rwc", uri=True, isolation_level=None, timeout=2)
    db.row_factory = sqlite3.Row
    return db


class OwnerTable:
    """단일 원본 주인 표. kind 에 UNIQUE 를 일부러 걸지 않는다: 손상(두 주인)을 표현하고 읽는 쪽이 거부하는지 본다."""

    def __init__(self, path):
        self.path = Path(path)

    def init(self, kinds, runner="github"):
        db = _connect(self.path)
        try:
            db.execute("CREATE TABLE IF NOT EXISTS owners (kind TEXT NOT NULL, runner TEXT NOT NULL, phase TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS history (id INTEGER PRIMARY KEY, kind TEXT, step TEXT, detail TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS shadow (kind TEXT, runner TEXT, idem TEXT, value INTEGER)")
            for kind in kinds:
                db.execute("INSERT INTO owners VALUES(?,?,'active')", (kind, runner))
        finally:
            db.close()

    def owner(self, kind):
        """(runner, phase) 또는 None. 파일 없음·깨짐·행 0·행 2 이상·모르는 값 → None."""
        if not self.path.is_file():
            return None
        try:
            db = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=2)
            try:
                rows = db.execute("SELECT runner, phase FROM owners WHERE kind=?", (kind,)).fetchall()
            finally:
                db.close()
            if len(rows) != 1:
                return None
            table = RunnerTable()                 # 기존 G8 검사 재사용: 다른 주인이 이미 있으면 PermissionError
            for runner, _ in rows:
                table.register(kind, runner)
            runner, phase = rows[0]
            if runner not in RUNNERS or phase not in PHASES or not table.allowed(kind, runner):
                return None
            return runner, phase
        except (sqlite3.Error, PermissionError, OSError, ValueError):
            return None

    def runs(self, kind, runner):
        return self.owner(kind) == (runner, "active")

    def _write(self, sql, args, kind, step, detail=""):
        db = _connect(self.path)
        try:
            db.execute("BEGIN IMMEDIATE")
            db.execute(sql, args)
            db.execute("INSERT INTO history(kind,step,detail) VALUES(?,?,?)", (kind, step, detail))
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
        finally:
            db.close()

    def history(self, kind):
        db = _connect(self.path)
        try:
            return [(r["step"], r["detail"]) for r in db.execute("SELECT step,detail FROM history WHERE kind=? ORDER BY id", (kind,))]
        finally:
            db.close()

    def record_shadow(self, kind, runner, idem, value):
        db = _connect(self.path)
        try:
            db.execute("INSERT INTO shadow VALUES(?,?,?,?)", (kind, runner, idem, value))
        finally:
            db.close()

    def shadows(self, kind, runner):
        db = _connect(self.path)
        try:
            return [(r["idem"], r["value"]) for r in db.execute("SELECT idem,value FROM shadow WHERE kind=? AND runner=?", (kind, runner))]
        finally:
            db.close()


class FakeSchedule:
    """가짜 예약. 끄기만 하고 지우지 않는다 (5절 4: GitHub 예약은 C4 끝까지 꺼 두기만)."""

    def __init__(self):
        self.on = {}

    def enable(self, runner, kind):
        self.on[(runner, kind)] = True

    def disable(self, runner, kind):
        self.on[(runner, kind)] = False

    def enabled(self, runner, kind):
        return self.on.get((runner, kind), False)


class EffectSink:
    """외부 효과 기록소(가짜 게시·주문 자리). 멱등키 1회 · 세대 번호가 지금까지 본 최댓값보다 작으면 거부."""

    def __init__(self, path):
        self.path = Path(path)
        db = _connect(self.path)
        try:
            db.execute("CREATE TABLE IF NOT EXISTS effects (idem TEXT PRIMARY KEY, runner TEXT, job INTEGER, generation INTEGER, value INTEGER)")
            db.execute("CREATE TABLE IF NOT EXISTS fence (job INTEGER PRIMARY KEY, max_generation INTEGER NOT NULL)")
        finally:
            db.close()

    def apply(self, idem, job, generation, runner, value):
        db = _connect(self.path)
        try:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT max_generation FROM fence WHERE job=?", (job,)).fetchone()
            if row is not None and generation < row[0]:
                db.execute("ROLLBACK")
                return "stale"
            db.execute("INSERT INTO fence VALUES(?,?) ON CONFLICT(job) DO UPDATE SET max_generation=max(max_generation,excluded.max_generation)",
                       (job, generation))
            if db.execute("SELECT 1 FROM effects WHERE idem=?", (idem,)).fetchone():
                db.execute("COMMIT")
                return "duplicate"
            db.execute("INSERT INTO effects VALUES(?,?,?,?,?)", (idem, runner, job, generation, value))
            db.execute("COMMIT")
            return "applied"
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        finally:
            db.close()

    def fence(self, job, generation):
        """새 임대를 잡은 쪽이 일을 시작할 때 토큰을 먼저 올린다 (늦은 옛 세대 쓰기를 미리 막음)."""
        db = _connect(self.path)
        try:
            db.execute("INSERT INTO fence VALUES(?,?) ON CONFLICT(job) DO UPDATE SET max_generation=max(max_generation,excluded.max_generation)",
                       (job, generation))
        finally:
            db.close()

    def effects(self):
        db = _connect(self.path)
        try:
            return [tuple(r) for r in db.execute("SELECT idem,runner,job,generation,value FROM effects ORDER BY rowid")]
        finally:
            db.close()

    def lookup(self, idem):
        db = _connect(self.path)
        try:
            row = db.execute("SELECT value FROM effects WHERE idem=?", (idem,)).fetchone()
            return None if row is None else row[0]
        finally:
            db.close()


class OwnedQueue(Queue):
    """실행 경계 강제 (G8): 일을 내주기 직전, 같은 트랜잭션 안에서 주인 표를 다시 읽는다. 주인이 아니면 내주지 않는다."""

    owners = None
    kind = None

    def _authorize_claim(self, row, worker, now):
        label = self.db.execute("SELECT label FROM workers WHERE session=?", (worker,)).fetchone()
        if self.owners is None or label is None or not self.owners.runs(self.kind, label[0]):
            return "not the owner"   # 행을 옮기지 않음 → 이번 claim 에서 건너뜀 → 결국 None
        return None


def open_queue(directory, kind, owners, clocks):
    q = OwnedQueue(directory, clock=clocks.wall_fn, monotonic=clocks.mono_fn, boot=clocks.boot_fn)
    q.owners, q.kind = owners, kind
    return q


class Clocks:
    """주입 시계 (한 호스트 기준). skew 는 이 연결의 벽시계에만 더한다."""

    def __init__(self):
        self.wall, self.mono, self.boot, self.skew = 1_000_000_000, 50_000, "boot-a", 0

    def tick(self, ms):
        self.wall += ms
        self.mono += ms

    def wall_fn(self):
        return self.wall + self.skew

    def mono_fn(self):
        return self.mono

    def boot_fn(self):
        return self.boot


class Runner:
    """한 실행기(github 또는 a1). tick() = 예약 1회분. 결과는 문자열 하나로 돌려준다."""

    def __init__(self, name, kind, queue_dir, owners, schedule, sink, clocks, payloads):
        self.name, self.kind, self.owners, self.schedule, self.sink = name, kind, owners, schedule, sink
        self.payloads = payloads            # job id → (request_key, payload) : 같은 입력으로 그림자 실행
        self.q = open_queue(queue_dir, kind, owners, clocks)
        self.session = self.q.register(name)
        self.down = False

    def close(self):
        self.q.close()

    def _alive(self):
        if not self.q.heartbeat(self.session):
            self.session = self.q.register(self.name)

    def take(self):
        """1단계: 일 집기. 예약·장애·주인 확인 → claim (경계에서 한 번 더)."""
        if self.down:
            return "down", None
        if not self.schedule.enabled(self.name, self.kind):
            return "schedule off", None
        if not self.owners.runs(self.kind, self.name):
            return "refused: not owner", None
        self._alive()
        claim = self.q.claim(self.session)
        if claim is None:
            return "nothing taken", None
        self.sink.fence(claim[0], claim[2])
        return "taken", claim

    def effect(self, claim):
        """2단계: 외부 효과. 직전 재검증(G6) → 임대 갱신(아직 내 것인지) → 기록소 → 완료."""
        if self.down:
            return "down"
        if not self.owners.runs(self.kind, self.name):
            self.q.act(claim, "retry")      # 확실히 효과 전: 되돌려 놓음
            return "refused before effect: not owner"
        if not self.q.act(claim, "renew"):
            return "lease lost"
        key, payload = self.payloads[claim[0]]
        status = self.sink.apply(idem_key(self.kind, key, payload), claim[0], claim[2], self.name, payload["value"] * 2)
        if status == "stale":
            return "fenced"
        self.q.act(claim, "complete", payload["value"] * 2)
        return status

    def tick(self):
        status, claim = self.take()
        return status if claim is None else self.effect(claim)

    def shadow(self, job):
        """그림자 실행: 같은 입력으로 계산만, 기록소·대기열 상태는 건드리지 않는다."""
        key, payload = self.payloads[job]
        self.owners.record_shadow(self.kind, self.name, idem_key(self.kind, key, payload), payload["value"] * 2)


class Cutover:
    """5절 순서 강제. 각 단계는 따로 부른다 (순서 어김 시험용). 거부는 (False, 이유)."""

    def __init__(self, kind, owners, schedule, sink, queue):
        self.kind, self.owners, self.schedule, self.sink, self.q = kind, owners, schedule, sink, queue

    def shadow_ok(self, to):
        rows = self.owners.shadows(self.kind, to)
        good = [1 for idem, value in rows if self.sink.lookup(idem) == value]
        return len(rows) >= SHADOW_MIN and len(good) == len(rows)

    def stop(self):
        cur = self.owners.owner(self.kind)
        if cur is None:
            return False, "owner unknown"
        self.schedule.disable(cur[0], self.kind)
        self.owners._write("UPDATE owners SET phase='stopped' WHERE kind=?", (self.kind,), self.kind, "stop", cur[0])
        return True, ""

    def running(self):
        return self.q.db.execute("SELECT count(*) FROM jobs WHERE state='running'").fetchone()[0]

    def transfer(self, to, rollback=False):
        cur = self.owners.owner(self.kind)
        if cur is None:
            return False, "owner unknown"
        old, phase = cur
        if to not in RUNNERS or to == old:
            return False, "bad target"
        if phase != "stopped":
            return False, "not stopped"
        if self.schedule.enabled(old, self.kind):
            return False, "old schedule still on"
        if self.running():
            return False, "a run is still in flight (wait or reconcile)"
        if not rollback and not self.shadow_ok(to):
            return False, "shadow runs not matched"
        self.owners._write("UPDATE owners SET runner=? WHERE kind=?", (to, self.kind), self.kind,
                           "rollback" if rollback else "transfer", "%s->%s" % (old, to))
        return True, ""

    def resume(self):
        cur = self.owners.owner(self.kind)
        if cur is None:
            return False, "owner unknown"
        self.schedule.enable(cur[0], self.kind)
        self.owners._write("UPDATE owners SET phase='active' WHERE kind=?", (self.kind,), self.kind, "resume", cur[0])
        return True, ""

    def on_runner_down(self, runner):
        """5절 5: 장애 중 자동 전환 금지. 주인 표·예약을 건드리지 않고 사람 결정을 요청하는 표지만 돌려준다."""
        cur = self.owners.owner(self.kind)
        if cur is not None and cur[0] == runner:
            return "HOLD: %s down, kind %s paused until a human approves rollback" % (runner, self.kind)
        return "no action"

    def reconcile(self):
        """롤백 전 정산: 만료된 임대를 회수만 한다 (효과 여부는 기록소 멱등키가 판단, 다시 돌려도 중복 효과 0)."""
        return self.q.recover()
