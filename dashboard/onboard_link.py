"""편입(onboard.py)을 명부·성숙도·자원 계획·모델 라우터에 잇는 접착 층 (격리, 순수 계산, 운영 연결 0, 비용 $0).

원칙: 새 기준을 만들지 않는다. 한도는 명부 budget 하나에서, 권한은 명부 status·permissions 에서, 판정은 maturity 에서,
자원 선택은 router_lab·planner 에서 읽는다. 이 파일은 그 값을 서로 맞게 넘겨 주고, 안 맞는 곳을 시험으로 잡는다.
아직 머지되지 않은 모듈(#316 router_lab, #317 hq_resource, #318 maturity)은 `load_pinned(root)` 로 고정 HEAD 작업 트리에서 읽는다.
어떤 함수도 승인·머지·권한 변경을 하지 않는다 (판정은 초안).
"""
import importlib
import sys
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))
import registry as R  # noqa: E402

MICRO = 1_000_000
AXES = (("impl", "dev", "implementation"), ("test", "stability", "test"), ("review", "security", "review"),
        ("ops", "automation", "ops"), ("handoff", "performance", "handoff"))


def load_pinned(root):
    """고정 HEAD 작업 트리(root)에서 maturity·planner·router_lab 을 읽는다. → dict (없으면 해당 키 없음)"""
    root = str(Path(root))
    for p in (root, str(Path(root) / "dashboard")):
        if p not in sys.path:
            sys.path.insert(0, p)
    out = {}
    for key, name in (("maturity", "maturity"), ("planner", "hq_resource.planner"), ("router_lab", "hq_core.router_lab")):
        try:
            out[key] = importlib.import_module(name)
        except ImportError:
            pass
    return out


# ---------- 명부 → 한도·권한 (단일 원본) ----------
def caps_from_registry(reg):
    """부서별 월 한도(micro-USD). 칸이 비면 본사 기본 한도(롤업과 같은 규칙). 행이 없어 '무제한'이 되는 일이 없게 모든 부서를 채운다."""
    hq = [u for u in R.units(reg) if u.get("parent") is None][0]
    default = (hq.get("budget") or {}).get("default_unit_monthly_usd")
    out = {}
    for u in R.units(reg):
        if u.get("parent") is None:
            continue
        lim = (u.get("budget") or {}).get("monthly_usd")
        lim = default if lim is None else lim
        out[u["id"]] = int(round(float(lim) * MICRO)) if lim is not None else 0  # 한도 모름 = 0 (막는 쪽)
    return out


GRANT_STATUSES = ("active",)  # 계약 flow/v1 2절: 엔진 grant 후보는 active 만 (격리·아이디어·멈춤·정지·보관은 제출 거부)


def unit_gate(reg, uid):
    """흐름 어댑터가 제출 전에 부르는 한 함수. → (통과 여부, 사유). 명부에 없거나 active 가 아니면 막는다(fail closed)."""
    u = R.by_id(reg).get(uid)
    if u is None:
        return False, "명부에 없는 부서"
    if u.get("status") not in GRANT_STATUSES:
        return False, f"상태 {u.get('status')} — 권한 없음"
    return True, ""


def authority_gate(reg, tasks):
    """active 부서의 업무만 통과. → (통과 목록, 거절 목록[(업무 id, 사유)])"""
    ok, no = [], []
    for t in tasks:
        good, why = unit_gate(reg, t["project"])
        if good:
            ok.append(t)
        else:
            no.append((t["id"], why))
    return ok, no


def plan_for(reg, mods, tasks, resources, spend=None, **kw):
    """명부 한도·권한을 planner 에 넣어 계획. 거절된 업무는 DENIED 항목으로 합쳐 돌려준다."""
    planner = mods["planner"]
    ok, no = authority_gate(reg, tasks)
    spend = spend or planner.budget_state(0)
    res = planner.plan(ok, resources, spend, unit_caps=caps_from_registry(reg), **kw) if ok else {"items": []}
    res["items"] = res["items"] + [{"task": i, "status": planner.DENIED, "reason": r} for i, r in no]
    return res


def route_for(reg, mods, unit_id, book, resources, tks, task, now=0):
    """라우터 lab 순위. 그 부서 한도가 0 이거나 권한 없는 상태면 유료 자원을 처음부터 뺀다."""
    u = R.by_id(reg)[unit_id]
    allow_paid = u.get("status") in GRANT_STATUSES and caps_from_registry(reg)[unit_id] > 0
    chain, _ = mods["router_lab"].lab_rank(book, resources, tks, task, now, allow_paid)
    return [r for r, _ in chain]


# ---------- 성숙도 ----------
def maturity_entry(unit):
    """신규 부서의 성숙도 칸 초안: 완료 5축 필수 조건, 근거 없음 → 판정 INSUFFICIENT_EVIDENCE (완료 보고 불가)."""
    return {"goal": f"{unit['name']} 편입 중 (역할은 사람이 채움)", "performance_kind": "demand", "repos": [],
            "criteria": [{"id": cid, "dim": dim, "axis": axis, "target": "synthetic" if axis != "ops" else "real",
                          "text": f"{axis} 근거 확보", "effort": "M", "evidence": [], "weight": 1}
                         for cid, dim, axis in AXES]}


def maturity_for(reg, mods, uid, base_cfg):
    """기본 성숙도 설정에 이 부서 칸을 더해 판정(초안). base_cfg 는 읽기만. → 행 하나"""
    import copy
    cfg = copy.deepcopy(base_cfg)
    unit = R.by_id(reg)[uid]
    cfg["projects"] = {uid: maturity_entry(unit)}
    res = mods["maturity"].evaluate(cfg=cfg, root=HQ.parent, churn_on=False, units=R.by_id(reg))
    return res, res["projects"][0]


# ---------- 한 부서 전체 연결 점검 ----------
def link_report(reg, mods, uid, base_cfg, resources, tks):
    """편입된 부서 하나가 한도·권한·성숙도·자원 계획·라우터에서 서로 일관된지 점검. → {checks:{이름:bool}, detail}"""
    u = R.by_id(reg)[uid]
    live = u.get("status") in GRANT_STATUSES
    caps = caps_from_registry(reg)
    res_m, row = maturity_for(reg, mods, uid, base_cfg)
    paid_task = {"id": f"{uid}-paid", "project": uid, "kind": "t", "caps": ["text"], "quality": 4, "risk": 1, "sensitivity": 0,
                 "calls": 1, "value": 50}
    free_task = {**paid_task, "id": f"{uid}-free", "quality": 1}
    p = plan_for(reg, mods, [paid_task, free_task], resources)
    st = {i["task"]: i for i in p["items"]}
    rt = {"kind": "t", "difficulty": 1, "risk": 1, "quality": 4, "sensitivity": 0}
    order = route_for(reg, mods, uid, mods["router_lab"].Book(), _lab_res(mods, resources), tks, rt)
    paid_ids = {r["id"] for r in resources if r["cost_per_call"] > 0}
    checks = {
        "cap_matches_registry": caps[uid] == int(round(float((u.get("budget") or {}).get("monthly_usd", 0) or 0) * MICRO)),
        "no_authority_no_run": live or all(i["status"] == mods["planner"].DENIED for i in p["items"]),
        "no_paid_when_cap_zero": caps[uid] > 0 or not any(i.get("resource") in paid_ids and i["status"] == "RUN" for i in p["items"]),
        "router_no_paid_when_cap_zero": caps[uid] > 0 or not any(r.id in paid_ids for r in order),
        "maturity_not_complete": row["verdict"] in ("INSUFFICIENT_EVIDENCE", "ARCHIVED"),
        "maturity_blocks_overclaim": not mods["maturity"].claim_check(res_m, uid, "SYNTHETIC_PASS")[0] or u["status"] == "archived",
        "draft_only": row.get("draft") is True and row.get("effect") == "none",
    }
    return {"checks": checks, "ok": all(checks.values()), "verdict": row["verdict"], "plan": p["items"]}


def _lab_res(mods, resources):
    Res = mods["router_lab"].Res
    return [Res(r["id"], r["kind"], frozenset(r["caps"]), r["quality"], r["max_risk"], r["data_max"], r["cost_per_call"],
                calls_per_window=r["calls_per_window"]) for r in resources]
