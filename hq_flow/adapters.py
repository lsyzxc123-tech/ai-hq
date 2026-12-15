"""천축 흐름 어댑터 (flow/v1, docs/INTEGRATION_CONTRACT.md). 순수 변환 함수만 — 네트워크·AI·비밀값 없음.

기존 모듈(workplan·router·live_state·memory_index·onboard)을 고치지 않고, 그 사이에서 모양만 바꾼다.
어떤 변환도 승인·권한을 만들지 않는다. 모르는 값은 0 이 아니라 거부(fail closed).
"""
import hashlib
import json
import re

from hq_core.connect import unit_key

FLOW_SCHEMA = "flow/v1"
MICRO = 1_000_000

KINDS = ("research", "design", "build", "test", "report")
DIFFICULTY = {"research": 2, "design": 3, "build": 4, "test": 2, "report": 1}
RISK = {"S": 3, "A": 2, "B": 1, "C": 1}
QUALITY = {"S": 5, "A": 4, "B": 3, "C": 2}
APPROVAL_ACTION = "approve_needed"
WORK_ACTION = "work"
REVIEW_GRADES = ("S", "A")
SUBMIT_STATES = ("READY", "APPROVAL_REQUIRED")
LEVELS = ("SYNTHETIC", "INTEGRATION", "MERGED", "OPS_CONNECTED", "OPS_VERIFIED")
_ID_OK = re.compile(r"[^A-Za-z0-9_-]")
MAX_TEXT = 160


class ContractError(ValueError):
    pass


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def engine_id(text):
    """명부 id → 엔진 부서 이름. 기존 hq_core.connect.unit_key('.'→'_', 1:1) 를 그대로 쓴다(따로 규칙을 만들지 않음).
    명부 id 형식이 아니면 거부."""
    try:
        return unit_key(text)
    except ValueError:
        raise ContractError("명부 id 형식 아님: " + str(text)[:40]) from None


def unit_of_engine(eid):
    return eid.replace("_", ".")  # 명부 id 에는 '_' 가 없으므로 되돌릴 수 있음 (connect.unit_key 주석)


def task_digest(t):
    core = {k: t.get(k) for k in ("kind", "unit", "actions", "writes", "text", "grade")}
    return hashlib.sha256(canonical(core).encode("utf-8")).hexdigest()[:12]


def idem_key(order_id, t, prefix="flow"):
    """flow-{order}-{task}-{digest12}. 엔진 identifier 규칙(콜론·점 불가, 64자) 안. 같은 지시·같은 업무 = 같은 키."""
    order = _ID_OK.sub("_", str(order_id))[:20]
    task = _ID_OK.sub("_", str(t["id"]))[:16]
    key = f"{prefix}-{order}-{task}-{task_digest(t)}"
    if len(key) > 64:
        raise ContractError("키가 너무 김")
    return key


def max_cost_micro(cost_usd):
    if cost_usd == "UNKNOWN" or cost_usd is None:
        raise ContractError("비용 UNKNOWN — 실행 거부")
    if isinstance(cost_usd, bool) or not isinstance(cost_usd, (int, float)) or cost_usd < 0:
        raise ContractError("비용 값")
    return int(round(cost_usd * MICRO))


def route_task(t, sensitivity=1):
    """workplan 업무 → 라우터 task 5칸 (계약 1-③ 표)."""
    kind, grade = t.get("kind"), t.get("grade")
    if kind not in KINDS:
        raise ContractError("알 수 없는 업무 종류")
    if grade not in RISK:
        raise ContractError("알 수 없는 등급")
    risk = RISK[grade]
    if t.get("actions"):
        risk = max(risk, 2)
    return {"kind": kind, "difficulty": DIFFICULTY[kind], "risk": risk, "quality": QUALITY[grade],
            "sensitivity": int(sensitivity)}


def review_task(t, sensitivity=1):
    """등급 S·A 독립 검토 업무: 원 업무와 같은 위험·품질, 종류 review."""
    base = route_task(t, sensitivity)
    return dict(base, kind="review", difficulty=2)


def action_of(t):
    return APPROVAL_ACTION if t.get("state") == "APPROVAL_REQUIRED" else WORK_ACTION


def payload_of(order_id, t):
    """엔진 payload. 현재 엔진(queue.submit)은 합성 정수 1칸 {"value": int}만 받는다 → 업무 digest 에서 만든 고정 정수.
    업무 본문(문장·상관 id)은 흐름 쪽 대장(job_task·orders)에 두고 멱등 키로 묶는다. 실제 본문 운반 = 엔진 스키마 변경(별도 승인)."""
    return {"value": int(task_digest(t)[:5], 16) % 1_000_000}


def task_record(order_id, t):
    """흐름 대장에 두는 업무 본문: 상관 id 와 잘린 문장만 (비밀·원문 전체 X)."""
    text = str(t.get("text", ""))
    return {"schema": FLOW_SCHEMA, "order": str(order_id), "task": t["id"],
            "text": text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1] + "…"}


def dispatchable(t, unit_status):
    """제출 가능 여부와 사유. 계획 상태 + 명부 상태(편입 #313: active 만)."""
    if t.get("state") not in SUBMIT_STATES:
        return False, "계획 상태 " + str(t.get("state"))
    st = unit_status.get(t.get("unit"))
    if st != "active":
        return False, f"부서 상태 {st} (active 아님 — grant 없음)"
    try:
        max_cost_micro(t.get("cost_usd"))
    except ContractError as e:
        return False, str(e)
    return True, ""


# ---------------------------------------------------------------- 엔진 기록 → 관제 사건 (live_state KINDS)

def live_events(db, job_map, src, approvals=None):
    """엔진 events 표 + 승인 결정 기록 → live_state 사건 목록 (seq 0부터 연속).
    job_map = {job id: (unit, task)}. approvals = [(at, job, 'approved'|'rejected')] (흐름이 남긴 서명 결정 순서).
    흐름 밖 일감(job_map 에 없음)은 박동으로 채워 순번만 잇는다 (내용은 지어내지 않음)."""
    rows = db.execute("SELECT id, job, previous, state, at, reason FROM events ORDER BY id").fetchall()
    routes = {r[0]: r[1] for r in db.execute("SELECT job, resource FROM routes").fetchall()}
    merged = [(at, 0, eid, job, prev, state, reason) for eid, job, prev, state, at, reason in rows]
    merged += [(at, 1, i, job, None, "__approval__", dec) for i, (at, job, dec) in enumerate(approvals or [])]
    merged.sort(key=lambda x: (x[0], x[1], x[2]))
    out = []
    for at, _, _, job, prev, state, reason in merged:
        seq = len(out)
        m = job_map.get(job)
        if m is None:
            out.append({"src": src, "seq": seq, "at": at, "unit": "hq", "kind": "heartbeat"})
            continue
        unit, task = m
        base = {"src": src, "seq": seq, "at": at, "unit": unit, "task": task, "actor": routes.get(job, "engine")}
        if state == "__approval__":
            ev = dict(base, kind="approval_resolve", ref=f"job:{job}", decision=reason)
        elif state == "blocked" and reason == "approval required":
            ev = dict(base, kind="approval_request", ref=f"job:{job}", expires=0)
        elif state == "running":
            ev = dict(base, kind="task_start", detail=reason)
        elif state == "retry_wait":
            ev = dict(base, kind="task_progress", pct=0, detail=reason)
        elif state in ("succeeded", "failed", "cancelled"):
            ev = dict(base, kind="task_end", result={"succeeded": "ok", "failed": "fail", "cancelled": "cancelled"}[state],
                      detail=reason)
        elif state == "blocked":
            ev = dict(base, kind="task_hold", detail=reason)
        else:  # queued 등: 화면 상태 변화 없음 → 박동으로 순번 유지
            ev = {"src": src, "seq": seq, "at": at, "unit": unit, "kind": "heartbeat"}
        out.append(ev)
    return out


# ---------------------------------------------------------------- 결과 → 기억 줄 (memory_index decisions 모양)

def memory_rows(order_id, task_rows, at_iso, level, redact, promote_gate):
    """끝난 업무마다 결정 줄 하나. 쓰기 전에 가림(redact) → 관문(promote_gate) 거부면 기록 안 함(사유 종류만)."""
    rows, refused = [], []
    for n, r in enumerate(task_rows, 1):
        ruling = f"{r['state']}: {r.get('reason') or r.get('summary') or ''}".strip()
        text = f"{r.get('subject', '')} {ruling}"
        gate = promote_gate(text)
        if not gate["allowed"]:
            refused.append({"task": r["task"], "kinds": gate["blocked_kinds"]})
            continue
        rows.append({"id": f"F-{order_id}-{n}", "at": at_iso, "subject": redact(str(r.get("subject", r["task"])))[:200],
                     "scope": r["unit"], "ruling": redact(ruling)[:200], "source": "flow", "source_msg": order_id,
                     "order_id": order_id, "task": r["task"], "level": level, "authority": "none"})
    return rows, refused
