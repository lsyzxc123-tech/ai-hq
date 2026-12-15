"""실시간 관제 ↔ 본사 기존 기능 연결 (읽기만, 격리). #321 의 live_state 위에 얹는다. 새 기록·쓰기 길 없음.

연결 대상 (전부 기존 것을 읽기만 함)
- 작업 큐 DB (hq_core.queue 의 jobs·approvals·workers·authorizations·control_state·clock_guard·unit_links·unit_faults)
- 승인 목록 모델 (dashboard/approval_queue.build 결과)
- 프로젝트 보고 (dashboard/status.rows 결과)

구조: 읽기 함수(순수) → Observer(바뀐 것만 순번 붙은 사건으로) → Hub(주기 실행, 실패를 숨기지 않음) → LiveState.
- 사건의 at 은 '관찰한 시각'이다 (원본에서 일어난 시각이 아님). 원본 시각은 쓰지 않는다 (시계가 다른 출처와 섞이지 않게).
- 읽기가 실패하면 그 출처는 '출처 오류' 장애로 보이고 박동이 멈춘다 → 일정 시간 뒤 '연결 끊김'. 빈 목록으로 위장하지 않는다.
- jobs.payload 는 읽지 않는다 (내용·비밀값이 화면에 갈 길을 만들지 않음).
"""
import re
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import live_state  # noqa: E402

WORKER_TTL_MS = 30_000   # hq_core.queue.WORKER_TTL 과 같은 값 (큐 쪽 값이 바뀌면 시험이 잡음)
_JOB = {"running": "running", "retry_wait": "running", "succeeded": "ok", "failed": "fail",
        "cancelled": "cancelled", "blocked": "approval"}


# 사유 문자열 허용 목록 (GPT #321 조건): 어댑터가 화면으로 보내는 detail 은 아래 고정 문구만. 원본의 자유 글(승인 사유·보고 본문·DB reason)은
# 화면으로 가지 않는다. 목록 밖이면 OTHER 로 바뀐다 (원본 글을 그대로 실어 나르는 길을 막음).
OTHER = "기타(허용 목록 밖)"
ALLOWED_DETAIL = re.compile(
    r"^(|재시도 대기|대기열\(재개·재시도\)|승인 대기|승인 받음·재개 대기|승인 (거절|취소)|작업자 끊김|긴급 정지|시계 이상으로 정지"
    r"|부서 연결 (paused|disconnected|quarantined)|연속 실패 \d{1,3}회|승인 목록 조회 실패|승인 목록이 일부만 읽힘"
    r"|목록에서 사라짐\(결과는 승인 원장 확인\)|정상 보고|막힘 보고|출처 읽기 실패: [A-Za-z]{1,40}"
    r"|지금 대표 결정 필요|분류 안 됨 \(승인 필요 여부 미정\)|선행 조건·동결 대기|수정·검증 중 \(초안\)|승인됨·실행 대기|만료·HEAD 변경|거절·보류|조회 실패)$")


def allowed(detail):
    return detail if ALLOWED_DETAIL.match(detail or "") else OTHER


class HubState(live_state.LiveState):
    """같은 프로세스 안 출처는 사건을 잃을 일이 없으므로, 박동은 순번 없이 '살아 있음'만 알린다 (사건 폭증 방지)."""

    def touch(self, src, at):
        with self._lock:
            self._heart[src] = max(self._heart.get(src, 0), at)
            self._max.setdefault(src, -1)


class Observer:
    """읽은 현재 상태 → 바뀐 것만 사건으로. 한 출처 = 한 Observer = 연속 순번."""

    def __init__(self, src, state):
        self.src, self.state, self.log = src, state, []
        self.prev, self.faults = {}, {}

    def _emit(self, kind, at, **kw):
        ev = {"src": self.src, "seq": len(self.log), "at": at, "unit": kw.pop("unit", "hq"), "kind": kind, **kw}
        self.log.append(ev)
        self.state.ingest(ev)

    def observe(self, now, tasks, faults):
        """tasks: key → {unit, task, actor, state(running|ok|fail|cancelled|hold|approval), detail, ref, expires}.
        faults: {(unit, ref): detail}. 사라진 일감은 지어내지 않고 그대로 둔다 (승인 목록만 따로 처리)."""
        for key in sorted(tasks):
            cur = tasks[key]
            old = self.prev.get(key)
            if old == cur:
                continue
            base = {"unit": cur["unit"], "task": cur["task"], "actor": cur.get("actor", ""), "detail": allowed(cur.get("detail", ""))}
            st = cur["state"]
            if old is None or (old["state"] in ("ok", "fail", "cancelled") and st not in ("ok", "fail", "cancelled")) \
                    or (old["state"] == "hold" and st == "running"):
                self._emit("task_start", now, **{**base, "detail": ""})
            if st == "approval":
                if not old or old["state"] != "approval" or old.get("ref") != cur.get("ref"):
                    self._emit("approval_request", now, **base, ref=cur.get("ref") or cur["task"], expires=cur.get("expires", 0))
            elif old and old["state"] == "approval":
                if st == "running":
                    self._emit("approval_resolve", now, **base, ref=old.get("ref") or old["task"], decision="approved")
                elif st == "hold":
                    self._emit("approval_resolve", now, **base, ref=old.get("ref") or old["task"], decision="rejected")
            if st == "hold" and not (old and old["state"] == "approval"):
                self._emit("task_hold", now, **base)
            elif st in ("ok", "fail", "cancelled"):
                self._emit("task_end", now, **base, result=st)
            elif st == "running" and old and old["state"] == "running":
                self._emit("task_progress", now, **base, pct=0)
            self.prev[key] = dict(cur)
        for (unit, ref), detail in sorted(faults.items()):
            if self.faults.get((unit, ref)) != detail:
                if (unit, ref) in self.faults:
                    self._emit("fault_clear", now, unit=unit, ref=ref)
                self._emit("fault", now, unit=unit, ref=ref, detail=allowed(detail))
        for (unit, ref) in sorted(set(self.faults) - set(faults)):
            self._emit("fault_clear", now, unit=unit, ref=ref)
        self.faults = dict(faults)
        self.state.touch(self.src, now)


# ---------------- 읽기 함수 (전부 순수 또는 읽기 전용) ----------------
def _tables(db):
    return {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def read_queue(db_path, now):
    """큐 DB → (tasks, faults). 못 열면 예외 (Hub 가 '출처 오류'로 드러냄). payload 는 읽지 않는다."""
    p = Path(db_path)
    if not p.exists():
        raise FileNotFoundError("큐 DB 없음")
    db = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=2, isolation_level=None)
    try:
        db.execute("BEGIN")                                  # 한 시점 읽기 (WAL)
        tb = _tables(db)
        for need in ("jobs", "workers", "approvals"):
            if need not in tb:
                raise ValueError("큐 표 없음: " + need)
        units = {}
        if "unit_outcomes" in tb:
            units.update(db.execute("SELECT job, unit FROM unit_outcomes").fetchall())
        auth = {}
        if "authorizations" in tb:
            for job, unit, state in db.execute("SELECT job, unit, state FROM authorizations"):
                units[job] = unit
                auth[job] = state
        labels = dict(db.execute("SELECT session, label FROM workers").fetchall())
        appr = {}
        for req, job, ver, exp, used in db.execute("SELECT request, job, version, expires, consumed FROM approvals"):
            appr.setdefault(job, []).append((req, ver, exp, used))
        tasks = {}
        for jid, state, worker, attempt in db.execute("SELECT id, state, worker, attempt FROM jobs ORDER BY id"):
            m = _JOB.get(state)
            if not m and state == "queued" and attempt > 0:
                m = "running"                                # 한 번 시작했다가 대기열로 돌아옴(승인 뒤 재개·재시도): 사라진 걸로 두면 화면이 옛 상태에 멈춤
            if not m:
                continue                                     # queued 이고 시작 전: 아직 안 보임
            row = {"unit": units.get(jid, "hq"), "task": "job-%d" % jid, "actor": labels.get(worker, ""),
                   "state": m, "detail": {"retry_wait": "재시도 대기", "queued": "대기열(재개·재시도)"}.get(state, "")}
            if m == "approval":
                live = [a for a in appr.get(jid, []) if a[1] == attempt and not a[3] and a[2] > now]
                if live:                                     # 승인이 발급돼 아직 쓰이기 전: 곧 재개됨
                    row.update(state="running", detail="승인 받음·재개 대기")
                elif auth.get(jid) in ("denied", "revoked"):
                    row.update(state="hold", detail="승인 " + ("거절" if auth[jid] == "denied" else "취소"))
                else:
                    row.update(ref="job:%d" % jid, detail="승인 대기")      # flow/v1 계약 7절: ref = job:{id}
            tasks[("queue", jid)] = row
        for session, label, cap, beat, wstate in db.execute("SELECT session, label, capacity, heartbeat, state FROM workers"):
            lost = wstate == "lost" or (wstate in ("active", "draining") and now - beat > WORKER_TTL_MS)
            st = "fail" if lost else {"active": "running", "draining": "hold", "stopped": "cancelled"}[wstate]
            tasks[("worker", session)] = {"unit": "hq", "task": "ai:" + label, "actor": label, "state": st,
                                          "detail": "작업자 끊김" if lost else ""}
        faults = {}
        if "control_state" in tb:
            r = db.execute("SELECT kill_at, kill_reason FROM control_state WHERE id=1").fetchone()
            if r and r[0] is not None:
                faults[("hq", "kill")] = "긴급 정지"
        if "clock_guard" in tb:
            r = db.execute("SELECT halted FROM clock_guard WHERE id=1").fetchone()
            if r and r[0] is not None:
                faults[("hq", "clock")] = "시계 이상으로 정지"
        if "unit_links" in tb:
            for unit, st in db.execute("SELECT unit, state FROM unit_links WHERE state != 'connected'"):
                faults[(unit, "link")] = "부서 연결 " + st
        if "unit_faults" in tb:
            for unit, n in db.execute("SELECT unit, consecutive FROM unit_faults WHERE consecutive >= 3"):
                faults[(unit, "fault")] = "연속 실패 %d회" % n
        db.execute("COMMIT")
        return tasks, faults
    finally:
        db.close()


def engine_src(db_path):
    """flow/v1 계약 7절: 출처 이름 = engine:{instance 앞 8자}. 못 읽으면 'engine' (이름만, 동작 영향 없음)."""
    try:
        db = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
        try:
            inst = db.execute("SELECT instance FROM control_state WHERE id=1").fetchone()
        finally:
            db.close()
        return "engine:" + (inst[0][:8] if inst and inst[0] else "local")
    except Exception:
        return "engine"


def read_approvals(model):
    """approval_queue.build() 결과 → 승인 필요 일감. 대표가 볼 일(decide·unclassified)만. 조회 실패 저장소는 장애로."""
    tasks, faults = {}, {}
    for r in model.get("rows", []):
        if r["group"] in ("decide", "unclassified"):
            tasks[("pr", r["repo"], r["number"])] = {"unit": "approvals", "task": "%s#%d" % (r["repo"], r["number"]),
                                                     "actor": "", "state": "approval", "detail": r["state"],
                                                     "ref": "%s#%d@%s" % (r["repo"], r["number"], (r["head"] or "")[:7])}
        elif r["group"] == "failed":
            faults[("approvals", "read:" + r["repo"])] = "승인 목록 조회 실패"
    if not model.get("complete", True) and not faults:
        faults[("approvals", "read")] = "승인 목록이 일부만 읽힘"
    return tasks, faults


def read_status(rows):
    """status.rows() → 프로젝트 보고 일감. 보고 없음은 만들지 않는다."""
    tasks = {}
    for r in rows:
        if r.get("at_kst"):
            bad = r["state"] == "막힘"
            tasks[("status", r["unit"])] = {"unit": r["unit"], "task": "status-report", "actor": "report",
                                            "state": "fail" if bad else "ok", "detail": "막힘 보고" if bad else "정상 보고"}
    return tasks, {}


class Hub:
    """출처들을 한 번에 읽어 LiveState 에 반영. poll(now) 를 주기적으로 부르면 된다 (스레드·네트워크 없음)."""

    def __init__(self, state, sources):
        """sources: {이름: now → (tasks, faults)}"""
        self.state, self.fns = state, dict(sources)
        self.obs = {n: Observer(n, state) for n in self.fns}
        self.errors = {}

    def poll(self, now):
        for name, fn in self.fns.items():
            ob = self.obs[name]
            try:
                tasks, faults = fn(now)
            except Exception as e:                           # 읽기 실패 = 장애로 드러내고 박동은 멈춤
                self.errors[name] = type(e).__name__
                self._fault_only(ob, now, name, e)
                continue
            self.errors.pop(name, None)
            if name == "approvals":
                gone = set(ob.prev) - set(tasks)
                for k in gone:                                # 목록에서 사라진 승인 건은 결과를 모르므로 '취소됨'으로 표시
                    t = dict(ob.prev[k]); t.update(state="cancelled", detail="목록에서 사라짐(결과는 승인 원장 확인)")
                    tasks[k] = t
            faults = dict(faults)
            ob.observe(now, tasks, faults)

    @staticmethod
    def _fault_only(ob, now, name, e):
        key = ("hub", "source:" + name)
        if key not in ob.faults:
            ob._emit("fault", now, unit="hub", ref="source:" + name, detail="출처 읽기 실패: " + type(e).__name__)
            ob.faults[key] = True      # 표식만 (화면으로 안 감)
