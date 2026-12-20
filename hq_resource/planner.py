"""제한된 사용량 안에서 업무 우선순위·예산 계층·소진 시 재배정을 계산한다 (순수 계산, 실행·승인 권한 없음).

- 이 모듈은 '계획'만 낸다. 승인·유료 전환·예비비 사용은 NEEDS_APPROVAL 로 표시할 뿐 스스로 풀지 않는다.
- 자원 선택 규칙은 hq_core/router.py `_fits`·`select` 와 같은 순서(적합성 → 정형 코드 우선 → 가용 → 비용)다.
  tests/test_resource_planner.py 가 실제 Router 와 같은 결론을 내는지 대조한다.
"""
from . import server as srv

MICRO = 1_000_000
# Console 예산 정책(사용자 12-11, docs/CONSOLE_BUDGET_POLICY.md): $40 경고·$64 비필수 제한·$80 신규 유료 차단·$100 초과 금지
TIERS = (("NORMAL", 0), ("WARN", 40 * MICRO), ("RESTRICT", 64 * MICRO), ("BLOCK_NEW", 80 * MICRO))
HARD_CEILING = 100 * MICRO
INTERNAL_CEILING = 50 * MICRO   # hq_cost 코드 천장(더 엄격). 연결 전에는 참고값

RUN, DEFER, DUPLICATE, NEEDS_APPROVAL, DENIED = "RUN", "DEFER", "DUPLICATE", "NEEDS_APPROVAL", "DENIED"


def tier(total_micro):
    name = TIERS[0][0]
    for n, edge in TIERS:
        if total_micro >= edge:
            name = n
    return "FORBIDDEN" if total_micro > HARD_CEILING else name


def budget_state(committed, reserved=0, pending=0, unattributed=0):
    """확정 + 예약 + PENDING + 귀속 불명을 모두 합산(정책 합산 규칙). 음수·비정수는 거부."""
    parts = (committed, reserved, pending, unattributed)
    if any(type(p) is not int or p < 0 for p in parts):
        raise ValueError("budget parts must be non-negative integers (micro-USD)")
    return {"total": sum(parts), "parts": parts}


def _fits(res, t):
    """router._fits 와 같은 순서·같은 이유 문구."""
    if not res["approved"]:
        return "not approved"
    if res["kind"] == "api" and res["cost_per_call"] == 0:
        return "cost unverified"
    if not set(t["caps"]) <= set(res["caps"]):
        return "missing capability"
    if res["quality"] < t["quality"]:
        return "quality too low"
    if res["max_risk"] < t["risk"]:
        return "risk too high"
    if res["data_max"] < t["sensitivity"]:
        return "data too sensitive"
    if t["calls"] > res["calls_per_window"]:
        return "task larger than window"
    return None


def priority(t):
    """높을수록 먼저. 필수 > 가치/비용 밀도. 마감 임박은 가중."""
    urgency = 1.0 + (1.0 if t.get("deadline_s", 10**9) <= 3600 else 0.0)
    weight = 1.0 + t["calls"] / 10.0 + t.get("est_cost_micro", 0) / MICRO
    return (1 if t.get("essential") else 0, t["value"] * urgency / weight)


def _validate(t):
    for k in ("id", "project", "kind", "caps", "quality", "risk", "sensitivity", "calls", "value"):
        if k not in t:
            raise ValueError("task missing %s" % k)
    if type(t["calls"]) is not int or t["calls"] < 1 or not (0 <= t["value"] <= 100):
        raise ValueError("task calls/value out of range")


ACTIVE_UNIT = "active"


def plan(tasks, resources, spend, unit_spent=None, unit_caps=None, pressure="OK", max_running=2, now=0,
         allow_approved=(), unit_status=None):
    """tasks → 배정 결과. resources 는 호출 수 창 잔여(calls_left)를 가진다. 입력은 바꾸지 않는다.

    spend: budget_state(). unit_*: 프로젝트별 월 지출·상한(micro). allow_approved: 사람이 이미 승인한 task id.
    unit_status: {프로젝트: 명부 상태}. 'active' 가 아니거나 목록에 없으면 업무를 계획하지 않는다(DENIED, 닫힌 쪽).
    unit_caps: 유료 자원은 프로젝트 상한 줄이 있어야만 쓴다(줄 없음 = DENIED, '상한 없음 = 무제한' 으로 읽지 않음).
    반환: {'items': [...], 'slots': n, 'tier': 이름, 'total_after': micro, 'calls_used': {res: n}, 'basis': {...}}
    basis = 모의 값과 실제 집행 값의 구분: 비용은 추정, 한도는 모의(실제 게이트 천장은 INTERNAL_CEILING 이 더 엄격).
    """
    for t in tasks:
        _validate(t)
    left = {r["id"]: r["calls_left"] for r in resources}
    total = spend["total"]
    unit_spent = dict(unit_spent or {})
    unit_caps = unit_caps or {}
    unit_status = unit_status or {}
    items, seen = [], {}
    order = sorted(tasks, key=lambda t: (tuple(-x for x in priority(t)), t["id"]))
    slots = srv.slots(pressure, max_running)
    run_count = 0
    for t in order:
        item = {"task": t["id"], "project": t["project"]}
        if unit_status.get(t["project"]) != ACTIVE_UNIT:
            item.update(status=DENIED, reason="unit not active: %s" % unit_status.get(t["project"], "UNKNOWN"))
            items.append(item)
            continue
        key = (t["project"], t["kind"], t.get("input_hash")) if t.get("input_hash") else None
        if key and key in seen:
            item.update(status=DUPLICATE, reason="same input already planned: %s" % seen[key])
            items.append(item)
            continue
        elig, trace = [], []
        for r in resources:
            why = _fits(r, t)
            if why:
                trace.append({"id": r["id"], "excluded": why})
            else:
                elig.append(r)
        if t.get("deterministic_ok") and any(r["kind"] == "deterministic" for r in elig):
            elig = [r for r in elig if r["kind"] == "deterministic"]
        if not elig:
            item.update(status=DENIED, reason="no eligible resource", trace=trace)
            items.append(item)
            continue
        ranked = sorted(elig, key=lambda r: (0 if left[r["id"]] >= t["calls"] else 1,
                                             r["cost_per_call"] * t["calls"], r["id"]))
        best = ranked[0]
        avail = left[best["id"]] >= t["calls"]
        free_unavail = any(r["cost_per_call"] == 0 for r in ranked) and best["cost_per_call"] > 0
        est = best["cost_per_call"] * t["calls"]
        item.update(resource=best["id"], est_cost_micro=est, trace=trace)
        # 1) 자원 소진: 가용 자원 없음 → 가장 빨리 열리는 창까지 미룸 (마감 안이면), 아니면 유료 승인 요청
        if not avail:
            reset = min((r.get("reset_at", now + 10**9) for r in elig if r["cost_per_call"] == 0), default=None)
            if reset is not None and reset - now <= t.get("deadline_s", 10**9):
                item.update(status=DEFER, reason="window exhausted", retry_at=reset)
            else:
                item.update(status=NEEDS_APPROVAL, reason="all free resources exhausted before deadline")
            items.append(item)
            continue
        paid = best["cost_per_call"] > 0
        # 2) 유료 대체(무료가 있었는데 소진돼서 유료로 가는 것)는 사람 승인 필요 (router paid_fallback 과 같음)
        if free_unavail and t["id"] not in allow_approved:
            item.update(status=NEEDS_APPROVAL, reason="paid fallback needs approval")
            items.append(item)
            continue
        # 3) 예산 계층
        if paid:
            after = total + est
            tr = tier(after)
            if after > HARD_CEILING:
                item.update(status=DENIED, reason="above hard ceiling")
                items.append(item)
                continue
            if after >= TIERS[3][1] and t["id"] not in allow_approved:
                item.update(status=NEEDS_APPROVAL, reason="reserve zone (user approval)")
                items.append(item)
                continue
            if tr in ("RESTRICT", "BLOCK_NEW") and not t.get("essential"):
                item.update(status=DENIED, reason="non-essential blocked at %s" % tr)
                items.append(item)
                continue
            cap = unit_caps.get(t["project"])
            if cap is None:
                item.update(status=DENIED, reason="no project cap row")
                items.append(item)
                continue
            if unit_spent.get(t["project"], 0) + est > cap:
                item.update(status=DENIED, reason="project cap")
                items.append(item)
                continue
        # 3b) 유료 단독(무료 후보 없음)도 기본 거부: router allow_paid=False 와 같음(#332). 승인된 task id 만 통과
        if paid and t["id"] not in allow_approved:
            item.update(status=NEEDS_APPROVAL, reason="paid call default-denied (allow_paid=False)")
            items.append(item)
            continue
        # 4) 서버 압력: CRIT 이면 필수 작업만 (slots=0). 그 밖엔 칸 수만큼씩 순서(wave)로 나눠 돈다.
        if slots == 0 and not t.get("essential"):
            item.update(status=DEFER, reason="server critical")
            items.append(item)
            continue
        left[best["id"]] -= t["calls"]
        if paid:
            total += est
            unit_spent[t["project"]] = unit_spent.get(t["project"], 0) + est
        run_count += 1
        item.update(status=RUN, wave=(run_count - 1) // slots if slots else 0, cost_basis="ESTIMATE")
        if paid and total > INTERNAL_CEILING:
            item["over_enforced_ceiling"] = True  # 모의 계층은 통과해도 실제 게이트 천장(월 $50)은 넘음 → 연결 전 구분 표시
        if key:
            seen[key] = t["id"]
        items.append(item)
    return {"items": items, "slots": slots, "tier": tier(total), "total_after": total,
            "basis": {"cost": "ESTIMATE", "limits": "SIMULATED", "enforced": False,
                      "enforced_gate_ceiling_micro": INTERNAL_CEILING, "simulated_hard_ceiling_micro": HARD_CEILING,
                      "over_enforced_ceiling": total > INTERNAL_CEILING},
            "calls_used": {r["id"]: r["calls_left"] - left[r["id"]] for r in resources}}


def summarize(result):
    c = {}
    for i in result["items"]:
        c[i["status"]] = c.get(i["status"], 0) + 1
    return c
