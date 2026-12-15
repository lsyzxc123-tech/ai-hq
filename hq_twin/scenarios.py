"""천축 디지털 트윈 시나리오 묶음과 정책 영향 비교 (합성, 비용 $0).

python -m hq_twin                 # 전체 (10·50·100 확장 + 장애 + 정책 비교), 결과 JSON·MD 를 --out 에
python -m hq_twin --quick         # 시험용 짧은 묶음
"""
from __future__ import annotations

import argparse
import json
import os
from dataclasses import replace

from .twin import HOUR, MIN, Config, Fault, PolicyChange, run

KEYS = ("admitted", "succeeded_rate", "latency_all_p95_min", "fairness_jain", "spent_micro", "approvals",
        "policy_requeued_for_approval", "circuit_opens", "failed_attempts", "renew_lost")


def _row(name, r):
    h = r["human_needed"]
    jobs = r["jobs"]
    return {"scenario": name, "projects": r["config"]["projects"], "admitted": r["admitted"],
            "succeeded": jobs.get("succeeded", 0), "failed": jobs.get("failed", 0), "blocked": jobs.get("blocked", 0),
            "succ_rate": r["succeeded_rate"], "p95_min": r["latency_all_p95_min"], "jain": r["fairness_jain"],
            "routes": r["routes"], "deferrals": sum(r["deferrals"].values()), "spent_micro": r["spent_micro"],
            "human": {k: v for k, v in h.items() if v}, "gate": r["gate"], "inv_ok": r["invariants_ok"],
            "wall_s": r["perf"]["wall_s"], "claim_p95_ms": r["perf"]["claim_p95_ms"], "tick_p95_ms": r["perf"]["tick_p95_ms"],
            "db_mb": round(r["perf"]["db_bytes"] / 1e6, 1)}


def scale(hours=24.0, sizes=(10, 50, 100), seed=7):
    return {f"scale-{n}": Config(projects=n, hours=hours, seed=seed,
                                 workers={"code": 1 + n // 50, "claude": 2 + n // 25, "gpt": 2 + n // 25, "api": 1})
            for n in sizes} | {
        "scale-100-heavy": Config(projects=100, hours=min(hours, 12.0), seed=seed, rate_per_hour=6.0,
                                  workers={"code": 3, "claude": 6, "gpt": 6, "api": 1})}


def faults(base: Config):
    # 자원 장애·외부 429 는 그 자원이 실제로 쓰이는 조건(창 넉넉)에서 봐야 한다: 창이 다 찬 시각에 주입하면 아무 일도
    # 안 일어난 것처럼 보인다 (12-15 첫 실행에서 그렇게 잘못 읽을 뻔함). 비교 기준은 'roomy-baseline'.
    h = base.hours
    at = int(h * HOUR / 3)
    return {
        "roomy-baseline": replace(base, claude_calls=5000, gpt_calls=5000),
        "usage-exhaust-window": replace(base, claude_calls=40, gpt_calls=30),
        "usage-429-external": replace(base, claude_calls=5000, gpt_calls=5000, faults=[Fault(at, "quota_429", int(2 * HOUR), "claude", "사용자 대화가 구독 한도 소진")]),
        "server-outage-45m": replace(base, faults=[Fault(at, "server_down", 45 * MIN, None, "A1 정지 가정")]),
        "server-outage-busy": replace(base, rate_per_hour=3.0, faults=[Fault(at + 7 * MIN, "server_down", 45 * MIN, None,
                                                                            "작업이 도는 중 정지")]),
        "resource-down-claude-1h": replace(base, claude_calls=5000, gpt_calls=5000, faults=[Fault(at, "resource_down", HOUR, "claude")]),
        "unit-fault-p003": replace(base, faults=[Fault(at, "unit_fault", int(h * HOUR), "p003", "한 부서 코드 결함")]),
        "kill-drill-30m": replace(base, faults=[Fault(at, "kill", 30 * MIN, None, "비상 정지 훈련")]),
        "unit-archive-p002": replace(base, faults=[Fault(at, "unit_close", 0, "p002", "프로젝트 종료·보관")]),
        "paid-fallback-gated": replace(base, allow_paid=True, cost_gate=True, claude_calls=40, gpt_calls=30,
                                       approval_mode="immediate"),
    }


def policies(base: Config):
    at = int(base.hours * HOUR / 2)
    return {
        "policy-approval-immediate": replace(base, approval_mode="immediate"),
        "policy-approval-batch": replace(base, approval_mode="batch"),
        "policy-approval-never": replace(base, approval_mode="never"),
        "policy-review-needs-approval-midrun": replace(base, policy_changes=[
            PolicyChange(at, "policy", {"approval_actions": ["release", "review"], "auto_limit": 0}, "review 도 승인 대상으로")]),
        "policy-subscription-cut-8x": replace(base, claude_calls=base.claude_calls // 8, gpt_calls=base.gpt_calls // 8),
        "policy-resource-row-update-midrun": replace(base, policy_changes=[
            PolicyChange(at, "resource", {"id": "claude", "kind": "subscription", "provider": "twin", "model": "twin-claude-v2",
                                          "capabilities": ["text"], "quality": 5, "max_risk": 3, "data_max": 2,
                                          "cost_per_call": 0, "window_ms": base.claude_window_ms,
                                          "calls_per_window": base.claude_calls, "needs_approval": False, "approved": True},
                         "모델 판본 교체")]),
        "policy-workers-halved": replace(base, workers={"code": 1, "claude": 1, "gpt": 1, "api": 1}, worker_capacity=2),
    }


def plan_for(quick=False):
    if quick:
        base = Config(projects=10, hours=6, seed=3)
        return {"scale-10": base, **faults(base), **policies(base)}
    base = Config(projects=50, hours=24, seed=11, workers={"code": 2, "claude": 4, "gpt": 4, "api": 1})
    return {**scale(), **faults(base), **policies(base)}


def run_all(quick=False, out=None, only=None):
    results = {}
    plan = plan_for(quick)
    if only:
        plan = {k: v for k, v in plan.items() if k in only}
    for name, cfg in plan.items():
        results[name] = run(cfg)
        print("done", name, results[name]["perf"]["wall_s"], "s", flush=True)
        if out:
            os.makedirs(out, exist_ok=True)
            with open(os.path.join(out, name + ".json"), "w", encoding="utf-8") as f:
                json.dump(results[name], f, ensure_ascii=False, indent=1, default=str)
    table = [_row(n, r) for n, r in results.items()]
    if out:
        os.makedirs(out, exist_ok=True)
        with open(os.path.join(out, "twin_table.json" if not only else f"table-{'_'.join(sorted(only))[:60]}.json"), "w", encoding="utf-8") as f:
            json.dump(table, f, ensure_ascii=False, indent=1, default=str)
    return results, table


def main(argv=None):
    p = argparse.ArgumentParser(description="천축 디지털 트윈 (합성, 운영 분리, 비용 $0)")
    p.add_argument("--quick", action="store_true")
    p.add_argument("--out", default=None)
    p.add_argument("--only", nargs="*", default=None, help="시나리오 이름만 골라 실행")
    p.add_argument("--list", action="store_true")
    a = p.parse_args(argv)
    if a.list:
        print("\n".join(plan_for(a.quick)))
        return 0
    _, table = run_all(a.quick, a.out, a.only)
    for row in table:
        print(json.dumps(row, ensure_ascii=False, default=str))
    bad = [r["scenario"] for r in table if not r["inv_ok"]]
    print("INVARIANTS", "ALL OK" if not bad else "FAIL: " + ",".join(bad))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
