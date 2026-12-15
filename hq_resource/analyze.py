"""로컬에 받아 둔 비공개 저장소 장부를 읽어 작업별 비용·중복 의심·정형 대체 후보를 JSON 으로 낸다 (읽기 전용).

사용: python -m hq_resource.analyze <workspace 폴더> [profiles.json]
- 장부 위치·열 지도는 코드에 둔다(형식 정보뿐, 수치 없음). 결과 수치는 공개 저장소에 올리지 않는다(비공개 보관함으로).
- profiles.json: {"프로젝트/작업": {structured_input, closed_output, needs_judgment, free_text_out, needs_world_knowledge}}
  — 사람이 작업 정의를 보고 적는다. 없는 작업은 'UNPROFILED'(판정 안 함).
"""
import json
import os
import sys

from hq_cost.costgate import PRICES_MICRO
from . import workload

LEDGERS = (
    ("ai-securities/ledger/api_usage.csv", "securities",
     {"ts": "timestamp_utc", "task": "job", "model": "model", "in_tok": "input_tokens", "out_tok": "output_tokens"}),
    ("chart-ai/results/api_usage.csv", "securities.chart",
     {"ts": "date", "task": "kind", "model": "model", "in_tok": "input_tokens", "out_tok": "output_tokens",
      "cost_usd": "cost_usd", "calls": "calls"}),
)


def run(root, profiles=None):
    profiles = profiles or {}
    price = {m: (i, o) for m, (i, o) in PRICES_MICRO.items()}
    all_calls, files = [], []
    for rel, project, colmap in LEDGERS:
        path = os.path.join(root, rel)
        if not os.path.exists(path):
            files.append({"file": rel, "status": "MISSING"})
            continue
        with open(path, encoding="utf-8") as f:
            calls, skipped = workload.read_csv_calls(f.read(), project, colmap, price)
        files.append({"file": rel, "rows": len(calls), "skipped": skipped})
        all_calls += calls
    stats = workload.per_task(all_calls)
    total = sum(a["cost_micro"] for a in stats.values())
    rows = []
    for (project, task), a in sorted(stats.items(), key=lambda kv: -kv[1]["cost_micro"]):
        prof = profiles.get("%s/%s" % (project, task))
        rows.append({"project": project, "task": task, **a, "share": round(a["cost_micro"] / total, 4) if total else 0,
                     "replace": workload.replaceable(prof) if prof else "UNPROFILED"})
    ratio_cache = sum(1 for c in all_calls if c["in_tok"] and c["out_tok"] > c["in_tok"])
    return {"files": files, "total_micro": total, "tasks": rows,
            "duplicates": workload.duplicates(all_calls), "suspect_same_day": workload.count_unjudged_by_day_collision(all_calls),
            "out_heavier_than_in": ratio_cache, "calls_rows": len(all_calls),
            "replaceable_upper_bound_micro": sum(r["cost_micro"] for r in rows if r["replace"] == "CODE")}


if __name__ == "__main__":
    prof = json.load(open(sys.argv[2], encoding="utf-8")) if len(sys.argv) > 2 else None
    print(json.dumps(run(sys.argv[1], prof), ensure_ascii=False, indent=1))
