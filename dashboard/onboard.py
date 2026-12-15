"""신규 프로젝트 자동 편입 (격리 구현·합성 시험용). 명부·저장소·서버·네트워크 변경 0.

흐름 (E0~E1 초안 + 해제 시험): 감지 → 분류 → 명부 항목 초안 → 설정 초안(로드맵·예산·보안·권한) → 대시보드 연동 검증 → 보관 검증.
- 모든 함수는 메모리의 명부(dict)만 다룬다. units.yaml 을 쓰지 않는다 (실제 등록은 사람이 PR 로, 편입 설계 plan/신규사업_표준편입_틀).
- 이 파일은 registry.py 를 읽기만 한다 (A2 고정 파일 DET_FILES 밖의 새 파일).
- 외부 입력(저장소 목록)은 `org_repos` 인자: [{name, visibility, archived, topics, description}]. 실제 GitHub 읽기는 어댑터(운영 연결, 별도 승인).
  이름·설명은 데이터로만 쓰고 지시로 실행하지 않는다.
- 만든 초안은 권한을 주지 않는다: 항상 quarantined · 예산 0 · 권한 6종 전부 '금지'.
"""
import copy
import re
import sys
import tempfile
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))
import registry as R  # noqa: E402

PERMS = ("merge", "deploy", "secrets", "real_trade", "delete", "spend_over_limit")
PAIR_SUFFIX = ("-engine", "-core", "-site", "-dashboard", "-pipeline", "-inbox")
# 분류 규칙 (위에서부터 첫 일치): (키워드, 부모 id, 담당 후보)
RULES = (
    (("stock", "trade", "trading", "chart", "earnings", "swing", "momentum", "securit"), "securities", "securities-main"),
    (("video", "youtube", "channel", "atlas"), "pta", "pta-main"),
    (("server", "oci", "infra", "cloud"), "oci", "oci-main"),
)
SAFE_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{1,60}$")


def _claude_key(reg, wanted):
    return wanted if wanted in R.claude_projects(reg) else R.UNKNOWN


# ---------- 1. 감지 ----------
def detect(reg, org_repos):
    """명부에 없는 저장소를 묶어 신규 프로젝트 후보로. 보관된 저장소·이름이 위험한 것은 건너뛴다. → [{base, repos, skipped}]"""
    owned = {r["name"] for r in R.repos(reg)}
    skipped, free = [], []
    for r in org_repos or []:
        n = r.get("name", "")
        if n in owned:
            continue
        if r.get("archived"):
            skipped.append((n, "보관된 저장소"))
        elif not SAFE_NAME.match(n):
            skipped.append((n, "이름 형식 위반"))
        else:
            free.append(r)
    groups = {}
    names = {r["name"] for r in free}
    for r in free:
        base = r["name"]
        for s in PAIR_SUFFIX:
            if base.endswith(s) and base[: -len(s)] in names | owned:
                base = base[: -len(s)]
                break
        groups.setdefault(base, []).append(r)
    # 이미 명부 부서가 소유한 저장소의 짝(예: 소유 중 foo + 새 foo-engine)은 후보로 올리지 않고 건너뛴다
    out = []
    for base, rs in sorted(groups.items()):
        if base in owned:
            skipped += [(r["name"], f"소유 저장소 {base} 의 짝 — 해당 부서 항목 수정으로 처리") for r in rs]
            continue
        out.append({"base": base, "repos": rs})
    return {"candidates": out, "skipped": skipped}


# ---------- 2. 분류 ----------
def classify(reg, cand):
    """소속 부서·담당 AI 후보. 근거 키워드를 남긴다. 못 맞추면 본사 직속 격리(사람이 정함)."""
    text = " ".join([cand["base"]] + [str(r.get("description") or "") for r in cand["repos"]]
                    + [t for r in cand["repos"] for t in (r.get("topics") or [])]).lower()
    ids = R.by_id(reg)
    for kws, parent, claude in RULES:
        hit = [k for k in kws if k in text]
        if hit and parent in ids and ids[parent].get("status") in R.LIVE:
            return {"parent": parent, "claude_project": _claude_key(reg, claude), "reason": f"키워드 {hit}", "confident": True}
    hq = [u for u in R.units(reg) if u.get("parent") is None][0]["id"]
    return {"parent": hq, "claude_project": R.UNKNOWN, "reason": "일치 키워드 없음 → 본사 직속, 사람이 정함", "confident": False}


# ---------- 3. 명부 항목 초안 ----------
def draft_unit(reg, cand, cls):
    base = cand["base"]
    uid = (cls["parent"] + "." if cls["parent"] != [u for u in R.units(reg) if u.get("parent") is None][0]["id"] else "") + base
    repos = []
    names = {r["name"] for r in cand["repos"]}
    for r in cand["repos"]:
        engine = r["name"].endswith("-engine") and r.get("visibility") == "public"
        e = {"name": r["name"], "kind": "실행" if engine else "핵심", "visibility": r.get("visibility", "private"),
             "roadmap": "PR" if engine else f"docs/로드맵.md"}
        mate = r["name"][:-7] if r["name"].endswith("-engine") else r["name"] + "-engine"
        if mate in names:
            e["pair"] = mate
        repos.append(e)
    u = {"id": uid, "name": base, "type": "project", "parent": cls["parent"], "aliases": [], "status": "quarantined",
         "role": f"신규 편입 후보 {base} (격리 중, 담당·역할은 사람이 채움)", "capabilities": [],
         "claude_project": cls["claude_project"], "owner": "lsyzxc123-tech", "policies": [],
         "permissions": {k: "금지" for k in PERMS}, "budget": {"monthly_usd": 0},
         "threads": [], "repos": repos, "tokens": []}
    return u


def register(reg, unit):
    out = copy.deepcopy(reg)
    out["units"].append(copy.deepcopy(unit))
    return out


# ---------- 4. 설정 초안 ----------
def _hq(reg):
    return [u for u in R.units(reg) if u.get("parent") is None][0]


def projects_md_apply(reg, text):
    """projects.md(사람이 읽는 표)를 명부에 맞춘 본문. 없는 본사 직속 부서 줄은 새로 만들고, 저장소 칸이 다르면 고친다."""
    lines = text.splitlines()
    for u in R.children(reg, _hq(reg)["id"]):
        want = sorted({r["name"] for r in R.repos(reg) if R.top(reg, r["unit"])["id"] == u["id"]})
        cell = ", ".join(f"lsyzxc123-tech/{n}" for n in want)
        for i, line in enumerate(lines):
            c = [x.strip() for x in line.strip().strip("|").split("|")]
            if len(c) == 7 and c[0] == u["name"]:
                have = {x.strip().split("/")[-1] for x in c[1].split(",") if "/" in x}
                if have != set(want):
                    c[1] = cell
                    lines[i] = "| " + " | ".join(c) + " |"
                break
        else:
            lines.append(f"| {u['name']} | {cell} | 격리 | - | - | - | 신규 편입 후보 |")
    return "\n".join(lines) + "\n"


def projects_md_changes(reg):
    old = (HQ / "projects.md").read_text(encoding="utf-8") if (HQ / "projects.md").exists() else ""
    new = projects_md_apply(reg, old)
    a, b = set(old.splitlines()), set(new.splitlines())
    return {"added_or_changed": sorted(b - a), "removed": sorted(a - b)}

def draft_configs(reg, unit):
    roadmap = (f"# {unit['name']} 로드맵\n\n## 현재 위치\n0 편입 대기 막대 0%\n\n### 0. 편입 (격리)\n"
               "- [ ] 사용자가 역할·담당 확인\n- [ ] 합성 시험 통과\n- [ ] E3(연구 운영) 승인 요청\n")
    return {
        "roadmap_md": roadmap,
        "budget": {"monthly_usd": 0, "note": "격리 중 유료 0. 상향은 사용자 승인(비용 규칙) 뒤"},
        "security": ["비밀값은 저장소에 적지 않음", "실행 저장소는 공개 — 프롬프트·수치 금지(규칙 repos.md)",
                     "토큰은 명부 tokens 에 이름·만료만, 발급은 사용자", "모델 호출 전에 어댑터·장부 선언 필요"],
        "permissions": dict(unit["permissions"]),
        "projects_md_changes": projects_md_changes(reg),
        "approvals_needed": ["저장소 실제 생성·연결(사용자)", "E3 연구 운영", "예산 상향", "토큰 발급"],
    }


# ---------- 5. 검사 (G1·G4·G5 를 경고로) ----------
def check_unit(reg, uid):
    """registry.validate 가 못 보는 구멍을 경고로. → [문자열]"""
    u = R.by_id(reg)[uid]
    w = []
    for k in ("role", "budget", "permissions", "policies"):
        if k not in u:
            w.append(f"G1 필수 칸 없음: {k}")
    if u.get("status") in ("quarantined", "idea"):
        perms = u.get("permissions") or {}
        loose = [k for k in PERMS if perms.get(k) != "금지"]
        if loose:
            w.append(f"G2 격리 부서 권한이 '금지'가 아님: {loose}")
        if (u.get("budget") or {}).get("monthly_usd") not in (0, 0.0):
            w.append("G3 격리 부서 예산이 0 이 아님")
    if u.get("status") == "active" and not u.get("cost_ledger") and not any(r.get("cost_ledger") for r in u.get("repos") or []):
        w.append("G4 운영 중인데 비용 장부 없음")
    if u.get("status") in ("suspended", "archived"):
        if u.get("tokens"):
            w.append("G5 해제된 부서에 토큰 남음")
        if any(r.get("read", True) for r in u.get("repos") or []):
            w.append("G5 해제된 부서 저장소를 본사가 계속 읽음")
    return w


# ---------- 6. 대시보드 연동 검증 ----------
def verify_dashboard(reg, uid):
    """명부 검사 + 대시보드가 읽는 조회 함수들이 새 부서를 실제로 보여 주는지 (메모리). → {ok, errors, shown}"""
    u = R.by_id(reg)[uid]
    err, warn = R.validate(reg)
    with tempfile.TemporaryDirectory() as t:
        hq = Path(t)
        (hq / "dashboard").mkdir()
        tm = (HQ / "dashboard" / "tokens.md").read_text(encoding="utf-8")
        (hq / "dashboard" / "tokens.md").write_text(R.render_tokens_md(tm, reg), encoding="utf-8")
        pm = (HQ / "projects.md").read_text(encoding="utf-8") if (HQ / "projects.md").exists() else ""
        (hq / "projects.md").write_text(projects_md_apply(reg, pm), encoding="utf-8")
        err += R.check_docs(reg, hq=hq)
    shown = {
        "tree": any(r.get("id") == uid or (isinstance(r, dict) and uid in str(r)) for r in R.tree_rows(reg)),
        "repos": all(r["name"] in {x["name"] for x in R.repos(reg)} for r in u["repos"]),
        "inherited_policies": R.effective_policies(reg, uid),
        "permissions": R.effective_permissions(reg, uid),
        "roadmap_links": [x for x in R.roadmap_links(reg) if x[1] in {r["name"] for r in u["repos"]}],
    }
    mine = [e for e in err if uid in e or any(r["name"] in e for r in u["repos"])]
    return {"ok": not err, "errors": err, "mine": mine, "shown": shown, "warnings": check_unit(reg, uid)}


# ---------- 7. 종료·보관 ----------
def retire(reg, uid):
    """D0 정지 → D1 읽기 중단 → D2 토큰 비움(폐기는 사용자) → D3 보관. 삭제 없음. → (새 명부, 사용자 할 일)"""
    out = copy.deepcopy(reg)
    u = R.by_id(out)[uid]
    kids = [k["id"] for k in R.children(out, uid) if k.get("status") in R.LIVE]
    if kids:
        raise ValueError(f"하위 운영 부서 있음: {kids}")
    todo = []
    u["status"] = "suspended"
    for r in u.get("repos") or []:
        r["read"] = False
    if u.get("tokens"):
        todo += [f"토큰 폐기(사용자): {t['name']}" for t in u["tokens"]]
        u["tokens"] = []
    u["budget"] = {"monthly_usd": 0}
    u["status"] = "archived"
    todo.append("저장소 비공개 보관·삭제 여부는 사용자 결정 (자동 삭제 없음)")
    return out, todo


def restore(reg, uid):
    """되살리기: 같은 id 로 격리 상태로만. 읽기·권한·예산은 다시 승인 전까지 0."""
    out = copy.deepcopy(reg)
    out_u = R.by_id(out)[uid]
    out_u["status"] = "quarantined"
    return out


# ---------- 8. 전체 ----------
def run(reg, org_repos):
    """감지→분류→초안→등록(메모리)→연동 검증→보관 검증. 가상 입력으로만 시험. → 후보별 보고"""
    d = detect(reg, org_repos)
    reports = []
    cur = reg
    for cand in d["candidates"]:
        cls = classify(cur, cand)
        unit = draft_unit(cur, cand, cls)
        if unit["id"] in R.by_id(cur):
            reports.append({"base": cand["base"], "error": f"id 중복 {unit['id']}"})
            continue
        nxt = register(cur, unit)
        v = verify_dashboard(nxt, unit["id"])
        ret, todo = retire(nxt, unit["id"])
        rv = verify_dashboard(ret, unit["id"])
        reports.append({"base": cand["base"], "unit_id": unit["id"], "class": cls, "register": v,
                        "retire": {"ok": rv["ok"], "errors": rv["errors"], "warnings": rv["warnings"], "todo": todo}})
        cur = nxt
    return {"skipped": d["skipped"], "reports": reports}


# ---------- 9. 대시보드·명부 연결 (읽기 전용 표) ----------
STAGE = {"idea": "E0 문서", "quarantined": "E1~E2 격리", "paused": "E3 연구 운영", "active": "E4 운영",
         "suspended": "D0~D2 정지", "archived": "D3 보관"}


def stage_rows(reg):
    """명부의 모든 부서를 편입 단계로 본 표 (대시보드 조직 칸에 그대로 붙일 수 있는 행). 본사 자신은 뺀다."""
    out = []
    for u in R.units(reg):
        if u.get("parent") is None:
            continue
        warn = check_unit(reg, u["id"])
        out.append({"id": u["id"], "name": u["name"], "stage": STAGE.get(u.get("status"), u.get("status")),
                    "gaps": warn, "ready_for_next": not warn and u.get("status") in ("quarantined", "paused")})
    return out


def report_rows(report):
    """run() 결과 → 대시보드 한 줄 요약 (후보·소속·확신 여부·막힌 점·사용자 할 일)."""
    rows = []
    for x in report["reports"]:
        if "error" in x:
            rows.append({"base": x["base"], "state": "오류", "note": x["error"]})
            continue
        ok = x["register"]["ok"] and x["retire"]["ok"]
        rows.append({"base": x["base"], "unit_id": x["unit_id"], "parent": x["class"]["parent"],
                     "confident": x["class"]["confident"], "state": "초안 통과" if ok else "막힘",
                     "note": "; ".join(x["register"]["errors"] + x["retire"]["errors"]) or
                             ("담당·역할 사람이 확인" if not x["class"]["confident"] else "")})
    for n, why in report["skipped"]:
        rows.append({"base": n, "state": "제외", "note": why})
    return rows


def main(argv):
    """python dashboard/onboard.py stages | demo   (읽기 전용, 파일 쓰기 없음)"""
    import json
    reg = R.load()
    if argv[:1] == ["stages"]:
        print(json.dumps(stage_rows(reg), ensure_ascii=False, indent=1))
    elif argv[:1] == ["demo"]:
        demo = [{"name": "sim-demo-lab", "visibility": "private", "description": "stock"}, {"name": "sim-demo-lab-engine", "visibility": "public"}]
        print(json.dumps(report_rows(run(reg, demo)), ensure_ascii=False, indent=1))
    else:
        print(main.__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
