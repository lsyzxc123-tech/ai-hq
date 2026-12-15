"""작업 호출 기록 분석: 중복 호출, 정형 코드로 바꿀 수 있는 후보, 작업별 비용·시간.

호출 기록(call) 최소 칸: task(작업 종류), project, model, in_tok, out_tok, cost_micro, ts(초), key(입력 지문, 없으면 None).
"""
import csv
import hashlib
import io


def input_key(*parts):
    """같은 입력이면 같은 지문. 본문을 저장하지 않고 해시만 쓴다."""
    h = hashlib.sha256()
    for p in parts:
        h.update(repr(p).encode())
        h.update(b"\x1f")
    return h.hexdigest()[:16]


def per_task(calls):
    """작업 종류별 호출 수·토큰·비용·평균 토큰."""
    out = {}
    for c in calls:
        a = out.setdefault((c["project"], c["task"]), {"calls": 0, "in_tok": 0, "out_tok": 0, "cost_micro": 0})
        a["calls"] += c.get("n", 1)
        a["in_tok"] += c["in_tok"]
        a["out_tok"] += c["out_tok"]
        a["cost_micro"] += c["cost_micro"]
    for a in out.values():
        a["avg_out_tok"] = a["out_tok"] // a["calls"]
    return out


def duplicates(calls, window_s=86_400):
    """같은 (프로젝트·작업·입력 지문)이 window_s 안에 또 호출된 것. 입력 지문 없는 호출은 판정 불가(UNKNOWN)로 센다."""
    seen, dup, unknown = {}, [], 0
    for c in sorted(calls, key=lambda x: x["ts"]):
        if c.get("key") is None:
            unknown += 1
            continue
        k = (c["project"], c["task"], c["key"])
        first = seen.get(k)
        if first is not None and c["ts"] - first <= window_s:
            dup.append(c)
        else:
            seen[k] = c["ts"]
    return {"duplicate_calls": len(dup), "wasted_micro": sum(c["cost_micro"] for c in dup), "unjudged": unknown,
            "total": len(calls)}


def count_unjudged_by_day_collision(calls):
    """입력 지문이 없는 기록에서 '같은 날 같은 작업·모델' 이 2번 이상인 것 (의심 후보, 확정 아님)."""
    by = {}
    for c in calls:
        if c.get("key") is None:
            by.setdefault((c["project"], c["task"], c["model"], int(c["ts"]) // 86_400), []).append(c)
    return {"suspect_groups": sum(1 for v in by.values() if len(v) > 1),
            "suspect_calls": sum(len(v) - 1 for v in by.values() if len(v) > 1)}


# 정형 코드 대체 판정 — 작업 성격 5개 칸. 값은 사람이 작업 정의에서 적는다(코드가 추측하지 않음).
PROFILE_KEYS = ("structured_input", "closed_output", "needs_judgment", "free_text_out", "needs_world_knowledge")


def replaceable(profile):
    """CODE(정형 코드로 대체 시도 가능) / MODEL(모델 필요) / REVIEW(사람·그림자 비교로 판단).

    대체는 '가능성 판정'일 뿐이다. 실제 전환은 그림자 비교(모델 결과와 코드 결과 일치율)를 통과한 뒤 승인을 받는다.
    """
    if not isinstance(profile, dict) or set(profile) != set(PROFILE_KEYS) or any(type(v) is not bool for v in profile.values()):
        raise ValueError("profile must have exactly %s as booleans" % ", ".join(PROFILE_KEYS))
    p = profile
    if p["needs_judgment"] or p["free_text_out"] or p["needs_world_knowledge"]:
        return "MODEL" if (p["free_text_out"] or p["needs_world_knowledge"]) else "REVIEW"
    if p["structured_input"] and p["closed_output"]:
        return "CODE"
    return "REVIEW"


def shadow_ready(pairs, min_n=30, min_agree=0.95):
    """그림자 비교 결과로 코드 전환을 제안해도 되는지. pairs = [(model_out, code_out), ...].
    표본이 모자라면 'NOT_ENOUGH' (일치율을 말하지 않는다)."""
    n = len(pairs)
    if n < min_n:
        return {"verdict": "NOT_ENOUGH", "n": n}
    agree = sum(1 for a, b in pairs if a == b)
    return {"verdict": "PROPOSE" if agree / n >= min_agree else "KEEP_MODEL", "n": n, "agree": agree}


def savings(calls_by_task, replace_tasks):
    """대체 후보 작업의 월 지출 합(= 최대 절감 상한, 실제 절감 아님)."""
    return sum(a["cost_micro"] for k, a in calls_by_task.items() if k in replace_tasks)


# ---- 장부 읽기 (프로젝트별 열 이름이 달라 열 지도로 맞춘다) ----
def read_csv_calls(text, project, colmap, price_micro_per_mtok=None, default_task="default"):
    """colmap: {'ts','task','model','in_tok','out_tok','cost_usd'(선택)} 값은 CSV 열 이름.
    비용 열이 없으면 price_micro_per_mtok={model:(in,out)} 로 계산, 단가 모르면 cost 를 0 으로 두지 않고 None→0 아님 → 건너뜀 표시."""
    import calendar
    import time
    calls, skipped = [], 0
    for row in csv.DictReader(io.StringIO(text)):
        try:
            raw = row[colmap["ts"]].strip()
            fmt = "%Y-%m-%d %H:%M" if " " in raw else "%Y-%m-%d"
            ts = calendar.timegm(time.strptime(raw, fmt))
            n = int(row[colmap["calls"]]) if "calls" in colmap else 1
            in_t, out_t = int(row[colmap["in_tok"]]), int(row[colmap["out_tok"]])
            model = row[colmap["model"]]
            if "cost_usd" in colmap and row.get(colmap["cost_usd"], "") != "":
                cost = round(float(row[colmap["cost_usd"]]) * 1_000_000)
            elif price_micro_per_mtok and model in price_micro_per_mtok:
                pi, po = price_micro_per_mtok[model]
                cost = (in_t * pi + out_t * po) // 1_000_000
            else:
                skipped += 1
                continue
            task = row[colmap["task"]] if "task" in colmap else default_task
        except (KeyError, ValueError):
            skipped += 1
            continue
        calls.append({"task": task, "project": project, "model": model, "in_tok": in_t, "out_tok": out_t,
                      "cost_micro": cost, "ts": ts, "key": None, "n": n})
    return calls, skipped
