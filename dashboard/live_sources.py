"""실시간 관제 출처 어댑터 (읽기만). 기존 기록을 live_state 사건으로 바꾼다. 새 기록 형식을 만들지 않는다.

- queue_events: hq_core 큐 DB 의 events 표 (읽기 전용으로 열기). 일감 id 만 쓰고 payload 는 읽지 않는다.
- status_events: dashboard/status.py 가 모은 부서별 한 줄 보고. 비어 있지 않은 '막힌 점'은 fault.
"""
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

KST = timezone(timedelta(hours=9))
# 큐 상태 → 사건. queued 는 '아직 안 함'이라 사건 없음 (화면엔 NOT_RUN 으로 남음).
_QUEUE = {"running": ("task_start", None), "retry_wait": ("task_progress", None),
          "succeeded": ("task_end", "ok"), "failed": ("task_end", "fail"),
          "cancelled": ("task_end", "cancelled"), "blocked": ("task_hold", None)}


def queue_events(db_path, src, unit, actor="queue", after_seq=-1):
    """큐 DB 를 읽기 전용으로 열어 seq(= events.id − 1, 0부터) > after_seq 인 사건을 순서대로. 못 열면 빈 목록 (지어내지 않음)."""
    p = Path(db_path)
    if not p.exists():
        return []
    try:
        db = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
        try:
            rows = db.execute("SELECT id, job, state, at, reason FROM events WHERE id > ? ORDER BY id",
                              (after_seq + 1,)).fetchall()
        finally:
            db.close()
    except sqlite3.Error:
        return []
    out = []
    for eid, job, state, at, reason in rows:
        m = _QUEUE.get(state)
        if not m:
            # 사건은 없어도 순번은 이어져야 누락으로 오인하지 않는다 → 박동으로 채움
            out.append({"src": src, "seq": eid - 1, "at": at, "unit": unit, "kind": "heartbeat"})
            continue
        ev = {"src": src, "seq": eid - 1, "at": at, "unit": unit, "kind": m[0], "actor": actor,
              "task": "job-%d" % job, "detail": str(reason or "")}
        if m[1]:
            ev["result"] = m[1]
        if m[0] == "task_progress":
            ev["pct"] = 0
        out.append(ev)
    return out


def status_events(rows, src="status-log"):
    """status.rows() 결과 → 사건. 보고 없음은 사건 없음. seq 는 부서 순서대로 0부터."""
    out = []
    for i, r in enumerate(x for x in rows if x.get("at_kst")):
        at = int(datetime.strptime(r["at_kst"], "%Y-%m-%d %H:%M").replace(tzinfo=KST).timestamp() * 1000)
        blocked = r["state"] == "막힘"
        out.append({"src": src, "seq": i, "at": at, "unit": r["unit"], "kind": "task_end", "actor": "report",
                    "task": "status-report", "result": "fail" if blocked else "ok",
                    "detail": r["blocked"] if blocked else r["done"]})
    return out
