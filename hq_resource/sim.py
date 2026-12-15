"""합성 시나리오. 같은 업무 흐름을 '통제 없음(naive)' 과 '관리(planner)' 로 돌려 전후 차이를 낸다.

모든 값은 합성이다(실측 아님). 시드가 같으면 결과가 같다.
"""
import json
import random

from . import planner
from .planner import MICRO

RES = lambda **k: dict({"approved": True, "quality": 3, "max_risk": 2, "data_max": 1, "cost_per_call": 0,
                        "calls_per_window": 1000, "calls_left": 1000, "reset_at": 0, "caps": ["text"]}, **k)


def resources(sub_calls=40, api_cost=50_000, code=True):
    out = [RES(id="sub", kind="subscription", calls_per_window=sub_calls, calls_left=sub_calls, reset_at=18_000,
               caps=["text", "arith"]),
           RES(id="api", kind="api", quality=5, max_risk=3, cost_per_call=api_cost, caps=["text", "arith"])]
    if code:
        out.append(RES(id="calc", kind="deterministic", quality=5, max_risk=3, data_max=2, caps=["arith"]))
    return out


def workload(seed=1, n=60, dup_rate=0.2, code_rate=0.25):
    """합성 하루 업무. 일부는 같은 입력 중복, 일부는 산술(정형 코드 가능), 일부 필수."""
    rnd = random.Random(seed)
    tasks, hashes = [], []
    for i in range(n):
        arith = rnd.random() < code_rate
        h = None
        if hashes and rnd.random() < dup_rate:
            h = rnd.choice(hashes)
        else:
            h = "h%d" % i
            hashes.append(h)
        tasks.append({"id": "t%03d" % i, "project": rnd.choice(["pta", "securities", "securities.chart"]),
                      "kind": "tally" if arith else "write", "caps": ["arith"] if arith else ["text"],
                      "deterministic_ok": arith, "quality": rnd.choice([2, 3, 3, 4]), "risk": 1, "sensitivity": 0,
                      "calls": rnd.choice([1, 1, 2, 3]), "value": rnd.randint(5, 95),
                      "essential": rnd.random() < 0.1, "input_hash": h,
                      "deadline_s": rnd.choice([1800, 7200, 86_400])})
    return tasks


def naive(tasks, res, total_micro):
    """통제 없음: 들어온 순서, 입력 중복 검사 없음, 가장 먼저 맞는 자원, 소진되면 자동으로 유료로, 예산 확인 없음."""
    left = {r["id"]: r["calls_left"] for r in res}
    spent = total_micro
    ran = dup = 0
    done_essential = 0
    seen = set()
    paid_calls = 0
    for t in tasks:
        cand = [r for r in res if planner._fits(r, t) is None]
        if not cand:
            continue
        pick = next((r for r in cand if left[r["id"]] >= t["calls"] and r["cost_per_call"] == 0), None) or \
            next((r for r in cand if left[r["id"]] >= t["calls"]), None)
        if pick is None:
            continue
        left[pick["id"]] -= t["calls"]
        spent += pick["cost_per_call"] * t["calls"]
        paid_calls += t["calls"] if pick["cost_per_call"] else 0
        ran += 1
        k = (t["project"], t["kind"], t["input_hash"])
        dup += k in seen
        seen.add(k)
        done_essential += bool(t["essential"])
    return {"ran": ran, "duplicates_executed": dup, "spent_micro": spent, "essential_done": done_essential,
            "paid_calls": paid_calls}


def managed(tasks, res, total_micro, pressure="OK", max_running=2):
    r = planner.plan(tasks, res, planner.budget_state(total_micro), pressure=pressure, max_running=max_running,
                     unit_status={p: "active" for p in ("pta", "securities", "securities.chart")},
                     unit_caps={p: 50 * MICRO for p in ("pta", "securities", "securities.chart")})
    c = planner.summarize(r)
    ran = [i for i in r["items"] if i["status"] == "RUN"]
    by = {t["id"]: t for t in tasks}
    return {"ran": len(ran), "duplicates_executed": 0, "spent_micro": r["total_after"],
            "essential_done": sum(1 for i in ran if by[i["task"]]["essential"]),
            "paid_calls": sum(by[i["task"]]["calls"] for i in ran if i.get("est_cost_micro", 0) > 0),
            "status": c, "tier": r["tier"],
            "value_done": sum(by[i["task"]]["value"] for i in ran)}


def value_of(tasks, naive_ran_ids=None):
    return sum(t["value"] for t in tasks)


def scenario(name, seed=1, **kw):
    """이름 있는 시나리오 하나를 돌려 {naive, managed, ...} 를 낸다."""
    n = kw.pop("n", 60)
    tasks = workload(seed, n)
    start = kw.pop("start_micro", 0)
    res = resources(**kw.pop("res", {}))
    out = {"scenario": name, "seed": seed, "tasks": len(tasks), "start_micro": start}
    out["naive"] = naive(tasks, [dict(r) for r in res], start)
    out["managed"] = managed(tasks, [dict(r) for r in res], start, **kw)
    return out


SCENARIOS = {
    "S1_quota_exhaustion": dict(res={"sub_calls": 20}),
    "S2_budget_tier_edge": dict(start_micro=63 * MICRO, res={"sub_calls": 5}),
    "S3_reserve_zone": dict(start_micro=79 * MICRO + 500_000, res={"sub_calls": 5}),
    "S4_server_critical": dict(pressure="CRIT"),
    "S5_server_warn": dict(pressure="WARN", max_running=3),
    "S6_no_code_resource": dict(res={"code": False, "sub_calls": 30}),
}


def run_all(seeds=(1, 2, 3)):
    return [scenario(name, seed=s, **dict(kw)) for name, kw in SCENARIOS.items() for s in seeds]


if __name__ == "__main__":
    print(json.dumps(run_all(), ensure_ascii=False, indent=1))
