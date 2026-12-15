"""프로젝트 성숙도·종결 판정 초안 (읽기 전용, 네트워크·AI 호출·비용 0).

원본 두 개만 읽는다 — 새 판정 기준을 따로 만들지 않는다.
  registry/maturity.json  프로젝트별 목표·완료 조건(조건마다 5개 차원 + 5개 완료 축 + 근거)
  registry/stages.json    본사 단계·관문 (완료 수준 PLANNED<…<STABLE, 실제 PASS 규칙은 그대로 재사용)
옆 폴더의 형제 저장소(없으면 UNKNOWN)에서 문서 존재·문구·로드맵 체크박스·git 이력을 읽는다.

규칙 (사용자 12-10 완료 수준·GPT 12-15 완료 정의를 코드로 고정)
- 근거가 없거나 읽을 수 없으면 점수 0, 상태 UNKNOWN. 합성 PASS 는 운영 PASS 가 아니다.
- 모의·섀도·페이퍼 성과(simulated)는 합성 점수가 상한이고 운영 준비 판단에 쓰지 않는다. 수익(revenue) 근거는 받지 않는다 (수익화 금지 12-09).
- 판정은 초안(draft)이다. 사업 종료·머지·동결 해제·권한 변경을 하지 않고 하지 못한다. 결정은 사용자.
- 기준 숫자(점수·문턱)는 maturity.json 에 결과 보기 전에 고정한다. 결과가 나빠도 여기서 바꿔 맞추지 않는다.

실행 (ai-hq 폴더에서):
  python dashboard/maturity.py show [--today YYYY-MM-DD]   글로 보기
  python dashboard/maturity.py json                         JSON (dashboard/data 에 쓰지 않음, 화면 연결 없음)
  python dashboard/maturity.py claim <프로젝트> <수준>      '완료' 보고가 근거 수준을 넘는지 검사 (넘으면 종료 1)
"""
import json
import re
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
GOALS = HQ / "registry" / "maturity.json"
STAGES = HQ / "registry" / "stages.json"
KST = timezone(timedelta(hours=9))

# 근거 수준 사다리. 낮은 순.
LADDER = ["none", "design", "code", "synthetic", "real", "stable"]
TO_COMPLETION = {"none": "PLANNED", "design": "DESIGNED", "code": "IMPLEMENTED", "synthetic": "SYNTHETIC_PASS",
                 "real": "OPERATIONAL_PASS", "stable": "STABLE"}
FROM_COMPLETION = {v: k for k, v in TO_COMPLETION.items()}
DIMS = ("dev", "stability", "security", "performance", "automation")
AXES = ("implementation", "test", "review", "ops", "handoff")  # GPT 12-15 '완료 정의' 5축
OPS_AXES = ("ops",)
EVIDENCE_KINDS = ("stage", "gates", "doc", "roadmap")
EFFORT = {"S": 1, "M": 3, "L": 8}


def load(path=GOALS):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def today_kst():
    return datetime.now(KST).date()


def lv(name):
    return LADDER.index(name)


# ---------- 검사 ----------
def validate(cfg, units=None):
    errs = []
    for k in ("points", "thresholds", "dimension_weights", "projects"):
        if k not in cfg:
            errs.append(f"칸 없음: {k}")
    if errs:
        return errs
    if set(cfg["dimension_weights"]) != set(DIMS):
        errs.append("dimension_weights 가 5개 차원과 다름")
    if set(cfg["points"]) != set(LADDER):
        errs.append("points 가 근거 수준 사다리와 다름")
    ids = set()
    for pid, p in cfg["projects"].items():
        if units is not None and pid not in units:
            errs.append(f"{pid}: 조직 명부에 없는 프로젝트")
        if not p.get("goal"):
            errs.append(f"{pid}: 목표(goal) 없음")
        seen = set()
        for c in p.get("criteria", []):
            cid = f"{pid}/{c.get('id')}"
            if cid in ids:
                errs.append(f"{cid}: 조건 id 중복")
            ids.add(cid)
            if c.get("dim") not in DIMS:
                errs.append(f"{cid}: dim 이 5개 차원이 아님")
            if c.get("axis") not in AXES:
                errs.append(f"{cid}: axis 가 5개 완료 축이 아님")
            if c.get("target") not in LADDER[1:]:
                errs.append(f"{cid}: target 이 사다리에 없음")
            if c.get("effort") not in EFFORT:
                errs.append(f"{cid}: effort 는 S·M·L")
            seen.add(c.get("axis"))
            for e in c.get("evidence", []):
                if e.get("kind") not in EVIDENCE_KINDS:
                    errs.append(f"{cid}: 근거 종류 '{e.get('kind')}' 는 받지 않음 (수익 근거 포함)")
                if e.get("kind") == "doc" and e.get("level") not in LADDER[1:]:
                    errs.append(f"{cid}: doc 근거 level 없음")
                if c.get("dim") == "performance" and e.get("kind") != "doc":
                    errs.append(f"{cid}: 성과 조건은 doc 근거만 받음")
                if e.get("kind") == "doc" and e.get("level") == "stable" and not e.get("since"):
                    errs.append(f"{cid}: stable 근거는 since(관측 시작일) 필요")
                if e.get("kind") == "doc" and e.get("level") in ("real", "stable") and not (e.get("at") and e.get("basis_note")):
                    errs.append(f"{cid}: real 근거는 at(관측일)·basis_note(관측 범위) 필요")
                if c.get("dim") == "performance" and e.get("kind") == "doc":
                    if p.get("performance_kind") == "simulated" and not e.get("simulated"):
                        errs.append(f"{cid}: 매매 부서 성과 근거는 simulated:true 만 (실매매·수익 금지)")
                    if p.get("performance_kind") != "simulated" and not e.get("non_revenue"):
                        errs.append(f"{cid}: 성과 근거는 non_revenue:true (수익 근거 금지)")
            if c.get("blocked_by") and c["blocked_by"].get("kind") not in ("approval", "freeze", "date", "user", "external"):
                errs.append(f"{cid}: blocked_by.kind 모름")
    return errs


# ---------- 근거 읽기 ----------
def _sibling(repo, root):
    p = Path(root) / repo
    return p if p.is_dir() else None


def eval_evidence(e, ctx):
    """근거 1개 → {level, result, ok, why}. 읽을 수 없으면 ok=False(UNKNOWN)."""
    kind = e["kind"]
    if kind == "stage":
        stg = {s["id"]: s for s in ctx["stages"]["stages"]}
        lows = []
        for sid in e["ids"]:
            s = stg.get(sid)
            if s is None:
                return {"ok": False, "why": f"단계 {sid} 없음"}
            lows.append(FROM_COMPLETION.get(s.get("completion"), "none"))
        lvl = min(lows, key=lv)
        fail = any("FAIL" in stg[i].get("flags", []) for i in e["ids"])
        return {"ok": True, "level": lvl, "result": "FAIL" if fail else "PASS", "why": f"단계 {','.join(e['ids'])} 최저 {TO_COMPLETION[lvl]}"}
    if kind == "gates":
        gates = [g for g in ctx["stages"]["gates"] if g["kind"] in ("blocker", "verify")]
        if e.get("stages"):
            gates = [g for g in gates if g["stage"] in e["stages"]]
        if not gates:
            return {"ok": False, "why": "관문 없음"}
        real = [g for g in gates if g["status"] == "closed" and any(
            x["level"] == "real" and x["result"] == "PASS" for x in g.get("evidence", []))]
        lvl = "real" if len(real) == len(gates) else "synthetic" if any(
            x["level"] == "synthetic" and x["result"] == "PASS" for g in gates for x in g.get("evidence", [])) else "code"
        return {"ok": True, "level": lvl, "result": "PASS", "why": f"운영 관문 실제 PASS {len(real)}/{len(gates)}"}
    if kind == "doc":
        base = _sibling(e["repo"], ctx["root"])
        if base is None:
            return {"ok": False, "why": f"{e['repo']} 저장소를 못 읽음"}
        f = base / e["path"]
        if not f.is_file():
            return {"ok": False, "why": f"{e['repo']}:{e['path']} 파일 없음"}
        if e.get("contains") and e["contains"] not in f.read_text(encoding="utf-8", errors="replace"):
            return {"ok": False, "why": f"{e['path']} 에 근거 문구 없음"}
        lvl = e["level"]
        if e.get("simulated"):
            lvl = lvl if lv(lvl) <= lv("synthetic") else "synthetic"  # 모의는 합성 점수가 상한
        res = e.get("result", "PASS")
        if lv(lvl) >= lv("real"):
            th = ctx["cfg"]["thresholds"]
            try:
                at = date.fromisoformat(e["at"])
                since = date.fromisoformat(e["since"]) if lvl == "stable" else None
            except (KeyError, ValueError, TypeError):
                return {"ok": False, "why": "관측일(at)·시작일(since) 형식 오류 또는 없음 — 근거로 안 씀"}
            if at > ctx["today"] or (since and since > at):
                return {"ok": False, "why": "관측일이 미래이거나 시작일보다 앞섬 — 근거로 안 씀"}
            age = (ctx["today"] - at).days
            if age >= th["stale_days"]:  # stable 도 마지막 관측이 낡으면 낮춤
                return {"ok": True, "level": "code", "result": res, "stale": True,
                        "why": f"관측 {age}일 전(기한 {th['stale_days']}일 이상이면 낡음) — 낡아 코드 수준으로 낮춤"}
            if lvl == "stable" and (at - since).days < th["stable_min_days"]:
                lvl = "real"  # 관측 기간이 짧으면 stable 로 안 침
        return {"ok": True, "level": lvl, "result": res, "why": f"{e['repo']}:{e['path']}"}
    if kind == "roadmap":
        stats = roadmap_stats(e["repo"], e["path"], ctx["root"])
        if stats is None:
            return {"ok": False, "why": f"{e['repo']} 로드맵을 못 읽음"}
        return {"ok": True, "level": "design", "result": "PASS", "why": f"로드맵 {stats['done']}/{stats['total']} 완료 표시", "stats": stats}
    return {"ok": False, "why": "모르는 근거 종류"}


def roadmap_stats(repo, path, root):
    base = _sibling(repo, root)
    if base is None or not (base / path).is_file():
        return None
    text = (base / path).read_text(encoding="utf-8", errors="replace")
    done = sum(1 for _ in re.finditer(r"^- \[x\]", text, re.M))
    prog = sum(1 for _ in re.finditer(r"^- \[~\]", text, re.M))
    todo = [l for l in text.splitlines() if re.match(r"^- \[ \]", l) and "~~" not in l]
    user = [l for l in todo if "(너)" in l]
    total = done + prog + len(todo)
    return {"done": done, "progress": prog, "open": len(todo), "open_user": len(user), "total": total}


def perf_evidence_ok(e, kind):
    """성과 조건에 받는 근거: 문서(doc)만. 매매 부서는 simulated, 그 밖은 non_revenue 표시 필수 (채점 직전에도 확인)."""
    if e.get("kind") != "doc":
        return False
    return bool(e.get("simulated")) if kind == "simulated" else bool(e.get("non_revenue"))


def criterion_state(c, ctx, perf_kind=None):
    results = []
    for e in c.get("evidence", []):
        if c["dim"] == "performance" and not perf_evidence_ok(e, perf_kind):
            results.append({"ok": False, "why": "성과 근거 규칙 위반(문서·모의/비수익 표시 필요) — 근거로 안 씀"})
            continue
        r = eval_evidence(e, ctx)
        if c["dim"] == "performance" and r.get("ok") and perf_kind == "simulated" and lv(r["level"]) > lv("synthetic"):
            r["level"] = "synthetic"  # 모의 성과는 합성 점수가 상한
        results.append(r)
    valid = [r for r in results if r["ok"] and r["result"] != "FAIL" and "level" in r]
    failed = [r for r in results if r["ok"] and r["result"] == "FAIL"]
    best = max((r["level"] for r in valid if not r.get("stats")), key=lv, default="none")
    if failed:
        state = "FAIL"
    elif not c.get("evidence") or (not valid and any(not r["ok"] for r in results)):
        state = "UNKNOWN"
    elif lv(best) >= lv(c["target"]):
        state = "MET"
    elif best == "none":
        state = "NOT_RUN"
    else:
        state = "PARTIAL"
    return {"id": c["id"], "text": c["text"], "dim": c["dim"], "axis": c["axis"], "target": c["target"],
            "level": best, "state": state, "required": c.get("required", True), "weight": c.get("weight", 1),
            "effort": c["effort"], "blocked_by": c.get("blocked_by"), "evidence": [r["why"] for r in results]}


# ---------- 점수·병목·기대효과 ----------
def score(states, cfg):
    pts = cfg["points"]
    out = {}
    for d in DIMS:
        rows = [s for s in states if s["dim"] == d]
        w = sum(s["weight"] for s in rows)
        out[d] = None if w == 0 else round(sum(s["weight"] * pts["none" if s["state"] in ("FAIL", "UNKNOWN") else s["level"]]
                                               for s in rows) / w, 3)
    return out


def total_score(dim_scores, cfg):
    w = cfg["dimension_weights"]
    used = {d: w[d] for d in DIMS if dim_scores.get(d) is not None}
    return round(sum(dim_scores[d] * x for d, x in used.items()) / sum(used.values()), 3) if used else None


def gains(states, cfg):
    pts = cfg["points"]
    out = []
    for s in states:
        if s["state"] == "MET":
            continue
        cur = pts["none" if s["state"] in ("FAIL", "UNKNOWN") else s["level"]]
        gain = s["weight"] * max(0.0, pts[s["target"]] - cur)
        eff = EFFORT[s["effort"]]
        out.append({"id": s["id"], "gain": round(gain, 3), "effort": eff, "roi": round(gain / eff, 3),
                    "blocked": bool(s["blocked_by"]), "blocked_by": s["blocked_by"], "required": s["required"], "state": s["state"]})
    return sorted(out, key=lambda g: (-g["roi"] if not g["blocked"] else 1, g["id"]))


def churn(repo, root, days, today, cfg):
    """같은 파일이 짧은 기간에 되풀이로 고쳐졌는지(반복 개발 의심). 사실이 아니라 의심 신호."""
    base = _sibling(repo, root)
    if base is None or not (base / ".git").exists():
        return {"ok": False, "why": "git 이력을 못 읽음"}
    since = (today - timedelta(days=days)).isoformat()
    try:
        out = subprocess.run(["git", "-C", str(base), "log", f"--since={since}", "--no-merges", "--name-only", "--format=@@%s"],
                             capture_output=True, text=True, timeout=30, check=True).stdout
    except (subprocess.SubprocessError, OSError):
        return {"ok": False, "why": "git 실행 실패"}
    files, subjects, commits = {}, {}, 0
    for block in out.split("@@")[1:]:
        lines = [l for l in block.splitlines() if l.strip()]
        if not lines:
            continue
        commits += 1
        key = " ".join(re.sub(r"[#\d`]+", "", lines[0]).split()[:2])
        subjects[key] = subjects.get(key, 0) + 1
        for f in lines[1:]:
            if not f.startswith(("data/", "results/", "logs/", "reports/", "ledger/")):  # 자동 산출물은 제외
                files[f] = files.get(f, 0) + 1
    hot = {f: n for f, n in files.items() if n >= cfg["thresholds"]["churn_file_commits"]}
    rep = {k: n for k, n in subjects.items() if n >= cfg["thresholds"]["churn_subject_commits"] and k}
    return {"ok": True, "commits": commits, "hot_files": dict(sorted(hot.items(), key=lambda x: -x[1])[:5]),
            "repeat_subjects": dict(sorted(rep.items(), key=lambda x: -x[1])[:5]), "suspect": bool(hot and rep)}


# ---------- 판정 ----------
def evaluate_project(pid, p, unit, ctx):
    cfg, th = ctx["cfg"], ctx["cfg"]["thresholds"]
    states = [criterion_state(c, ctx, p.get("performance_kind")) for c in p["criteria"]]
    dims = score(states, cfg)
    req = [s for s in states if s["required"]]
    unmet = [s for s in req if s["state"] != "MET"]
    unknown = [s for s in states if s["state"] == "UNKNOWN"]
    ops = [s for s in req if s["axis"] in OPS_AXES]
    code = [s for s in req if s["axis"] not in OPS_AXES]
    ops_ready = bool(ops) and all(s["state"] == "MET" and lv(s["level"]) >= lv("real") for s in ops)
    code_done = bool(code) and all(s["state"] == "MET" for s in code)
    g = gains(states, cfg)
    free = [x for x in g if not x["blocked"]]
    remaining_roi = max((x["roi"] for x in free), default=0.0)
    cur = churn(p["repos"][0], ctx["root"], th["churn_days"], ctx["today"], cfg) if p.get("repos") and ctx["churn"] else {"ok": False, "why": "이력 검사 안 함"}
    weakest = min((s["level"] if s["state"] not in ("FAIL", "UNKNOWN") else "none" for s in req), key=lv, default="none")

    status = (unit or {}).get("status")
    if status == "archived":
        verdict, why = "ARCHIVED", "명부에서 이미 보관(종결) 상태 — 되살리기 금지 확인만"
    elif not states or len(unknown) / len(states) > th["unknown_share_max"]:
        verdict, why = "INSUFFICIENT_EVIDENCE", f"근거를 못 읽은 조건 {len(unknown)}/{len(states)} — 판정 보류, 근거부터 채움"
    elif any(s["state"] == "FAIL" and not s["blocked_by"] for s in req):
        verdict, why = "FIX_FAILURE", "검증 실패 기록이 있는 필수 조건 있음"
    elif unmet and all(s["blocked_by"] for s in unmet):
        verdict, why = "BLOCKED_WAIT", "남은 필수 조건이 전부 승인·동결·날짜·사용자 대기 — 개발로 못 풀음"
    elif unmet:
        verdict, why = "CONTINUE", "개발로 풀 수 있는 필수 조건이 남음"
    elif ops_ready and remaining_roi < th["roi_floor"]:
        verdict, why = "CLOSE_CANDIDATE", "필수 조건 전부 충족, 운영 실제 PASS, 추가 개발 기대효과가 문턱 미만"
    elif ops_ready:
        verdict, why = "HARDEN_OPTIONAL", "필수 충족·운영 PASS 이나 선택 조건에 효과 남음"
    else:
        verdict, why = "STOP_DEV_VERIFY_OPS", "코드·시험은 충족, 운영 실제 PASS 없음 — 개발 추가보다 운영 검증이 먼저"
    if cur.get("suspect") and verdict in ("CONTINUE", "STOP_DEV_VERIFY_OPS"):
        why += " · 같은 파일 반복 수정 의심(근거: 이력 검사)"
    stats = next((r for e in (p.get("roadmap") and [p["roadmap"]] or []) for r in [roadmap_stats(e["repo"], e["path"], ctx["root"])] if r), None)
    return {"id": pid, "name": (unit or {}).get("name", pid), "unit_status": status, "goal": p["goal"], "weakest_level": TO_COMPLETION[weakest],
            "scores": dims, "total": total_score(dims, cfg), "code_state": "DONE" if code_done else "OPEN",
            "ops_ready": ops_ready, "verdict": verdict, "why": why, "unmet_required": [s["id"] for s in unmet],
            "bottlenecks": [x for x in g if x["required"]][:3], "remaining_roi": remaining_roi, "churn": cur,
            "roadmap": stats, "unknown": [s["id"] for s in unknown], "criteria": states,
            "draft": True, "decider": "user", "effect": "none"}


def evaluate(cfg=None, root=None, today=None, churn_on=True, stages=None, units=None):
    cfg = cfg or load()
    root = Path(root) if root else HQ.parent
    ctx = {"cfg": cfg, "root": root, "today": today or today_kst(), "churn": churn_on,
           "stages": stages or json.loads(STAGES.read_text(encoding="utf-8"))}
    if units is None:
        sys.path.insert(0, str(HQ / "dashboard"))
        import registry
        units = registry.by_id(registry.load())
    errs = validate(cfg, units)
    if errs:
        raise ValueError("; ".join(errs))
    return {"as_of": ctx["today"].isoformat(), "draft": True,
            "projects": [evaluate_project(pid, p, units.get(pid), ctx) for pid, p in cfg["projects"].items()]}


def claim_check(result, pid, claimed):
    """'완료' 보고가 근거 수준을 넘으면 (False, 이유). 미검증 완료 보고 방지."""
    if claimed not in FROM_COMPLETION:
        return False, f"모르는 수준 {claimed}"
    row = next((p for p in result["projects"] if p["id"] == pid), None)
    if row is None:
        return False, f"{pid} 판정 자료 없음"
    have = row["weakest_level"]
    if lv(FROM_COMPLETION[claimed]) > lv(FROM_COMPLETION[have]):
        return False, f"{pid}: 보고 {claimed} > 근거 최저 {have} (필수 조건 {row['unmet_required']} 미충족)"
    if lv(FROM_COMPLETION[claimed]) >= lv("real") and not row["ops_ready"]:
        return False, f"{pid}: 운영 실제 PASS 없음 — {claimed} 보고 불가"
    return True, "근거 범위 안"


def render(result):
    L = [f"성숙도·종결 판정 초안 ({result['as_of']}) — 초안일 뿐 종결·머지·동결 해제를 하지 않음"]
    for p in result["projects"]:
        L.append(f"\n[{p['id']}] {p['name']} → {p['verdict']} · 근거 최저 {p['weakest_level']} · 코드 {p['code_state']} · 운영준비 {'예' if p['ops_ready'] else '아니오'}"
                 f" · 총점 {p['total']}")
        L.append(f"  이유: {p['why']}")
        L.append("  차원: " + " ".join(f"{d}={v}" for d, v in p["scores"].items()))
        if p["unmet_required"]:
            L.append("  미충족 필수: " + ", ".join(p["unmet_required"]))
        for b in p["bottlenecks"]:
            L.append(f"  병목: {b['id']} roi {b['roi']}" + (f" (대기: {b['blocked_by']['kind']} {b['blocked_by'].get('note', '')})" if b["blocked"] else ""))
        if p["churn"].get("suspect"):
            L.append(f"  반복 수정 의심: {p['churn']['hot_files']}")
    return "\n".join(L)


def main(argv):
    if not argv or argv[0] not in ("show", "json", "claim"):
        print(__doc__)
        return 2
    today = None
    if "--today" in argv:
        i = argv.index("--today")
        today = date.fromisoformat(argv[i + 1])
        argv = argv[:i] + argv[i + 2:]
    res = evaluate(today=today)
    if argv[0] == "show":
        print(render(res))
    elif argv[0] == "json":
        print(json.dumps(res, ensure_ascii=False, indent=1))
    else:
        ok, why = claim_check(res, argv[1], argv[2])
        print(("PASS " if ok else "REJECT ") + why)
        return 0 if ok else 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
