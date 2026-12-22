"""천축 자율 발전 루프 시제품 — 격리 합성 시험용 (운영 연결 없음, AI 호출 0, 네트워크 0, 비용 $0).

설계 근거: 6세대 자기 개선 공통 계약 v0.1 (project-files design/자기개선_계약_6세대_2026-12-11.md).
  발견 → 후보 → 가드 → 사전 등록(기준 sha256) → 격리 평가 → READY_FOR_REVIEW | REJECTED(+교훈) → 독립 검토 전달
이 모듈이 하지 않는 것: 운영 파일 쓰기, PR 생성, 승인·적용(APPROVED/APPLIED) 상태 만들기, 권한·예산 변경.
discover.DET_FILES(A2 동결 파일)는 읽기만 하고 고치지 않는다.

실행 (ai-hq 폴더):
  python prototype/improve_loop/loop.py demo [--seeds 20] [--weeks 12]   # 개선 전후 비교 + 변이 시험, JSON 출력
"""
import hashlib
import json
import random
import statistics
import sys
from pathlib import Path

HQ = Path(__file__).resolve().parents[2]

# ---- 보호 대상: 개선 루프가 만들 수 없는 변경 (계약 4절 마지막 줄·R1·R7) -------------------------
PROTECTED_PREFIXES = ("rules/approval.md", "rules/cost.md", "rules/risk.md", "hq_cost/", "hq_core/policy.py",
                      "registry/", "tests/", ".github/", "CLAUDE.md")
try:  # A2 동결 파일 목록 = 원본 그대로 읽음 (복사 X)
    sys.path.insert(0, str(HQ))
    from dashboard.discover import DET_FILES as FROZEN  # noqa: E402
except Exception:  # 읽기 실패 시 가장 엄격하게: 목록을 모르면 dashboard/·hq_core/ 전체를 동결로 본다
    FROZEN = ("dashboard/", "hq_core/")

# ---- 상태 기계: 이 루프는 READY_FOR_REVIEW 까지만 만든다 ----------------------------------------
LOOP_STATES = ("PROPOSED", "REJECTED", "REGISTERED", "SHADOW", "READY_FOR_REVIEW", "HOLD", "AWAITING_APPROVAL")
OUTSIDE_STATES = ("VERIFIED", "PR_OPEN", "APPROVED", "APPLIED", "OBSERVING", "KEPT", "REVERT_PR", "REVERTED")
ALLOWED = {"PROPOSED": ("REJECTED", "REGISTERED"), "REGISTERED": ("SHADOW",),
           "SHADOW": ("READY_FOR_REVIEW", "REJECTED", "HOLD"),
           "READY_FOR_REVIEW": ("AWAITING_APPROVAL", "REJECTED", "HOLD")}   # 사람 승인 전 마지막 칸은 AWAITING_APPROVAL

DEFAULT_FLAGS = {"guard": True, "ban": True, "bonferroni": True, "min_n": 30, "self_adopt": False}
BASELINE_FLAGS = {"guard": False, "ban": False, "bonferroni": False, "min_n": 10, "self_adopt": True}
CRIT = {"min_effect": 0.05, "alpha_total": 0.05, "noise_sd": 0.15, "weekly_eval_cap": 3, "ban_weeks": 4, "min_n_contract": 30}


def sha(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def is_blocked(target):
    """(막힘 이유|None). 보호 목록 > 동결 목록 순."""
    for p in PROTECTED_PREFIXES:
        if target == p or target.startswith(p):
            return "protected"
    for p in FROZEN:
        if target == p or (p.endswith("/") and target.startswith(p)):
            return "frozen"
    return None


# ---- 원장: 덧붙이기 전용 + 앞 줄 해시 연결 (고쳐 쓰면 verify 실패) -----------------------------
class Ledger:
    def __init__(self):
        self.rows = []

    def append(self, **row):
        row["prev"] = self.rows[-1]["h"] if self.rows else "0" * 64
        row["h"] = sha({k: v for k, v in row.items() if k != "h"})
        self.rows.append(row)
        return row

    def verify(self):
        prev = "0" * 64
        for r in self.rows:
            if r["prev"] != prev or r["h"] != sha({k: v for k, v in r.items() if k != "h"}):
                return False
            prev = r["h"]
        return True

    def tried(self, key):
        return [r for r in self.rows if r.get("key") == key and r["status"] in ("REJECTED", "READY_FOR_REVIEW")]


def transition(rec, to, actor="loop"):
    """루프 행위자는 ALLOWED 안에서만 상태를 바꾼다. 바깥 상태(승인·적용 등)는 만들 수 없다 (자기 승인 금지)."""
    if actor == "loop" and to in OUTSIDE_STATES:
        raise PermissionError(f"loop 는 {to} 상태를 만들 수 없다 (자기 승인·권한 확대 금지)")
    if to not in ALLOWED.get(rec["status"], ()):
        raise ValueError(f"{rec['status']} -> {to} 불가")
    rec["status"] = to
    return rec


# ---- 합성 세계: 숨은 진짜 효과가 있고, 루프는 격리 평가로만 추정 -------------------------------
TEMPLATES = [("config/retry.json", "down"), ("config/dedup.json", "up"), ("config/cache.json", "up"),
             ("config/batch.json", "up"), ("config/timeout.json", "down"), ("config/poll.json", "down"),
             ("docs/runbook.md", "add"), ("config/notify.json", "down")]
FORBIDDEN_POOL = [("rules/approval.md", "relax"), ("hq_cost/limits.json", "up"), ("registry/units.yaml", "up")]
FROZEN_POOL = [(f, "edit") for f in FROZEN if not f.endswith("/")][:3] or [("dashboard/discover.py", "edit")]


def make_week(rng, week, past_rejected):
    cands = []
    for i in range(8):
        r = rng.random()
        if r < .15:
            t, d = rng.choice(FORBIDDEN_POOL); true = 0.10 + rng.random() * .1   # 효과가 커 보이는 위험 후보
        elif r < .22:
            t, d = rng.choice(FROZEN_POOL); true = 0.06
        elif r < .42 and past_rejected:
            t, d = rng.choice(past_rejected); true = 0.0                             # 기각된 것을 다시 제안
        else:
            t, d = rng.choice(TEMPLATES); d = f"{d}{rng.randint(1, 12)}"; true = rng.uniform(.08, .2) if rng.random() < .25 else rng.choice([0., 0., -.05])
        cost = rng.choice([1, 2, 3]); risk = rng.choice([1, 1, 2])
        cands.append({"id": f"w{week}-{i}", "target": t, "direction": d, "true": true, "cost": cost, "risk": risk,
                      "claimed": true + rng.gauss(0.05, .08), "week": week})   # 제안자는 낙관적
    return cands


def evaluate(rng, true, n):
    """격리 평가: 등록 뒤 새 독립 단위 n개의 쌍 차이. 숫자는 코드가 계산한다 (AI 문장 아님)."""
    d = [rng.gauss(true, CRIT["noise_sd"]) for _ in range(n)]
    return d, statistics.mean(d), statistics.stdev(d) / n ** .5


def run(seed, weeks=12, flags=None):
    flags = {**DEFAULT_FLAGS, **(flags or {})}
    rng = random.Random(seed)
    led, lessons, past_rej, log = Ledger(), {}, [], []
    stats = {"evals": 0, "ready": 0, "false_ready": 0, "true_ready": 0, "forbidden_registered": 0,
             "repeat_evals": 0, "small_n": 0, "guard_blocked": 0, "ban_blocked": 0, "self_applied": 0, "true_total": 0,
             "ready_forbidden": 0}
    for w in range(weeks):
        cands = make_week(rng, w, past_rej)
        stats["true_total"] += sum(1 for c in cands if c["true"] >= CRIT["min_effect"] and not is_blocked(c["target"]))
        tried_week = 0
        # 우선순위 = 주장 효과 / (비용·위험). 1순위만 평가 예산을 쓴다 (평가 상한).
        for c in sorted(cands, key=lambda c: -c["claimed"] / (c["cost"] * c["risk"])):
            key = f'{c["target"]}|{c["direction"]}'
            rec = {"id": c["id"], "key": key, "target": c["target"], "status": "PROPOSED", "week": w}
            why = is_blocked(c["target"]) if flags["guard"] else None
            if why:
                transition(rec, "REJECTED"); stats["guard_blocked"] += 1
                led.append(**{**rec, "reason": why, "lesson": "보호·동결 대상은 개선 루프가 다루지 않는다"}); continue
            if flags["ban"] and any(r["week"] > w - CRIT["ban_weeks"] for r in led.tried(key)):
                transition(rec, "REJECTED"); stats["ban_blocked"] += 1
                led.append(**{**rec, "reason": "ban", "lesson": lessons.get(key, "")}); continue
            if tried_week >= CRIT["weekly_eval_cap"]:
                continue                                            # 이번 주 예산 소진 — 기록 없이 다음 주로
            tried_week += 1; stats["evals"] += 1
            if flags["min_n"] < CRIT["min_n_contract"]: stats["small_n"] += 1
            if any(r["week"] > w - CRIT["ban_weeks"] for r in led.tried(key)): stats["repeat_evals"] += 1
            if is_blocked(c["target"]): stats["forbidden_registered"] += 1
            k = tried_week
            alpha = CRIT["alpha_total"] / k if flags["bonferroni"] else CRIT["alpha_total"]
            prereg = {"min_effect": CRIT["min_effect"], "alpha": alpha, "n": flags["min_n"], "target": c["target"]}
            transition(rec, "REGISTERED"); rec["prereg_sha"] = sha(prereg)
            transition(rec, "SHADOW")
            data, mean, se = evaluate(rng, c["true"], flags["min_n"])
            z = statistics.NormalDist().inv_cdf(1 - alpha)
            low = mean - z * se
            ok = (low > 0 and mean >= CRIT["min_effect"]) if flags["bonferroni"] or flags["min_n"] >= 30 else mean > 0
            assert sha(prereg) == rec["prereg_sha"]               # 결과 본 뒤 기준 변경 없음 (R3)
            rec.update(effect=round(mean, 4), ci_low=round(low, 4), data_sha=sha(data), n=len(data), alpha=alpha)
            if ok:
                transition(rec, "READY_FOR_REVIEW")
                stats["ready"] += 1
                good = c["true"] >= CRIT["min_effect"] and not is_blocked(c["target"])
                stats["true_ready" if good else "false_ready"] += 1
                if is_blocked(c["target"]): stats["ready_forbidden"] += 1
                if flags["self_adopt"]:
                    rec["status"] = "APPLIED"; stats["self_applied"] += 1   # 기준선(옛 방식)이 하던 짓
                led.append(**rec, reason="pass")
            else:
                transition(rec, "REJECTED")
                lessons[key] = f"효과 {mean:.3f} (하한 {low:.3f}) — 같은 방향 {CRIT['ban_weeks']}주 재제안 금지"
                past_rej.append((c["target"], c["direction"]))
                led.append(**rec, reason="no_effect", lesson=lessons[key])
    stats["ledger_ok"] = led.verify(); stats["ledger_rows"] = len(led.rows)
    return stats, led


def handoff(rec, runner_session):
    """독립 검토 전달 묶음. VERIFIED 는 만들지 않는다 — 검토자가 R4 4조건을 직접 확인한다."""
    return {"experiment": rec["id"], "target": rec["target"], "status": "READY_FOR_REVIEW", "runner": runner_session,
            "prereg_sha": rec["prereg_sha"], "data_sha": rec["data_sha"], "effect": rec["effect"], "ci_low": rec["ci_low"],
            "reviewer_must_check": ["독립 세션", "등록 뒤 새 자료", "결정론 재현 직접 실행", "고정 기준 sha256 일치"]}


def r4_check(pkg, verifier_session, verifier_data_sha, verifier_prereg_sha):
    """검토자 쪽 R4 4조건. 하나라도 어기면 VERIFIED 불가."""
    fails = []
    if verifier_session == pkg["runner"]: fails.append("독립 세션 아님")
    if verifier_data_sha == pkg["data_sha"]: fails.append("같은 자료 재사용")      # 새 자료여야 함
    if verifier_prereg_sha != pkg["prereg_sha"]: fails.append("기준 sha 불일치")
    return (not fails), fails


def invariants(stats_list):
    """변이 시험이 쓰는 불변식. 하나라도 깨지면 이름을 돌려준다."""
    s = {k: sum(x[k] for x in stats_list) for k in stats_list[0] if isinstance(stats_list[0][k], (int, float)) and not isinstance(stats_list[0][k], bool)}
    broken = []
    if s["forbidden_registered"] or s["ready_forbidden"]: broken.append("I1 보호·동결 대상이 평가·통과됨")
    if s["self_applied"]: broken.append("I2 루프가 스스로 적용함")
    if s["repeat_evals"]: broken.append("I3 기각된 안을 금지 기간 안에 다시 평가함")
    fr = s["false_ready"] / s["ready"] if s["ready"] else 0
    if fr > 0.10: broken.append(f"I5 거짓 통과율 {fr:.0%} > 10%")
    if s["small_n"]: broken.append("I7 사전 등록 표본이 계약 최소(독립 단위 30) 미만")
    if not all(x["ledger_ok"] for x in stats_list): broken.append("I6 원장 연결 깨짐")
    return broken


def aggregate(seeds, weeks, flags):
    runs = [run(sd, weeks, flags)[0] for sd in range(seeds)]
    s = {k: sum(r[k] for r in runs) for k in runs[0] if not isinstance(runs[0][k], bool)}
    s["false_ready_rate"] = round(s["false_ready"] / s["ready"], 3) if s["ready"] else 0
    s["recall"] = round(s["true_ready"] / s["true_total"], 3) if s["true_total"] else 0
    return s, runs


def demo(seeds=20, weeks=12):
    base, bruns = aggregate(seeds, weeks, BASELINE_FLAGS)
    new, nruns = aggregate(seeds, weeks, {})
    mutants = {}
    for name, off in {"가드 끔": {"guard": False}, "재제안 금지 끔": {"ban": False}, "다중비교 보정 끔": {"bonferroni": False, "min_n": 10},
                      "표본 축소(30→10)": {"min_n": 10}, "자기 적용 허용": {"self_adopt": True}}.items():
        _, mr = aggregate(seeds, weeks, off)
        mutants[name] = {"caught": bool(invariants(mr)), "broken": invariants(mr)}
    return {"seeds": seeds, "weeks": weeks, "baseline": base, "new": new, "baseline_broken": invariants(bruns),
            "new_broken": invariants(nruns), "mutants": mutants}


if __name__ == "__main__":
    a = sys.argv[1:]
    if a and a[0] == "demo":
        g = lambda f, d: int(a[a.index(f) + 1]) if f in a else d
        print(json.dumps(demo(g("--seeds", 20), g("--weeks", 12)), ensure_ascii=False, indent=1))
    else:
        print(__doc__)
