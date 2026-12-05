"""본사 조직 명부 (registry/units.yaml) 읽기·검사·파생 목록.

명부가 단일 원본이다. 대시보드(build.py)·로드맵 자동 연결(sync.py)·공개 점검(leakcheck.py)·Actions 사용량(usage.py)·
사이트 게시 워크플로가 저장소·부서·토큰 목록을 여기서 읽는다. 새 부서는 명부에 한 항목만 넣으면 따라온다.

실행 (ai-hq 폴더에서):
  python dashboard/registry.py check          # 검사. 오류가 있으면 종료 코드 1
  python dashboard/registry.py write          # 명부에서 만드는 문서 구간(dashboard/tokens.md 표)을 다시 씀
  python dashboard/registry.py repos --read   # 본사가 읽을 저장소 이름 (워크플로가 받아 둘 목록)
  python dashboard/registry.py tree           # 조직도 (글자)
"""
import re
import sys
from datetime import date
from pathlib import Path

import yaml

HQ = Path(__file__).resolve().parent.parent
PATH = HQ / "registry" / "units.yaml"
TOKENS_MD = HQ / "dashboard" / "tokens.md"

TYPES = ("hq", "company", "division", "department", "project", "team", "agent")
STATUSES = ("active", "paused", "idea", "suspended", "archived", "quarantined")
STATUS_KO = {"active": "운영 중", "paused": "멈춤", "idea": "아이디어", "suspended": "정지", "archived": "보관",
             "quarantined": "격리"}
TYPE_KO = {"hq": "본사", "company": "회사", "division": "본부", "department": "부서", "project": "프로젝트",
           "team": "팀", "agent": "에이전트"}
KINDS = ("본사", "핵심", "실행", "게시", "사이트")
REQUIRED = ("id", "name", "type", "parent", "status", "owner", "repos")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9.-]*$")
DATE_RE = re.compile(r"^\d{4}-\d\d-\d\d$")
LIVE = ("active", "paused")  # 살아 있는 상태 (보관·정지·격리 부모 아래에 있으면 안 됨)
UNKNOWN = "모름"  # 담당 Claude 프로젝트를 아직 모를 때
CHAN_RE = re.compile(r"^chan_[A-Za-z0-9]+$")
PROJECT_URL = "https://claude.ai/code/project/"


def load(path=PATH):
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


# ---------- 기본 조회 ----------
def units(reg):
    return reg.get("units") or []


def by_id(reg):
    return {u["id"]: u for u in units(reg) if isinstance(u, dict) and "id" in u}


def chain(reg, uid):
    """uid 부터 본사까지 (자기 포함). 순환이면 순환 직전에서 끊는다."""
    ids, out, seen = by_id(reg), [], set()
    while uid is not None and uid in ids and uid not in seen:
        seen.add(uid)
        out.append(ids[uid])
        uid = ids[uid].get("parent")
    return out


def children(reg, uid):
    return [u for u in units(reg) if u.get("parent") == uid]


def top(reg, uid):
    """본사 바로 아래 조상 (프로젝트 단위). 본사 자신이면 본사."""
    c = chain(reg, uid)
    return c[-2] if len(c) >= 2 else c[-1]


def section(reg, uid):
    """로드맵 roadmap.md 의 `## 이름` — 자기 또는 가장 가까운 조상의 roadmap_section."""
    for u in chain(reg, uid):
        if u.get("roadmap_section"):
            return u["roadmap_section"]
    return None


def effective_permissions(reg, uid):
    """조상 → 자기 순으로 덮어쓴 권한. (검사를 통과한 명부에서는 하위가 상위보다 느슨하지 않다)"""
    out = {}
    for u in reversed(chain(reg, uid)):
        out.update(u.get("permissions") or {})
    return out


def effective_policies(reg, uid):
    out = []
    for u in reversed(chain(reg, uid)):
        out += [p for p in (u.get("policies") or []) if p not in out]
    return out


def monthly_limit(reg, uid):
    """그 부서의 월 한도. 비어 있으면 None (위 부서 한도를 같이 씀)."""
    b = (by_id(reg).get(uid) or {}).get("budget") or {}
    return b.get("monthly_usd")


def repos(reg):
    """저장소 → {name, unit, project, kind, visibility, roadmap, pair, read, note}. 명부 순서대로."""
    out = []
    for u in units(reg):
        for r in u.get("repos") or []:
            out.append({"name": r["name"], "unit": u["id"], "unit_name": u["name"], "project": top(reg, u["id"])["name"],
                        "kind": r.get("kind", ""), "visibility": r.get("visibility", ""), "roadmap": r.get("roadmap"),
                        "pair": r.get("pair"), "read": r.get("read", True), "note": r.get("note", ""),
                        "cost_ledger": r.get("cost_ledger"),
                        "status": u.get("status")})
    return out


COST_KINDS = ("sqlite", "csv", "tokens")


def cost_sources(r):
    """저장소의 비용 장부 목록. 칸은 하나(dict) 또는 여럿(list). kind 생략 시 branch 가 있으면 sqlite, 없으면 csv.
    sqlite: branch·path (cost_ledger(ts, usd) 표) / csv: path·when·usd (칸 이름) / tokens: path·when (+model·input·output, 단가표로 계산)."""
    cl = r.get("cost_ledger")
    out = []
    for c in ([cl] if isinstance(cl, dict) else cl or []):
        if isinstance(c, dict):
            c = dict(c)
            c.setdefault("kind", "sqlite" if c.get("branch") else "csv")
        out.append(c)
    return out


def cache_multipliers(reg):
    """모델 → (캐시 쓰기 배수, 캐시 읽기 배수). 명부 model_prices 의 cache_write_x·cache_read_x, 없으면 1.25·0.1."""
    return {m: (float(v.get("cache_write_x", 1.25)), float(v.get("cache_read_x", 0.1)))
            for m, v in (reg.get("model_prices") or {}).items()}


def model_prices(reg):
    """모델 → (입력 단가, 출력 단가) 1M 토큰당 USD. 명부 model_prices 칸."""
    return {m: (float(v["input"]), float(v["output"])) for m, v in (reg.get("model_prices") or {}).items()}


def repo_role(r):
    if r["note"]:
        return r["note"]
    if r["kind"] == "실행":
        return f"실행 저장소 — 코드·자동 실행만 (공개), 핵심은 {r['pair']}"
    if r["kind"] == "핵심":
        return f"{r['unit_name']} 핵심 ({'비공개' if r['visibility'] == 'private' else '공개'})"
    return r["unit_name"]


def tokens(reg):
    out = []
    for u in units(reg):
        for t in u.get("tokens") or []:
            out.append({**t, "unit": u["id"], "expires": str(t.get("expires") or "")})
    return out


def roadmap_links(reg):
    """(로드맵 칸 이름, 저장소, 경로 또는 'PR'). 명부 순서대로."""
    return [(section(reg, r["unit"]), r["name"], r["roadmap"]) for r in repos(reg)
            if r["roadmap"] and r["status"] in LIVE]


def claude_projects(reg):
    """key → {key, id, name, evidence, url}."""
    return {p["key"]: {**p, "url": PROJECT_URL + p["id"] if p.get("id") else ""}
            for p in reg.get("claude_projects") or [] if isinstance(p, dict) and p.get("key")}


def claude_project(reg, uid):
    """그 부서를 맡은 Claude 프로젝트. → {key, name, url, known}. 칸이 없거나 '모름' 이면 known=False (상위 것을 추정으로 붙이지 않음)."""
    key = (by_id(reg).get(uid) or {}).get("claude_project")
    p = claude_projects(reg).get(key)
    if not p:
        return {"key": key or "", "name": "", "url": "", "known": False}
    return {"key": key, "name": p.get("name") or "", "url": p["url"], "known": True}


def depth(reg, uid):
    return len(chain(reg, uid)) - 1


def tree_rows(reg):
    """깊이 우선 순서의 조직도 행 (화면용). 건강 상태는 build.py 가 채운다."""
    out = []

    def walk(uid, d):
        u = by_id(reg)[uid]
        lim = monthly_limit(reg, uid)
        toks = [t for t in tokens(reg) if t["unit"] == uid]
        nxt = min((t["expires"] for t in toks if t["expires"]), default="")
        out.append({
            "id": uid, "name": u["name"], "type": u["type"], "type_ko": TYPE_KO.get(u["type"], u["type"]),
            "parent": u.get("parent"), "depth": d, "path": " / ".join(x["name"] for x in reversed(chain(reg, uid))),
            "status": u["status"], "status_ko": STATUS_KO.get(u["status"], u["status"]),
            "aliases": ", ".join(u.get("aliases") or []), "role": u.get("role", ""),
            "capabilities": ", ".join(u.get("capabilities") or []),
            "repos": " · ".join(f"{r['name']} ({r['kind']}·{'공개' if r['visibility'] == 'public' else '비공개'})"
                                for r in u.get("repos") or []),
            "repo_names": [r["name"] for r in u.get("repos") or []],
            "monthly_limit": lim, "token_count": len(toks), "next_token_expiry": nxt,
            "permissions": " · ".join(f"{k} {v}" for k, v in effective_permissions(reg, uid).items()),
            "threads": len(u.get("threads") or []),
            "roadmap_section": section(reg, uid) or "",
            "claude_project": (lambda c: c["name"] or (f"이름 모름 ({c['key']})" if c["known"] else UNKNOWN))(claude_project(reg, uid)),
            "claude_project_url": claude_project(reg, uid)["url"],
        })
        for c in children(reg, uid):
            walk(c["id"], d + 1)

    for root in [u for u in units(reg) if u.get("parent") is None]:
        walk(root["id"], 0)
    return out


# ---------- 검사 ----------
def validate(reg, hq=HQ):
    """→ (오류 목록, 경고 목록). 오류가 하나라도 있으면 명부를 쓰면 안 된다."""
    err, warn = [], []
    if not isinstance(reg, dict) or not isinstance(reg.get("units"), list):
        return ["명부 맨 위에 units 목록이 없음"], []
    for m, v in (reg.get("model_prices") or {}).items():
        if not (isinstance(v, dict) and all(isinstance(v.get(k), (int, float)) and not isinstance(v.get(k), bool) and v[k] >= 0 for k in ("input", "output"))):
            err.append(f"model_prices {m}: input·output 단가(0 이상 숫자)가 필요")
        elif any(k in v and not (isinstance(v[k], (int, float)) and not isinstance(v[k], bool) and v[k] >= 0) for k in ("cache_write_x", "cache_read_x")):
            err.append(f"model_prices {m}: cache_write_x·cache_read_x 는 0 이상 숫자")
    if not isinstance(reg.get("version"), int):
        err.append("version 이 숫자가 아님")
    levels = reg.get("levels") or []
    if not levels:
        err.append("levels (권한 단계) 가 없음")
    rank = {v: i for i, v in enumerate(levels)}  # 작을수록 엄격

    seen_ids, names = set(), {}
    for i, u in enumerate(reg["units"]):
        if not isinstance(u, dict):
            err.append(f"{i}번째 항목이 표가 아님")
            continue
        uid = u.get("id", f"#{i}")
        for k in REQUIRED:
            if k not in u:
                err.append(f"{uid}: '{k}' 칸이 없음")
        if not ID_RE.match(str(uid)):
            err.append(f"{uid}: id 는 영어 소문자·숫자·점·빼기만")
        if uid in seen_ids:
            err.append(f"{uid}: id 가 두 번 나옴")
        seen_ids.add(uid)
        if u.get("type") not in TYPES:
            err.append(f"{uid}: type '{u.get('type')}' 모름 ({', '.join(TYPES)})")
        if u.get("status") not in STATUSES:
            err.append(f"{uid}: status '{u.get('status')}' 모름 ({', '.join(STATUSES)})")
        for n in [u.get("name"), *(u.get("aliases") or [])]:
            key = str(n).strip().lower()
            if key in names and names[key] != uid:
                err.append(f"{uid}: 이름·별칭 '{n}' 이 {names[key]} 와 겹침 (부르는 이름이 두 부서를 가리킴)")
            names.setdefault(key, uid)
    for uid in seen_ids:  # 별칭이 다른 부서 id 와 같으면 안 됨
        if uid.lower() in names and names[uid.lower()] != uid:
            err.append(f"{names[uid.lower()]}: 별칭 '{uid}' 이 다른 부서 id 와 같음")
    if err:
        return err, warn

    ids = by_id(reg)
    roots = [u for u in units(reg) if u.get("parent") is None]
    if len(roots) != 1 or roots[0]["type"] != "hq":
        err.append(f"맨 위(parent 없음)는 본사(type hq) 하나여야 함 — 지금 {[u['id'] for u in roots]}")
    for u in units(reg):
        p = u.get("parent")
        if p is not None and p not in ids:
            err.append(f"{u['id']}: 상위 '{p}' 가 명부에 없음")
        if u["type"] == "hq" and p is not None:
            err.append(f"{u['id']}: 본사는 상위를 가질 수 없음")
    # 순환
    for u in units(reg):
        seen, cur = [], u["id"]
        while cur is not None and cur in ids:
            if cur in seen:
                err.append(f"순환: {' → '.join(seen + [cur])}")
                break
            seen.append(cur)
            cur = ids[cur].get("parent")
    if err:
        return sorted(set(err)), warn

    # 상태: 살아 있는 부서가 보관·정지·격리된 부서 아래에 있으면 안 됨
    for u in units(reg):
        if u["status"] in LIVE:
            dead = [a["id"] for a in chain(reg, u["id"])[1:] if a["status"] in ("archived", "suspended", "quarantined")]
            if dead:
                err.append(f"{u['id']}: {u['status']} 인데 상위 {dead[0]} 가 {ids[dead[0]]['status']}")

    # 저장소: 한 저장소는 한 부서만 소유
    owner_of, all_repos = {}, {r["name"]: r for r in repos(reg)}
    for u in units(reg):
        for r in u.get("repos") or []:
            n = r.get("name")
            if not n:
                err.append(f"{u['id']}: 이름 없는 저장소")
                continue
            if n in owner_of:
                err.append(f"저장소 {n}: {owner_of[n]} 와 {u['id']} 가 같이 소유 (한 곳만)")
            owner_of[n] = u["id"]
            if r.get("kind") not in KINDS:
                err.append(f"저장소 {n}: kind '{r.get('kind')}' 모름 ({', '.join(KINDS)})")
            if r.get("visibility") not in ("public", "private"):
                err.append(f"저장소 {n}: visibility 는 public / private")
            if r.get("kind") == "실행" and r.get("visibility") != "public":
                err.append(f"저장소 {n}: 실행 저장소는 공개여야 함 (rules/repos.md 1)")
            rm = r.get("roadmap")
            if rm == "PR" and r.get("visibility") != "public":
                warn.append(f"저장소 {n}: 비공개인데 로드맵을 PR 목록으로 읽음")
            for c in cost_sources(r):
                need = {"sqlite": ("branch", "path"), "csv": ("path", "when", "usd"), "tokens": ("path", "when")}.get(c.get("kind"))
                if need is None or not all(isinstance(c.get(k), str) and c.get(k) for k in need):
                    err.append(f"저장소 {n}: cost_ledger 칸 {c} 는 kind({', '.join(COST_KINDS)})에 맞는 칸이 필요 {need or ''}")
                elif ".." in c["path"] or c["path"].startswith("/"):
                    err.append(f"저장소 {n}: cost_ledger path 는 저장소 안 상대 경로만")
            pair = r.get("pair")
            if pair:
                if pair not in all_repos:
                    err.append(f"저장소 {n}: 짝 {pair} 가 명부에 없음")
                elif all_repos[pair]["pair"] != n:
                    err.append(f"저장소 {n}: 짝 {pair} 의 pair 가 {n} 를 가리키지 않음")
                elif {r.get("kind"), all_repos[pair]["kind"]} != {"핵심", "실행"}:
                    err.append(f"저장소 {n}: 짝은 핵심 하나 + 실행 하나여야 함")
                elif r.get("kind") == "핵심" and r.get("visibility") != "private":
                    err.append(f"저장소 {n}: 실행 저장소와 짝인 핵심은 비공개여야 함 (rules/repos.md 1)")
            elif r.get("kind") == "실행":
                err.append(f"저장소 {n}: 실행 저장소인데 짝(핵심)이 없음")
            elif r.get("kind") == "핵심" and r.get("visibility") == "public":
                warn.append(f"저장소 {n}: 핵심이 공개 저장소 (예전 구조 — 새 프로젝트는 핵심 비공개·실행 공개)")

    # 권한: 하위는 상위보다 느슨해질 수 없음 (예외는 오너 승인 근거가 있을 때만)
    for u in units(reg):
        for k, v in (u.get("permissions") or {}).items():
            if v not in rank:
                err.append(f"{u['id']}: 권한 {k} 값 '{v}' 모름 ({', '.join(levels)})")
        for e in u.get("exceptions") or []:
            for need in ("key", "value", "approved_by", "date", "source"):
                if not e.get(need):
                    err.append(f"{u['id']}: 예외에 '{need}' 가 없음")
            if e.get("date") and not DATE_RE.match(str(e["date"])):
                err.append(f"{u['id']}: 예외 날짜 '{e['date']}' 형식 (YYYY-MM-DD)")
    for u in units(reg):
        if u.get("parent") is None:
            continue
        up = effective_permissions(reg, u["parent"])
        exc = {(e.get("key"), e.get("value")) for e in u.get("exceptions") or []}
        for k, v in (u.get("permissions") or {}).items():
            if k in up and v in rank and up[k] in rank and rank[v] > rank[up[k]] and (k, v) not in exc:
                err.append(f"{u['id']}: 권한 {k} '{v}' 가 상위 '{up[k]}' 보다 느슨함 (예외 승인 기록 없음)")

    # 예산: 0 이상, 하위 한도 합 ≤ 상위 한도
    for u in units(reg):
        lim = ((u.get("budget") or {}).get("monthly_usd"))
        if lim is not None and (not isinstance(lim, (int, float)) or lim < 0):
            err.append(f"{u['id']}: 월 한도는 0 이상 숫자")
    for u in units(reg):
        lim = monthly_limit(reg, u["id"])
        kids = [monthly_limit(reg, c["id"]) for c in children(reg, u["id"])]
        kids = [k for k in kids if isinstance(k, (int, float))]
        if u["type"] != "hq" and isinstance(lim, (int, float)) and sum(kids) > lim:
            err.append(f"{u['id']}: 하위 부서 월 한도 합 ${sum(kids)} 가 자기 한도 ${lim} 보다 큼")

    # 토큰: (이름, 넣는 저장소) 한 번만, 넣는 저장소는 명부에 있어야, 날짜 형식
    seen_tok = set()
    for t in tokens(reg):
        key = (t.get("name"), t.get("secret_in"))
        if key in seen_tok:
            err.append(f"토큰 {key[0]} ({key[1]}): 두 번 나옴")
        seen_tok.add(key)
        if t.get("secret_in") not in all_repos:
            err.append(f"토큰 {t.get('name')}: 넣는 저장소 {t.get('secret_in')} 가 명부에 없음")
        if t["expires"] and not DATE_RE.match(t["expires"]):
            err.append(f"토큰 {t.get('name')}: 만료일 '{t['expires']}' 형식 (YYYY-MM-DD)")
        if not t.get("use"):
            warn.append(f"토큰 {t.get('name')}: 쓰는 곳(use) 비어 있음")
    exp = sorted({t["expires"] for t in tokens(reg) if t["expires"]})
    if len(exp) > 1:
        span = (date.fromisoformat(exp[-1]) - date.fromisoformat(exp[0])).days
        if span < 14:
            warn.append(f"토큰 만료일이 {exp[0]} ~ {exp[-1]} ({span}일) 에 몰림 — 다시 만들 때 2주 넘게 나누기 (rules/repos.md 3)")

    # 담당 Claude 프로젝트: key 한 번만, id 모양, 부서는 있는 key 나 '모름' 만. 운영 중인데 모르면 경고 (사용자가 채움)
    keys = set()
    for p in reg.get("claude_projects") or []:
        if not isinstance(p, dict) or not p.get("key"):
            err.append("claude_projects: key 없는 항목")
            continue
        if p["key"] in keys:
            err.append(f"claude_projects: key {p['key']} 가 두 번 나옴")
        keys.add(p["key"])
        if not CHAN_RE.match(str(p.get("id") or "")):
            err.append(f"claude_projects {p['key']}: id 는 chan_ 으로 시작 (프로젝트 주소 끝)")
    for u in units(reg):
        cp = u.get("claude_project")
        if cp is not None and cp != UNKNOWN and cp not in keys:
            err.append(f"{u['id']}: claude_project '{cp}' 가 claude_projects 에 없음 ('{UNKNOWN}' 이면 모름)")
        if u["status"] in LIVE and cp in (None, UNKNOWN):
            warn.append(f"{u['id']}: 담당 Claude 프로젝트 모름 — registry/units.yaml claude_project 채우기")

    # 본사 규칙 파일은 실제로 있어야
    for p in effective_policies(reg, roots[0]["id"]):
        if p.startswith("rules/") and not (hq / p).exists():
            err.append(f"본사 규칙 {p} 파일이 없음")
    # 로드맵 칸
    for r in repos(reg):
        if r["roadmap"] and r["status"] in LIVE and not section(reg, r["unit"]):
            err.append(f"저장소 {r['name']}: 로드맵을 읽는데 roadmap_section 이 없음 (자기나 상위에)")
    return err, warn


def check_docs(reg, hq=HQ):
    """명부에서 만드는 문서가 최신인지. → 오류 목록."""
    err = []
    tm = hq / "dashboard" / "tokens.md"
    if tm.exists() and tm.read_text(encoding="utf-8") != render_tokens_md(tm.read_text(encoding="utf-8"), reg):
        err.append("dashboard/tokens.md 표가 명부와 다름 → python dashboard/registry.py write")
    pm = hq / "projects.md"
    if pm.exists():
        listed = {}
        for line in pm.read_text(encoding="utf-8").splitlines():
            c = [x.strip() for x in line.strip().strip("|").split("|")]
            if len(c) == 7 and c[0] not in ("이름", "") and not set(c[0]) <= set("-"):
                listed[c[0]] = {x.strip().split("/")[-1] for x in c[1].split(",") if "/" in x}
        hq_unit = [x for x in units(reg) if x.get("parent") is None][0]
        for u in children(reg, hq_unit["id"]):
            want = {r["name"] for r in repos(reg) if top(reg, r["unit"])["id"] == u["id"]}
            if u["name"] not in listed:
                err.append(f"projects.md 에 '{u['name']}' 줄이 없음")
            elif listed[u["name"]] != want:
                err.append(f"projects.md '{u['name']}' 저장소 칸이 명부와 다름: 명부 {sorted(want)} · 명단 {sorted(listed[u['name']])}")
        own = {r["name"] for r in hq_unit.get("repos") or []}
        if hq_unit["name"] in listed and listed[hq_unit["name"]] != own:
            err.append(f"projects.md '{hq_unit['name']}' 저장소 칸이 명부와 다름")
    return err


# ---------- 명부에서 만드는 문서 ----------
TOK_START, TOK_END = "<!-- 명부 표 시작 (registry/units.yaml 에서 만듦, 손으로 고치지 않음) -->", "<!-- 명부 표 끝 -->"


def tokens_table(reg):
    names = [t["name"] for t in tokens(reg)]
    lines = ["| 이름 | GitHub 토큰 이름 | 부서 | 쓰는 곳 | 만료일 | 새로 만든 뒤 할 일 |", "|---|---|---|---|---|---|"]
    for t in tokens(reg):
        label = t["name"] if names.count(t["name"]) == 1 else f"{t['name']} ({t['secret_in']})"
        lines.append(f"| {label} | {t.get('gh_name', '')} | {by_id(reg)[t['unit']]['name']} | {t.get('use', '')} | {t['expires']} | "
                     f"{t['secret_in']} Settings → Secrets → Actions 에서 같은 이름으로 값 바꾸기 |")
    return "\n".join(lines)


def render_tokens_md(text, reg):
    block = f"{TOK_START}\n{tokens_table(reg)}\n{TOK_END}"
    if TOK_START in text and TOK_END in text:
        a, b = text.index(TOK_START), text.index(TOK_END) + len(TOK_END)
        return text[:a] + block + text[b:]
    return text.rstrip() + "\n\n" + block + "\n"


def write_docs(reg, hq=HQ):
    tm = hq / "dashboard" / "tokens.md"
    old = tm.read_text(encoding="utf-8") if tm.exists() else "# 토큰 만료일\n"
    new = render_tokens_md(old, reg)
    tm.write_text(new, encoding="utf-8")
    return new != old


def main(argv):
    cmd = argv[1] if len(argv) > 1 else "check"
    reg = load()
    if cmd == "check":
        err, warn = validate(reg)
        if not err:
            err += check_docs(reg)
        for w in warn:
            print("경고:", w)
        for e in err:
            print("오류:", e)
        print(f"명부 v{reg.get('version')}: 부서 {len(units(reg))}개 · 저장소 {len(repos(reg))}개 · 토큰 {len(tokens(reg))}개 · "
              f"오류 {len(err)} · 경고 {len(warn)}")
        return 1 if err else 0
    err, _ = validate(reg)
    if err:
        print("\n".join("오류: " + e for e in err))
        return 1
    if cmd == "write":
        print("tokens.md 바뀜" if write_docs(reg) else "tokens.md 그대로")
    elif cmd == "repos":
        rs = [r for r in repos(reg) if not ("--read" in argv and not r["read"])]
        print("\n".join(r["name"] for r in rs))
    elif cmd == "cost-ledgers":  # 비용 장부(SQLite)가 따로 있는 저장소: "저장소 브랜치" (워크플로가 그 브랜치를 받는다)
        for r in repos(reg):
            for c in cost_sources(r):
                if r["read"] and c["kind"] == "sqlite":
                    print(r["name"], c["branch"])
    elif cmd == "tree":
        for r in tree_rows(reg):
            print("  " * r["depth"] + f"- {r['name']} [{r['id']} · {r['type_ko']} · {r['status_ko']}] {r['repos']}")
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
