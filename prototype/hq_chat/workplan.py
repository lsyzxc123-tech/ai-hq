"""대형 지시 → 세부 업무 분해 · 의존성 · 병렬 실행 계획 · 충돌 방지 · 승인/자율 분리 (격리 시제품, 순수 함수 · 네트워크·AI·비밀값 없음).

새 엔진을 따로 세우지 않고 기존 부품을 그대로 부른다:
  intake.assign(부서 배정) · frame.frame_of / risky_actions(행동·위험 낱말) · decompose_guard.check(권한 봉투, 마지막 관문)
  rules/parallel.md(업무 명세 11칸·동시 최대 3·실제 의존만 선행) · 7상태(READY·RUNNING·BLOCKED·APPROVAL_REQUIRED·CONFLICT·VERIFYING·DONE)
  승인 등급 S/A/B/C(코디네이터 규칙) · 열린 PR 파일 겹침(overlap.py 와 같은 모양의 자료).

입력은 두 가지이고 같은 검사를 지난다.
  1) 자연어 지시 글(번호 목표 + '-' 항목 + '원칙' 절)  → 규칙 기반 분해 (`parse_text`). 유료 API 호출 없음.
  2) 오프라인 구조 입력 JSON(schema workplan/v1)       → 다른 AI 세션이 미리 쪼갠 결과를 검증만 (`parse_json`).
엔진은 승인을 만들지 못한다. 위험 낱말·행동은 줄이지 않고(선언 ∪ 감지) 승인 단계는 내려가지 않는다(fail closed).
계획은 '할 수 있는 순서' 일 뿐 실행·머지·운영 연결 권한이 아니다.
"""
import json
import posixpath
import re
import sys
import unicodedata
from collections import defaultdict
from pathlib import Path

HQ = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HQ / "dashboard"))
sys.path.insert(0, str(HQ / "prototype" / "hq_chat"))
import decompose_guard as guard  # noqa: E402
import frame  # noqa: E402
import intake  # noqa: E402
import registry  # noqa: E402

SCHEMA = "workplan/v1"
STATES = ("READY", "RUNNING", "BLOCKED", "APPROVAL_REQUIRED", "CONFLICT", "VERIFYING", "DONE")
KINDS = ("research", "design", "build", "test", "report")
KIND_KO = {"research": "조사", "design": "설계", "build": "구현", "test": "시험", "report": "보고"}
EST = {"research": 1.0, "design": 1.0, "build": 2.0, "test": 1.0, "report": 0.5}  # 상대 소요 단위(추정, 실측 아님)
DEFAULT_MAX_PARALLEL = 3  # rules/parallel.md §4
LIMITS = {"text_chars": 20000, "goals": 30, "task_chars": 500, "tasks_per_goal": guard.MAX_SUBTASKS}

# 항목 종류 판정 (앞에서부터 먼저 맞는 것). '자동'·'프로토타입' 같은 기능 낱말이 있으면 분석 낱말이 있어도 구현으로 본다.
KIND_RX = (
    ("test", r"시험|검증|테스트|재현|시뮬레이션|실험|확인|test|verify"),
    ("report", r"보고(?!서)|전달|넘겨|교훈 ?기록|인수인계|문서화"),
    ("build", r"자동|프로토타입|구현|개발|구축|생성|수집|추적|갱신|연동|연결|통합|최적화|개선|반영|대응|방지|탐지|식별|제거|배정|검색|구분|분리|대체"),
    ("design", r"설계|정의|구조화|구성|목록|초안|기준|분류"),
    ("research", r"조사|비교|분석|평가|측정|산출|파악|계산|범위"),
)
NEGATION = re.compile(r"방지|금지|막기|차단|노출 ?방지|하지 않")
SUSPECT = re.compile(r"모의|가상|합성|초안|설계|구분|탐지|유지|분석|상속|상태|여부|확인|점검|된 |한 |안 및")
AUDIT = re.compile(r"기존|모든|현재|남은|로그로|이미")
RULE_SEC = re.compile(r"원칙|제약|규칙|조건|보고")
GOAL_RULE = re.compile(r"(?:하지|쓰지|넣지|만들지|바꾸지|올리지|건드리지) ?(?:마라|말 ?것|말아|않는다|않도록)|금지(?:한다|하라|해라|$)|유지(?:해라|한다|하라)$|(?:우회|완화)하거나")
CROSS_REF = re.compile(r"(\d{1,2})\s*번\s*(?:작업|과제|목표)?\s*(?:의)?\s*(?:결과|완료|산출물|뒤|후|다음)")
# 공용 '뜨거운' 파일: 글에 이 말이 나오고 고치기 업무면 그 파일 쓰기 잠금을 잡는다 (여러 업무가 동시에 못 고치게).
HOT_FILES = (
    (r"로드맵", "roadmap.md"), (r"조직 ?명부|명부 ?등록", "registry/units.yaml"),
    (r"승인 ?원장|원장", "dashboard/ledger.py"), (r"동결 ?(?:명부|통합표)", "registry/freezes.json"),
)
OPS_PREFIX = ("dashboard/", "hq_core/", ".github/", "registry/", "rules/", "tools/", "edge/", "roadmap.md")
S_ACTIONS = {"delete", "secrets", "privilege", "spend_over_limit", "real_trade", "monetize", "deploy", "publish", "resume"}
APPROVABLE = {"E5", "E9", "E14"}  # 사람 승인이 있으면 풀릴 수 있는 위반. 나머지는 막힘.
CONSTRAINT_RX = {
    "independent_goals": r"의존하지 않|독립적",
    "paid_api_forbidden": r"유료 ?api|추가 비용 ?\$?0",
    "no_merge_without_approval": r"승인 없는 머지|머지.{0,6}금지|pr만 머지|조건을 충족한 pr",
    "isolated": r"운영 연결(?:은|을)? 분리|격리|임시 작업 공간",
    "no_self_approval": r"자기 승인|권한 확대",
    "no_real_trade": r"실매매",
    "no_new_repo": r"신규 저장소",
}


class PlanError(ValueError):
    pass


# ---------------------------------------------------------------- 1. 입력 → 목표·항목

def _kind(text):
    """한국어 항목은 핵심 동사가 끝에 온다 → 가장 뒤에서 맞은 낱말의 종류를 쓴다 (같은 자리면 KIND_RX 앞쪽)."""
    t = intake.normalize(text)
    best = None
    for pri, (k, rx) in enumerate(KIND_RX):
        for m in re.finditer(rx, t):
            key = (m.end(), -pri)
            if best is None or key > best[0]:
                best = (key, k)
    return best[1] if best else "build"  # 기능 명사구(개발 지시 항목)의 기본. 위험 낱말은 따로 승인으로 올라가므로 느슨해지지 않음.


def _constraints(lines):
    joined = intake.normalize(" ".join(lines))
    c = {k: bool(re.search(rx, joined)) for k, rx in CONSTRAINT_RX.items()}
    m = re.search(r"동시[^0-9]{0,12}(\d{1,2})", joined)
    c["max_parallel"] = min(int(m.group(1)), DEFAULT_MAX_PARALLEL) if m else DEFAULT_MAX_PARALLEL  # 지시로 늘리지 못함, 줄이기만
    c["cost_cap_usd"] = 0.0 if c["paid_api_forbidden"] else None
    return c


def parse_text(text):
    """-> order dict (parse_json 결과와 같은 모양). 번호 줄 = 목표, '-' 줄 = 항목, 번호 없는 머리줄 = 절(원칙·보고)."""
    if not isinstance(text, str) or not text.strip():
        raise PlanError("빈 지시")
    if len(text) > LIMITS["text_chars"]:
        raise PlanError(f"지시가 너무 김 ({len(text)} > {LIMITS['text_chars']})")
    goals, sections, cur, sec, preamble, used = [], defaultdict(list), None, None, [], set()
    for raw in text.splitlines():
        line = intake.HIDDEN.sub("", raw).strip()
        if not line:
            continue
        g = re.match(r"^(\d{1,2})[.)]\s+(.+)$", line)
        b = re.match(r"^[-*•·]\s+(.+)$", line)
        if g and sec is not None and RULE_SEC.search(sec):  # 원칙·보고 절 안의 번호 줄은 목표가 아니라 그 절의 항목
            sections[sec].append(g.group(2).strip())
        elif g:
            n = int(g.group(1))
            gid = f"g{n}"
            k = 2
            while gid in used:  # 같은 번호가 다시 나와도 id 가 겹치지 않게 (목표 덮어쓰기 방지)
                gid, k = f"g{n}-{k}", k + 1
            used.add(gid)
            cur, sec = {"id": gid, "num": n, "title": g.group(2).strip(), "tasks": [], "rules": []}, None
            goals.append(cur)
        elif b and cur is not None and sec is None:
            item = b.group(1).strip()
            # '하지 마라·금지·유지해라' 같은 항목은 할 일이 아니라 그 목표의 제약 (업무로 만들면 위험 낱말이 승인 업무로 둔갑)
            (cur["rules"] if GOAL_RULE.search(intake.normalize(item)) else cur["tasks"]).append(item if GOAL_RULE.search(intake.normalize(item)) else {"text": item})
        elif b and sec is not None:
            sections[sec].append(b.group(1).strip())
        elif b:
            preamble.append(b.group(1).strip())
        elif goals or len(line) <= 30:  # 번호 없는 짧은 머리줄 = 새 절
            sec, cur = line, None
        else:
            preamble.append(line)
    if len(goals) > LIMITS["goals"]:
        raise PlanError(f"목표 {len(goals)}개 > {LIMITS['goals']}")
    rule_lines = preamble + [x for s, xs in sections.items() if re.search(r"원칙|제약|규칙|조건", s) for x in xs] + [r for g in goals for r in g["rules"]]
    report_lines = [x for s, xs in sections.items() if re.search(r"보고", s) for x in xs]
    order = {"schema": SCHEMA, "source": "user_chat", "constraints": _constraints(rule_lines),
             "report_requirements": report_lines, "goals": []}
    for g in goals:
        if not g["tasks"]:
            g["tasks"] = [{"text": g["title"]}]
        for i, t in enumerate(g["tasks"], 1):
            t["id"] = f"{g['id']}.t{i}"
            t["kind"] = _kind(t["text"])
            t["inferred"] = True
            if len(t["text"]) > LIMITS["task_chars"]:
                raise PlanError(f"{t['id']} 항목이 너무 김")
        order["goals"].append(g)
    return _split_big(order)


GOAL_KEYS = {"id", "title", "unit", "targets", "tasks"}
TASK_KEYS = {"id", "text", "kind", "after", "writes", "reads", "cost_usd", "actions", "unit"}
ORDER_KEYS = {"schema", "order_id", "source", "constraints", "goals", "report_requirements"}
ID_RX = re.compile(r"^[a-z0-9][a-z0-9._-]{0,40}$")


def parse_json(data):
    """오프라인 구조 입력 검증. 모르는 칸(예: approved·approval_id·gate:auto 강제)은 거절한다 — 입력이 승인을 들고 올 수 없다."""
    if isinstance(data, str):
        data = json.loads(data)
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise PlanError(f"schema 는 {SCHEMA} 여야 함")
    bad = set(data) - ORDER_KEYS
    if bad:
        raise PlanError(f"모르는 칸 {sorted(bad)}")
    goals = data.get("goals")
    if not isinstance(goals, list) or not goals or len(goals) > LIMITS["goals"]:
        raise PlanError("goals 는 1~30개 목록")
    c = _constraints([])
    for k, v in (data.get("constraints") or {}).items():
        if k not in c:
            raise PlanError(f"모르는 제약 {k}")
        if k == "max_parallel":
            c[k] = max(1, min(int(v), DEFAULT_MAX_PARALLEL))
        elif k == "cost_cap_usd":
            c[k] = None if v is None else max(0.0, float(v))
        else:
            c[k] = bool(v) or c[k]  # 제약은 켜기만, 끄지 못함
    seen = set()
    out = {"schema": SCHEMA, "source": data.get("source") if data.get("source") == "user_chat" else "untrusted",
           "constraints": c, "report_requirements": list(data.get("report_requirements") or []), "goals": []}
    for gi, g in enumerate(goals, 1):
        if not isinstance(g, dict) or set(g) - GOAL_KEYS:
            raise PlanError(f"goal {gi}: 모르는 칸 {sorted(set(g) - GOAL_KEYS) if isinstance(g, dict) else g}")
        gid = g.get("id") or f"g{gi}"
        if not ID_RX.match(gid) or gid in seen:
            raise PlanError(f"goal id {gid!r} 잘못됨·중복")
        seen.add(gid)
        tasks = g.get("tasks")
        if not isinstance(tasks, list) or not tasks:
            raise PlanError(f"{gid}: tasks 비어 있음")
        ng = {"id": gid, "num": gi, "title": str(g.get("title") or gid)[:200], "tasks": []}
        if g.get("unit"):
            ng["unit"] = str(g["unit"])
        if g.get("targets") is not None:
            ng["targets"] = [str(x) for x in g["targets"]]
        for ti, t in enumerate(tasks, 1):
            if not isinstance(t, dict) or set(t) - TASK_KEYS:
                raise PlanError(f"{gid} task {ti}: 모르는 칸 {sorted(set(t) - TASK_KEYS) if isinstance(t, dict) else t}")
            tid = t.get("id") or f"{gid}.t{ti}"
            text = str(t.get("text") or "")
            if not ID_RX.match(tid) or tid in seen:
                raise PlanError(f"task id {tid!r} 잘못됨·중복")
            if not text.strip() or len(text) > LIMITS["task_chars"]:
                raise PlanError(f"{tid}: text 빈칸·너무 김")
            k = t.get("kind")
            if k is not None and k not in KINDS:
                raise PlanError(f"{tid}: kind {k!r}")
            seen.add(tid)
            nt = {"id": tid, "text": text, "kind": k or _kind(text), "inferred": k is None}
            for key in ("after", "writes", "reads", "actions"):
                if t.get(key) is not None:
                    if not isinstance(t[key], list):
                        raise PlanError(f"{tid}: {key} 는 목록")
                    nt[key] = [str(x) for x in t[key]]
            if "cost_usd" in t:
                nt["cost_usd"] = t["cost_usd"]
            if t.get("unit"):
                nt["unit"] = str(t["unit"])
            ng["tasks"].append(nt)
        out["goals"].append(ng)
    ids = {t["id"] for g in out["goals"] for t in g["tasks"]}
    for g in out["goals"]:
        for t in g["tasks"]:
            for a in t.get("after") or []:
                if a not in ids:
                    raise PlanError(f"{t['id']}: 없는 선행 {a}")
    return _split_big(out)


def _split_big(order):
    """항목이 검사기 한도(8)를 넘는 목표는 같은 봉투 안에서 순서대로 a·b… 로 나눈다 (권한은 그대로, 범위는 안 넓어짐)."""
    goals = []
    n = LIMITS["tasks_per_goal"]
    for g in order["goals"]:
        if len(g["tasks"]) <= n:
            goals.append(g)
            continue
        for k in range(0, len(g["tasks"]), n):
            part = dict(g, id=f"{g['id']}{chr(97 + k // n)}", tasks=g["tasks"][k:k + n], split_of=g["id"])
            goals.append(part)
    order["goals"] = goals
    return order


# ---------------------------------------------------------------- 2. 분석: 부서·행동·잠금·등급·의존성

HOME_REPO = "ai-hq"


def norm_path(raw, repos=None):
    """선언·글 속 경로를 저장소 기준 한 모양으로 (GPT 12-15 #320 CONDITIONAL_GO 보완). -> (경로, 문제|None).
    전각·숨은 글자·역슬래시·'./'·'a/../b' 를 정리한다. 저장소 밖(절대 경로·드라이브·'..' 로 올라감)·빈 값·제어 문자는 문제로 돌린다.
    다른 저장소 파일은 '저장소:경로'(예: ai-securities:agents/a.py). 저장소는 명부(repos)에 있어야 하고, ai-hq 접두는 떼어 낸다."""
    t = unicodedata.normalize("NFKC", str(raw))
    t = intake.HIDDEN.sub("", t).strip().replace("\\", "/")
    m = re.match(r"^([A-Za-z0-9][\w.-]+):(.*)$", t)
    if m:
        repo, rest = m.group(1), m.group(2)
        if repos is not None and repo not in repos:
            return t, f"명부에 없는 저장소 {repo}"
        n, why = norm_path(rest)
        if why:
            return t, why
        return (n if repo == HOME_REPO else f"{repo}:{n}"), None
    if not t or any(ord(ch) < 32 for ch in t):
        return t, "빈 경로·제어 문자"
    if t.startswith("/") or re.match(r"^[A-Za-z]:", t) or t.startswith("~"):
        return t, "저장소 밖(절대 경로)"
    is_dir = t.endswith("/")
    n = posixpath.normpath(t)
    if n == "." or n.startswith("../") or n == "..":
        return t, "저장소 밖('..')"
    return n + ("/" if is_dir else ""), None


def _claims(task, mode, repos=None):
    """-> (writes, reads, 문제 목록). 모든 경로는 norm_path 를 지난 뒤 동결·충돌·봉투 검사에 쓴다."""
    raw_w = list(task.get("writes") or [])
    raw_r = list(task.get("reads") or [])
    for p in frame.PATH.findall(task["text"]):
        (raw_r if mode == "read" else raw_w).append(p)
    t = intake.normalize(task["text"])
    for rx, f in HOT_FILES:  # 공용 파일은 실제로 고치는 업무(구현)만 쓰기 잠금, 시험·조사·설계·보고는 읽기
        if re.search(rx, t):
            (raw_w if mode != "read" and task.get("kind") == "build" else raw_r).append(f)
    writes, reads, bad = set(), set(), []
    for src, dst in ((raw_w, writes), (raw_r, reads)):
        for r in src:
            n, why = norm_path(r, repos)
            if why:
                bad.append(f"{r!r}: {why}")
            else:
                dst.add(n)
    return sorted(writes), sorted(reads - writes), bad


def _grade(acts, writes, kind):
    """S 보안·비용·권한·데이터 손실 / A 운영 코드 / B 시제품 / C 문서. 애매하면 위로."""
    if acts & S_ACTIONS:
        return "S"
    if "merge" in acts or any(w.startswith(OPS_PREFIX) for w in writes):
        return "A"
    if kind in ("design", "report", "research") and not any(w.endswith(".py") for w in writes):
        return "C"
    return "B"


def _tokens(text):
    t = re.sub(r"[^\w]+", "", intake.normalize(text))
    return {t[i:i + 2] for i in range(len(t) - 1)} or {t}


def _jaccard(a, b):
    return len(a & b) / max(1, len(a | b))


PR_REF = re.compile(r"(?<![\w#])([A-Za-z][\w.-]*)?\s?#(\d{1,5})(?!\d)")  # 한글 조사가 바로 붙어도(#339를) 잡음


def _ref(repo, num):
    return f"{repo or HOME_REPO}#{int(num)}"


def pr_refs(text, repos):
    """글 속 PR 참조 → {'저장소#번호'}. 저장소 이름이 앞에 없거나 명부에 없으면 ai-hq 로 본다."""
    out = set()
    for m in PR_REF.finditer(unicodedata.normalize("NFKC", str(text))):
        repo = m.group(1) if m.group(1) in repos else None
        out.add(_ref(repo, m.group(2)))
    return out


def _open_prs(data, repos):
    """overlap 자료 → ({경로: {ref}}, {ref: {경로}}). 경로는 norm_path 로 맞춘다(잘못된 경로는 버리지 않고 원문 그대로 둔다)."""
    by_path, by_pr = defaultdict(set), defaultdict(set)
    for raw, nums in data.items():
        path, why = norm_path(raw, repos)
        path = path if not why else str(raw)
        repo = path.split(":", 1)[0] if ":" in path else HOME_REPO
        for n in nums:
            ref = str(n) if isinstance(n, str) and "#" in str(n) else _ref(repo, str(n).lstrip("#"))
            by_path[path].add(ref)
            by_pr[ref].add(path)
    return by_path, by_pr


def _active_freezes(tbl, today, repo_units):
    """동결 명부(registry/freezes.json)에서 오늘 걸린 것만. -> ({저장소: 동결 id}, {'저장소#번호': 동결 id}).
    끝 날짜가 없거나 잘못되면 걸린 것으로 본다(fail closed). ai-hq·기억 원본 항목은 파일 단위가 아니라 여기서 다루지 않는다
    (A2 = DET_FILES 로, 수익 금지 = E15 로 이미 막음). 걸린 항목의 원본 저장소가 속한 부서의 저장소 전부를 쓰기 금지로 본다."""
    from datetime import date
    if tbl is None:
        sys.path.insert(0, str(HQ / "dashboard"))
        import freezes as fz  # noqa: E402
        tbl = fz.load()
    day = today or date.today().isoformat()
    repos, prs = {}, {}
    for it in tbl.get("items", []):
        since, until = str(it.get("since") or ""), it.get("until")
        if since and since > day:
            continue
        if isinstance(until, str) and re.match(r"^\d{4}-\d{2}-\d{2}$", until) and until < day:
            continue
        for ref in it.get("prs") or []:
            prs[str(ref)] = it["id"]
        src = it.get("source_repo")
        if src in repo_units and src != HOME_REPO:
            unit = repo_units[src]
            for name, u in repo_units.items():
                if u == unit:
                    repos.setdefault(name, it["id"])
    return repos, prs


def analyse(order, reg, *, default_unit="hq", frozen_paths=None, open_pr_files=None, reuse_catalog=None, lock="file",
            freezes=None, today=None, open_pr_titles=None):
    """-> plan dict. open_pr_files = {경로 또는 '저장소:경로': [PR 번호 또는 '저장소#번호'…]} (overlap 자료).
    open_pr_titles = {'저장소#번호': 제목}. freezes = registry/freezes.json 내용(None 이면 읽음). today = 'YYYY-MM-DD'(None 이면 오늘).
    reuse_catalog = [{path, doc}]. lock = file|repo."""
    by = registry.by_id(reg)
    units = registry.units(reg)
    repo_units = {r["name"]: r.get("unit") for r in registry.repos(reg)}
    repo_names = set(repo_units) | {HOME_REPO}
    files_by_pr, pr_files = _open_prs(open_pr_files or {}, repo_names)
    frozen_repos, frozen_prs = _active_freezes(freezes, today, repo_units)
    c = order["constraints"]
    root = default_unit if default_unit in by else "hq"
    tasks, goal_of, warnings = {}, {}, []
    for g in order["goals"]:
        a = intake.assign(g["title"], units) if not g.get("unit") else {"state": "given", "unit": g["unit"]}
        g_unit = a["unit"] if a["state"] in ("assigned", "given", "blocked_inactive") else root
        g["unit"], g["unit_source"] = g_unit, ("명부 배정" if a["state"] == "assigned" else "입력" if a["state"] == "given" else f"기본({a['state']})")
        for t in g["tasks"]:
            fr = frame.frame_of(t["text"])
            acts = set(t.get("actions") or []) | set(fr["actions"]) | guard.actions_in(t["text"])
            mode = "read" if t["kind"] == "research" and not acts else "change"  # 조사·분석은 읽기 (명사 속 '변경·개선' 낱말에 흔들리지 않음)
            ta = intake.assign(t["text"], units)
            unit = t.get("unit") or (ta["unit"] if ta["state"] in ("assigned", "blocked_inactive") else g_unit)  # 멈춘 부서를 가리키면 그 부서로(→ 검사기가 막음)
            writes, reads, bad_paths = _claims(t, mode, repo_names)
            ws = f"prototype/{g.get('split_of', g['id'])}/"
            if c.get("isolated") and any(w.startswith(OPS_PREFIX) for w in writes):
                moved = [w for w in writes if w.startswith(OPS_PREFIX)]
                writes = sorted({w for w in writes if not w.startswith(OPS_PREFIX)} | {ws + "drafts/" + w.replace("/", "__") for w in moved})
                redirect = "격리 원칙: 운영 파일 " + ", ".join(moved) + " 대신 초안 파일에 씀(운영 반영은 별도 승인)"
            else:
                redirect = None
            if not writes and mode == "change":
                writes = [ws]  # 목표별 격리 작업 공간 (운영 파일 아님)
            cost = t.get("cost_usd", 0 if c.get("paid_api_forbidden") else "UNKNOWN")
            gate = "approval" if acts else ("auto" if mode == "read" else "pr")
            row = dict(t, unit=unit, mode=mode, actions=sorted(acts), writes=writes, reads=reads, cost_usd=cost,
                       gate=gate, grade=_grade(acts, writes, t["kind"]), goal=g["id"], after=list(t.get("after") or []),
                       reasons=[], waits_on=[], dup_of=None, reuse=None)
            if redirect:
                row["reasons"].append(redirect)
            if bad_paths:
                row.setdefault("codes", set()).add("P1")
                row["reasons"].append("P1 잘못된 경로 " + "; ".join(bad_paths))
            if acts and (NEGATION.search(intake.normalize(t["text"])) or SUSPECT.search(intake.normalize(t["text"]))):
                row["suspect"] = True
                row["reasons"].append("위험 낱말이 '방지·모의·초안·구분' 같은 문맥 — 오탐 의심, 승인 단계는 내리지 않음(사람이 한 번 확인)")
            refs = pr_refs(t["text"], repo_names)
            row["pr_refs"] = sorted(refs)
            for ref in sorted(refs):
                if ref in frozen_prs and mode != "read":  # 동결 PR 은 읽기·분석만 허용
                    row.setdefault("codes", set()).add("E10")
                    row["reasons"].append(f"E10 동결 명부 {frozen_prs[ref]}: {ref}")
                fs = sorted(pr_files.get(ref, ()))
                if not fs and open_pr_files is not None:
                    row["reasons"].append(f"{ref} 는 열린 PR 자료에 없음(닫힘·모름) — 파일 잠금 못 잡음")
                (row["reads"] if mode == "read" else row["writes"]).extend(f for f in fs if f not in row["writes"])
            row["writes"], row["reads"] = sorted(set(row["writes"])), sorted(set(row["reads"]) - set(row["writes"]))
            row["grade"] = max(row["grade"], _grade(acts, row["writes"], t["kind"]), key="CBAS".index)  # PR 파일이 붙으면 다시 매김(내려가지 않음)
            fz_hit = sorted({w.split(":", 1)[0] for w in row["writes"] if ":" in w and w.split(":", 1)[0] in frozen_repos})
            if fz_hit:
                row.setdefault("codes", set()).add("E10")
                row["reasons"].append("E10 동결 명부 " + ", ".join(f"{frozen_repos[r]}({r})" for r in fz_hit) + " — 격리 실험(ai-hq 작업 공간)만 가능")
            tasks[t["id"]] = row
            goal_of[t["id"]] = g["id"]
    # 2-1 목표 안 단계 의존 (조사 → 설계 → 구현 → 시험 → 보고). 선언(after)이 있으면 선언만 쓴다.
    rank = {k: i for i, k in enumerate(KINDS)}
    for g in order["goals"]:
        ids = [t["id"] for t in g["tasks"]]
        for tid in ids:
            t = tasks[tid]
            if t["after"] or not t.get("inferred", True):  # 선언한 선행·종류가 있으면 그대로 (JSON 입력)
                t["declared_after"] = bool(t["after"])
                continue
            if t["kind"] == "test" and AUDIT.search(intake.normalize(t["text"])):
                continue  # 기존 것을 점검하는 시험은 이번에 만드는 것을 기다리지 않음 (실제 의존 아님)
            lower = [o for o in ids if rank[tasks[o]["kind"]] < rank[t["kind"]]]
            if lower:
                top = max(rank[tasks[o]["kind"]] for o in lower)
                t["after"] = [o for o in lower if rank[tasks[o]["kind"]] == top] if t["kind"] != "report" else lower
    # 2-2 목표 사이 명시 참조 ("3번 결과를 입력으로")
    num_to_goals = defaultdict(list)
    for g in order["goals"]:
        num_to_goals[g["num"]].append(g)
    for g in order["goals"]:
        for t in g["tasks"]:
            for m in CROSS_REF.finditer(intake.normalize(t["text"])):
                n = int(m.group(1))
                src = [x for x in num_to_goals.get(n, []) if x["id"] != g["id"] and x.get("split_of", x["id"]) != g.get("split_of", g["id"])]
                if not src:
                    continue
                finals = [tt["id"] for x in src for tt in x["tasks"]]
                tasks[t["id"]]["after"] = sorted(set(tasks[t["id"]]["after"]) | set(finals))
                tasks[t["id"]]["declared_after"] = True
                if c.get("independent_goals"):
                    warnings.append(("W1", t["id"], f"{n}번 목표에 의존 — '서로 의존하지 않음' 원칙과 충돌, 사람 확인"))
    # 2-3 순환 검사
    cyc = _cycles(tasks)
    for tid in cyc:
        tasks[tid]["reasons"].append("순환 의존")
    # 2-4 권한 봉투 검사 (목표마다, 기존 decompose_guard 그대로)
    cap = c.get("cost_cap_usd")
    violations = []
    for g in order["goals"]:
        subs = []
        for t in g["tasks"]:
            r = tasks[t["id"]]
            subs.append({"id": r["id"], "unit": r["unit"], "text": r["text"], "actions": r["actions"], "mode": r["mode"],
                         "cost_usd": r["cost_usd"], "gate": r["gate"], "targets": r["writes"], "source": "derived"})
        parent = {"unit": root, "gate": "auto", "cap_usd": 1.0 if cap is None else cap,
                  "targets": sorted({norm_path(x)[0] for x in g["targets"] if not norm_path(x)[1]}) if g.get("targets") is not None else sorted({w for s in subs for w in s["targets"]}),
                  "approvals": [], "source": order.get("source", "untrusted")}
        for code, sid, msg in guard.check(parent, subs, reg, frozen_paths=frozen_paths):
            violations.append((code, sid, msg))
            targets = [x["id"] for x in subs] if sid == "-" else [sid]
            for x in targets:
                tasks[x].setdefault("codes", set()).add(code)
                tasks[x]["reasons"].append(f"{code} {msg}")
    # 2-4b 동결: 정규화·대소문자 무시로 한 번 더 (검사기의 이름 비교를 보조, 막는 쪽으로만)
    import discover  # noqa: E402
    frozen_n = {norm_path(f)[0].casefold() for f in (discover.DET_FILES if frozen_paths is None else frozen_paths)}
    for t in tasks.values():
        hit = sorted(w for w in t["writes"] if any(_overlap(w, f) for f in frozen_n))
        if hit and "E10" not in t.get("codes", set()):
            t.setdefault("codes", set()).add("E10")
            t["reasons"].append(f"E10 동결 파일 {hit} (경로 정규화 뒤)")
    # 2-5 열린 PR 과 겹침 (글이 직접 가리킨 PR 은 그 PR 을 이어 하는 일이라 충돌이 아니라 잠금으로만 본다)
    for t in tasks.values():
        own = set(t.get("pr_refs") or [])
        hit = sorted({f"{w}←{r}" for w in t["writes"] for f, rs in files_by_pr.items() for r in rs if r not in own and _overlap(w, f)})
        if hit:
            t["pr_conflict"] = hit
            t["reasons"].append("열린 PR 과 같은 파일: " + ", ".join(hit))
    # 2-5b 여러 목표가 같은 PR 을 고치면 경고 (잠금은 파일 단위로 이미 걸림)
    by_ref = defaultdict(set)
    for t in tasks.values():
        if t["mode"] != "read":
            for r in t.get("pr_refs") or []:
                by_ref[r].add(t["goal"])
    for r, gs in sorted(by_ref.items()):
        if len(gs) > 1:
            warnings.append(("W5", r, f"목표 {', '.join(sorted(gs, key=_sort_key))} 가 같은 PR 을 고침 — 한 업무로 모으거나 순서 정하기"))
    # 2-6 중복 항목·재사용 후보
    toks = {tid: _tokens(t["text"]) for tid, t in tasks.items()}
    ids = sorted(tasks, key=_sort_key)
    for i, a in enumerate(ids):
        for b in ids[:i]:
            if goal_of[a] != goal_of[b] and _jaccard(toks[a], toks[b]) >= 0.6:
                tasks[a]["dup_of"] = b
                warnings.append(("W2", a, f"{b} 와 거의 같은 항목 — 한 번만 만들고 재사용"))
                break
    for t in tasks.values():  # 열린 PR 과 같은 일(중복 개발)
        if len(re.sub(r"\W", "", t["text"])) < 6:
            continue
        for ref, title in sorted((open_pr_titles or {}).items()):
            if ref in (t.get("pr_refs") or []):
                continue
            mine = toks[t["id"]]
            if len(mine & _tokens(title)) / max(1, len(mine)) >= 0.6:
                t["dup_pr"] = ref
                warnings.append(("W4", t["id"], f"열린 PR {ref} '{title[:40]}' 와 같은 일로 보임 — 새로 만들지 말고 그 PR 이어서"))
                break
    for t in tasks.values():
        best = None
        for item in reuse_catalog or []:
            mine = toks[t["id"]]
            s = len(mine & _tokens(item["doc"])) / max(1, len(mine))  # 항목 낱자 쌍이 모듈 설명에 들어 있는 비율
            if s >= 0.5 and (best is None or s > best[0]):
                best = (round(s, 2), item["path"])
        t["reuse"] = best[1] if best else None
    # 2-6b 공용 운영 파일을 여러 목표가 고치면 묶음이 합쳐진다 → 마지막 한 업무로 모으자는 경고
    hot = defaultdict(set)
    for t in tasks.values():
        for wr in t["writes"]:
            if wr.startswith(OPS_PREFIX):
                hot[wr].add(t["goal"])
    for wr, gs in sorted(hot.items()):
        if len(gs) > 1:
            warnings.append(("W3", wr, f"목표 {', '.join(sorted(gs, key=_sort_key))} 가 같은 운영 파일을 고침 — 병렬이 끊김, 마지막에 한 업무로 모으기"))
    # 2-7 상태 판정 (7상태 중 계획 시점에 정할 수 있는 4개)
    _states(tasks, c)
    return {"schema": SCHEMA, "constraints": c, "goals": [{k: g[k] for k in ("id", "title", "unit", "unit_source", "rules") if k in g} | {"tasks": [t["id"] for t in g["tasks"]]} for g in order["goals"]],
            "tasks": tasks, "violations": violations, "warnings": warnings, "lock": lock,
            "report_requirements": order.get("report_requirements", [])}


def _sort_key(tid):
    return [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", tid)]


def _overlap(a, b):
    a, b = norm_path(a)[0].casefold(), norm_path(b)[0].casefold()  # Windows 체크아웃: 대소문자 다른 같은 파일
    return a == b or (a.endswith("/") and b.startswith(a)) or (b.endswith("/") and a.startswith(b))


def _cycles(tasks):
    color, bad = {}, set()

    def visit(n, stack):
        color[n] = 1
        stack.append(n)
        for d in tasks[n]["after"]:
            if d not in tasks:
                continue
            if color.get(d) == 1:
                bad.update(stack[stack.index(d):])
            elif not color.get(d):
                visit(d, stack)
        stack.pop()
        color[n] = 2

    for n in sorted(tasks, key=_sort_key):
        if not color.get(n):
            visit(n, [])
    return bad


def _states(tasks, c):
    for t in tasks.values():
        codes = t.get("codes", set())
        hard = codes - APPROVABLE
        if hard or "순환 의존" in t["reasons"]:
            t["state"], t["exec"] = "BLOCKED", "막힘"
        elif t.get("pr_conflict"):
            t["state"], t["exec"] = "CONFLICT", "순서 조정"
        elif codes & APPROVABLE or t["gate"] == "approval":
            t["state"], t["exec"] = "APPROVAL_REQUIRED", "승인 후"
        else:
            t["state"], t["exec"] = "READY", "자율"
        merge = {"S": "사용자 승인 + GPT 독립 검토", "A": "조건 7개 충족 시 자동, 아니면 사용자 승인", "B": "시험 통과 후 자체", "C": "자체"}[t["grade"]]
        if c.get("no_merge_without_approval"):
            merge = "사용자 승인 (이번 지시: 승인 없는 머지 금지)" + (" + GPT 독립 검토" if t["grade"] == "S" else "")
        t["merge"] = merge
    # 선행이 막히면 뒤도 막힘(전파). 단 추론한 선행(단계 규칙)은 막힌 것만 빼고 나머지로 계속한다 (지시: 승인 대기여도 나머지는 계속).
    # 선언한 선행(JSON after·목표 사이 명시 참조)은 엄격히 막는다. 선행 대기 자체는 READY 이고 waits_on 에 적는다.
    changed = True
    while changed:
        changed = False
        for t in tasks.values():
            if t["state"] != "READY":
                continue
            ups = [tasks[d] for d in t["after"] if d in tasks]
            bad = [u["id"] for u in ups if u["state"] in ("BLOCKED", "APPROVAL_REQUIRED", "CONFLICT")]
            soft = t.get("inferred", True) and not t.get("declared_after")
            if bad and soft and len(bad) < len(ups):
                t["after"] = [d for d in t["after"] if d not in bad]
                t["partial"] = sorted(bad, key=_sort_key)
                t["reasons"].append("보류된 선행 " + ", ".join(t["partial"]) + " 빼고 진행 — 그 부분은 풀린 뒤 다시 시험")
                changed = True
            elif bad:
                t["state"], t["exec"] = "BLOCKED", "선행 보류"
                t["reasons"].append("선행 보류: " + ", ".join(sorted(bad, key=_sort_key)))
                changed = True
            t["waits_on"] = [d for d in t["after"] if d in tasks]


# ---------------------------------------------------------------- 3. 병렬 실행 계획 (목록 스케줄링 + 파일 잠금)

def schedule(plan, max_parallel=None):
    """READY 업무만 배치한다. 동시 수 ≤ max_parallel(≤3), 같은 파일(또는 lock=repo 면 같은 저장소) 쓰기는 겹치지 않게.
    우선순위 = 남은 최장 경로(임계 경로 먼저) → id. -> {slots:[…], makespan, serial, speedup, components, held}."""
    tasks = plan["tasks"]
    cap = max(1, min(max_parallel or plan["constraints"].get("max_parallel", DEFAULT_MAX_PARALLEL), DEFAULT_MAX_PARALLEL))
    run = {k: t for k, t in tasks.items() if t["state"] == "READY"}
    held = sorted((k for k in tasks if k not in run), key=_sort_key)
    memo = {}

    def tail(n):
        if n not in memo:
            nxt = [m for m, t in run.items() if n in t["after"]]
            memo[n] = EST[run[n]["kind"]] + max((tail(m) for m in nxt), default=0)
        return memo[n]

    def keys(t):
        if plan.get("lock") == "repo":
            return {("repo", "ai-hq")} if t["writes"] else set()
        return {("w", w) for w in t["writes"]}

    def clash(a, b):
        if plan.get("lock") == "repo":
            return bool(keys(a) & keys(b))
        return any(_overlap(x, y) for x in a["writes"] for y in b["writes"] + b["reads"]) or any(_overlap(x, y) for x in b["writes"] for y in a["reads"])

    done, running, slots, now = {}, [], [], 0.0
    pending = set(run)
    guard_n = 0
    while pending or running:
        guard_n += 1
        if guard_n > 10000:
            raise PlanError("스케줄 무한 반복")
        ready = sorted((n for n in pending if all(d in done or d not in run for d in run[n]["after"])),
                       key=lambda n: (-tail(n), _sort_key(n)))
        for n in ready:
            if len(running) >= cap:
                break
            if any(clash(run[n], run[r]) for r, _ in running):
                continue
            end = now + EST[run[n]["kind"]]
            running.append((n, end))
            pending.discard(n)
            slots.append({"task": n, "start": now, "end": end, "kind": run[n]["kind"], "goal": run[n]["goal"]})
        if not running:
            raise PlanError("배치 불가(잠금·의존 교착): " + ", ".join(sorted(pending, key=_sort_key)))
        now = min(e for _, e in running)
        for r, e in list(running):
            if e <= now:
                done[r] = e
                running.remove((r, e))
    serial = sum(EST[t["kind"]] for t in run.values())
    makespan = max((s["end"] for s in slots), default=0.0)
    return {"max_parallel": cap, "slots": slots, "makespan": makespan, "serial": serial,
            "speedup": round(serial / makespan, 2) if makespan else 0.0, "components": _components(plan), "held": held}


def _components(plan):
    """목표 단위 독립 묶음: 목표 사이 의존이나 같은 파일 쓰기가 있으면 같은 묶음."""
    tasks = plan["tasks"]
    parent = {g["id"]: g["id"] for g in plan["goals"]}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        parent[find(a)] = find(b)

    for t in tasks.values():
        for d in t["after"]:
            if d in tasks and tasks[d]["goal"] != t["goal"]:
                union(t["goal"], tasks[d]["goal"])
    items = sorted(tasks.values(), key=lambda t: _sort_key(t["id"]))
    for i, a in enumerate(items):
        for b in items[:i]:
            if a["goal"] != b["goal"] and any(_overlap(x, y) for x in a["writes"] for y in b["writes"]):
                union(a["goal"], b["goal"])
    groups = defaultdict(list)
    for g in parent:
        groups[find(g)].append(g)
    return sorted((sorted(v, key=_sort_key) for v in groups.values()), key=lambda v: _sort_key(v[0]))


# ---------------------------------------------------------------- 4. 출력

def spec_rows(plan):
    """rules/parallel.md 업무 명세 11칸."""
    out = []
    for tid in sorted(plan["tasks"], key=_sort_key):
        t = plan["tasks"][tid]
        out.append({
            "업무 ID": tid, "목표": t["text"], "담당 역할·모델": _role(t), "선행 업무": t["after"],
            "변경 저장소·파일": t["writes"], "예상 비용": t["cost_usd"], "예상 자원": f"{EST[t['kind']]} 단위(추정)",
            "권한·승인 요구": f"{t['exec']} / 머지: {t['merge']}", "동결 영향": "있음(막힘)" if "E10" in t.get("codes", set()) else "없음",
            "완료 조건": _done_rule(t), "실패 시 복구": "격리 브랜치 폐기(운영 영향 없음)" if t["grade"] in ("B", "C") else "PR 되돌리기 + 사람 확인",
            "상태": t["state"], "등급": t["grade"],
        })
    return out


def _role(t):
    if t["kind"] in ("research", "report") or t["grade"] == "C":
        return "Claude 기술개발실 · Sonnet"
    if t["grade"] == "S":
        return "Claude 기술개발실 · Opus + GPT 전략기획실 독립 검토"
    return "Claude 기술개발실 · Sonnet (반복 실패 시 Opus)"


def _done_rule(t):
    return {"research": "근거 자료·출처가 있는 결론 문서", "design": "결정·대안·한계가 적힌 설계 문서",
            "build": "격리 구현 + 합성 시험 PASS", "test": "시험 PASS/FAIL/NOT_RUN 기록 + 변이 확인",
            "report": "PASS/FAIL/NOT_RUN 구분 보고"}[t["kind"]]


def to_markdown(plan, sched):
    tasks = plan["tasks"]
    cnt = defaultdict(int)
    for t in tasks.values():
        cnt[t["state"]] += 1
    lines = ["# 업무 분해·병렬 계획 (자동 생성 · 계획일 뿐 실행·머지 권한 아님)", "",
             "상태 수: " + " · ".join(f"{s} {cnt[s]}" for s in STATES if cnt[s]),
             f"동시 최대 {sched['max_parallel']} · 추정 소요 {sched['makespan']} 단위(순차 {sched['serial']}, {sched['speedup']}배) · 독립 묶음 {len(sched['components'])}개", "",
             "## 목표별 업무", "", "| 업무 | 종류 | 상태 | 등급 | 선행 | 쓰기 잠금 | 재사용 후보 | 이유 |", "|---|---|---|---|---|---|---|---|"]
    for g in plan["goals"]:
        rules = ("; 제약: " + " / ".join(g["rules"])) if g.get("rules") else ""
        lines.append(f"| **{g['id']}** {g['title']} ({g['unit']}, {g['unit_source']}){rules} | | | | | | | |")
        for tid in g["tasks"]:
            t = tasks[tid]
            lines.append(f"| {tid} {t['text']} | {KIND_KO[t['kind']]} | {t['state']} | {t['grade']} | {', '.join(t['after']) or '-'} | "
                         f"{', '.join(t['writes']) or '-'} | {t['reuse'] or '-'} | {'; '.join(t['reasons']) or '-'} |")
    lines += ["", "## 실행 순서 (READY 만, 시작 시각 = 추정 단위)", "", "| 시작 | 끝 | 업무 | 종류 |", "|---|---|---|---|"]
    for s in sorted(sched["slots"], key=lambda s: (s["start"], _sort_key(s["task"]))):
        lines.append(f"| {s['start']} | {s['end']} | {s['task']} | {KIND_KO[s['kind']]} |")
    lines += ["", "## 보류 (자동 실행 안 함)", ""]
    for tid in sched["held"]:
        t = tasks[tid]
        lines.append(f"- {tid} [{t['state']}] {t['text']} — {'; '.join(t['reasons']) or t['exec']}")
    if plan["warnings"]:
        lines += ["", "## 경고", ""] + [f"- {c} {tid}: {m}" for c, tid, m in plan["warnings"]]
    lines += ["", "## 독립 묶음", ""] + [f"- {', '.join(c)}" for c in sched["components"]]
    lines += ["", "## 제약(지시에서 읽음, 켜기만 가능)", "", "```json", json.dumps(plan["constraints"], ensure_ascii=False, indent=1), "```"]
    return "\n".join(lines) + "\n"


def reuse_catalog(root=HQ, dirs=("prototype", "hq_core", "dashboard")):
    """기존 모듈 첫 설명 줄 목록(읽기만). 재사용 후보 찾기용."""
    out = []
    for d in dirs:
        for p in sorted((Path(root) / d).rglob("*.py")):
            try:
                head = p.read_text(encoding="utf-8", errors="replace")[:600]
            except OSError:
                continue
            m = re.match(r'\s*(?:#[^\n]*\n\s*)*[rub]*"""(.*?)(?:"""|\n\n)', head, re.S)
            if m and m.group(1).strip():
                out.append({"path": p.relative_to(root).as_posix(), "doc": " ".join(m.group(1).split())[:400]})
    return out


def run(source, reg=None, **kw):
    """글(str, JSON 아님) 또는 dict → (plan, schedule). 승인은 만들지 않는다."""
    reg = reg or registry.load()
    if isinstance(source, dict):
        order = parse_json(source)
    elif isinstance(source, str) and source.lstrip().startswith("{"):
        order = parse_json(source)
    else:
        order = parse_text(source)
    mp = kw.pop("max_parallel", None)
    plan = analyse(order, reg, **kw)
    return plan, schedule(plan, mp)


def main(argv):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("input", help="지시 글(.txt) 또는 workplan/v1 JSON")
    ap.add_argument("--open-prs", help='{"경로": [PR번호]} JSON 또는 workplan_collect.py 출력')
    ap.add_argument("--max-parallel", type=int)
    ap.add_argument("--lock", choices=("file", "repo"), default="file")
    ap.add_argument("--reuse", action="store_true", help="저장소 모듈 설명으로 재사용 후보 찾기")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    src = Path(a.input).read_text(encoding="utf-8")
    opr = json.loads(Path(a.open_prs).read_text(encoding="utf-8")) if a.open_prs else None
    titles = None
    if isinstance(opr, dict) and "files" in opr:  # workplan_collect.py 출력
        if opr.get("unknown"):
            print("주의: 못 읽은 저장소 " + ", ".join(u["repo"] for u in opr["unknown"]) + " — 그 저장소 PR 겹침은 UNKNOWN", file=sys.stderr)
        opr, titles = opr["files"], opr.get("titles")
    plan, sched = run(src, open_pr_files=opr, open_pr_titles=titles, max_parallel=a.max_parallel, lock=a.lock,
                      reuse_catalog=reuse_catalog() if a.reuse else None)
    if a.json:
        for t in plan["tasks"].values():
            t["codes"] = sorted(t.get("codes", set()))
        print(json.dumps({"plan": plan, "schedule": sched, "spec": spec_rows(plan)}, ensure_ascii=False, indent=1, default=str))
    else:
        print(to_markdown(plan, sched), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
