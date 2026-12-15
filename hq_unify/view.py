"""대조 결과 → 부서별 한 줄 보기 + 합계. 대시보드·보고가 따로 계산하지 않고 이 보기만 읽게 하는 것이 목적(연결은 별도 승인).

합계 규칙: 신뢰할 수 있는 상태(OK·AGREE)의 값만 더한다. 모름·STALE·CONFLICT·COPY_ONLY·UNKNOWN_SUBJECT 가 하나라도 있으면
합계에 partial=True 와 빠진 목록을 붙인다 — 일부만 더한 값을 전체인 것처럼 보이지 않게.
"""
TRUSTED = ("OK", "AGREE")


def unit_view(rec, units):
    """units: [{'id','name'}...]. 부서마다 {지표: {value,status,source,kind}}. 값이 없는 칸도 status 로 보인다."""
    by = {}
    for r in rec["rows"]:
        by.setdefault(r["subject"], {})[r["metric"]] = {k: r.get(k) for k in ("value", "status", "source", "kind", "unit")}
    names = {u["id"]: u.get("name", u["id"]) for u in units}
    out = []
    for uid in [*dict.fromkeys([*names, "hq"])]:
        if uid in by:
            out.append({"id": uid, "name": names.get(uid, "본사"), "metrics": by[uid]})
    extra = sorted(s for s in by if s not in names and s != "hq")
    return out, extra


def total(rec, metric):
    """한 지표의 부서 합계. {value, partial, missing:[{subject,status}], counted}"""
    s, counted, missing = 0, 0, []
    for r in rec["rows"]:
        if r["metric"] != metric:
            continue
        if r["status"] in TRUSTED and r["value"] is not None and not isinstance(r["value"], bool):
            s += r["value"]
            counted += 1
        else:
            missing.append({"subject": r["subject"], "status": r["status"]})
    return {"value": round(s, 4), "partial": bool(missing), "missing": missing, "counted": counted}


def dashboard_ready(rec):
    """대시보드가 읽어도 되는 덩어리인지: 충돌·사슬 깨짐이 있으면 ready=False 와 이유 (표시는 하되 '검토 필요' 로)."""
    reasons = []
    if any(r["metric"] == "work_chain_ok" and r["value"] is False for r in rec["rows"]):
        reasons.append("work ledger chain broken")
    if rec["counts"].get("CONFLICT"):
        reasons.append("%d conflicts" % rec["counts"]["CONFLICT"])
    if rec["counts"].get("UNKNOWN_SUBJECT"):
        reasons.append("unregistered subjects")
    return {"ready": not reasons, "reasons": reasons}
