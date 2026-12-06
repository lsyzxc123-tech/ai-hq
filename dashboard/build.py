"""본사 대시보드 자료 만들기.

옆에 같이 받아 둔 저장소(../ai-securities 등)를 읽기만 해서 dashboard/data/*.json 을 만든다.
다른 저장소는 고치지 않는다. 비밀값 없음. 네트워크는 gh 로 읽기만 (열린 PR 목록, Actions 사용량 — `usage.py`). gh 가 없으면 빈칸.

실행: python dashboard/build.py   (ai-hq 폴더에서, 형제 폴더에 다른 저장소가 있어야 함)
"""
import csv
import json
import re
import subprocess
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path

import expiry
import registry
import roadmap as roadmap_md
import usage as actions_usage
import runs as actions_runs

HQ = Path(__file__).resolve().parent.parent
ROOT = HQ.parent
OUT = HQ / "dashboard" / "data"
OWNER = "lsyzxc123-tech"
KST = timezone(timedelta(hours=9))

# 조직 명부 (registry/units.yaml) — 저장소·부서·토큰 목록의 단일 원본. 새 부서는 명부에만 넣으면 여기도 따라온다.
try:
    REG = registry.load()
    REG_ERRORS, REG_WARNINGS = registry.validate(REG)
except Exception as e:  # 명부 파일이 깨짐 → 빈 명부로 계속 (할 일 맨 위에 오류)
    REG, REG_ERRORS, REG_WARNINGS = {"units": []}, [f"명부를 못 읽음 ({type(e).__name__})"], []
_REG_REPOS = registry.repos(REG)
CACHE_X = registry.cache_multipliers(REG)  # 모델별 (캐시 쓰기 배수, 읽기 배수)
PRICE = registry.model_prices(REG)  # 모델별 단가 (1M 토큰당 USD) — 명부 model_prices 칸
# 저장소 → (명단의 프로젝트, 한 줄 역할). 본사가 읽지 않는 게시 전용 저장소(read: false)는 뺀다.
REPOS = {r["name"]: (r["project"], registry.repo_role(r)) for r in _REG_REPOS if r["read"]}
PAUSED = {r["name"] for r in _REG_REPOS if r["status"] in ("paused", "suspended", "archived")}


def git(repo, *args):
    try:
        return subprocess.run(["git", "-C", str(ROOT / repo), *args], capture_output=True, text=True,
                              timeout=30).stdout.strip()
    except Exception:
        return ""


def read(path):
    try:
        return Path(path).read_text(encoding="utf-8")
    except Exception:
        return ""


def first_match(text, pattern):
    m = re.search(pattern, text, re.M)
    return m.group(1).strip() if m else ""


def clean(s, n=140):
    s = re.sub(r"[*`>#]|\[([^\]]*)\]\([^)]*\)", lambda m: m.group(1) or "", s).strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def latest(folder, pattern):
    # 파일 이름 속 날짜 순 (같은 날이면 이름 순). 이름만 정렬하면 '재점검2' 가 '재점검_' 보다 앞에 옴
    key = lambda n: (first_match(n, r"(\d{4}-\d\d-\d\d)"), n)
    files = sorted((p.name for p in (ROOT / folder).glob(pattern)), key=key) if (ROOT / folder).exists() else []
    return files[-1] if files else ""


# ---------- 프로젝트 명단 ----------
def projects():
    rows = []
    for line in read(HQ / "projects.md").splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) != 7 or cells[0] in ("이름", "") or set(cells[0]) <= set("-"):
            continue
        rows.append(dict(zip(["name", "repo", "status", "monthly_limit", "next", "why", "last_check"], cells)))
    return rows


# ---------- 저장소별 현황 (읽기만) ----------
def headline(repo):
    """그 저장소가 스스로 적어 둔 최신 상태 한 줄과 다음 할 일."""
    r = ROOT / repo
    head, nxt = "", ""
    if repo == "ai-securities":
        rep = latest(f"{repo}/reports", "게이트_*.md")
        t = read(r / "reports" / rep)
        head = clean(first_match(t, r"^# (.+)$"))
        nxt = clean(first_match(t, r"^- 다음: (.+)$"))
    elif repo == "chart-ai":
        d = latest(f"{repo}/results", "chart_*.xlsx")[6:16]
        head = f"평일 자동 분석 중 · 마지막 결과 {d}" if d else ""
        nxt = clean(first_match(read(r / "CLAUDE.md"), r"^3\. (.+)$"))
    elif repo == "swing-lab":
        t = read(r / "results/screener/latest.md")
        day = first_match(t, r"\((\d{4}-\d\d-\d\d) close")
        note = first_match(t, r"^- (.+)$")
        cnt = first_match(t, r"^## 후보 (\d+)개")
        head = clean(f"{day} 스크리너: {note} 후보 {cnt}개") if day else ""
    elif repo == "earnings-ai":
        d = latest(f"{repo}/reports", "20??-??-??.xlsx")[:10]
        head = f"평일 21:30 KST 자동 채점 중 · 마지막 보고서 {d}" if d else ""
    elif repo == "momentum-bot":
        head = clean(first_match(read(r / "README.md"), r"^> ⛔ (.+)$"))
        nxt = "v2 설계 승인 대기 (코드는 승인 뒤)"
    elif repo == "oci-auto-retry":
        head = "자동 재시도 v1 머지됨 (2026-11-26)" if (r / "README.md").exists() else ""
    elif repo == "ai-securities-dashboard":
        head = clean(git(repo, "log", "-1", "--format=%s"))
    elif repo == "ai-hq":
        head = "규칙 3종·명단·템플릿 준비됨"
    return head, nxt


def open_prs():
    """gh 가 있으면 열린 PR 목록. 없으면 None (화면에는 '모름')."""
    try:
        out = subprocess.run(["gh", "api", "-X", "GET", "search/issues", "-f",
                              f"q=is:pr is:open user:{OWNER}", "-f", "per_page=100"],
                             capture_output=True, text=True, timeout=60)
        items = json.loads(out.stdout)["items"]
    except Exception:
        return None
    notes = pr_notes()
    return [{"repo": i["repository_url"].rsplit("/", 1)[-1], "number": i["number"],
             "title": i["title"], "url": i["html_url"], "opened": i["created_at"][:10],
             "head": expiry.live_head(i["repository_url"].rsplit("/", 1)[-1], i["number"]) or "",  # 승인 버튼이 누른 순간의 버전에 묶는 값
             "waiting_approval": "승인" in i["title"], "draft": bool(i.get("draft")),
             **dict(zip(("note", "no_button", "due"), notes.get((i["repository_url"].rsplit("/", 1)[-1], str(i["number"])), ("", False, "급하지 않음"))))}
            for i in items]


def pr_notes():
    """dashboard/pr_notes.md 표 → {(저장소, PR 번호): ('승인하면 …' 한 줄, 버튼 숨김 여부, 마감 문구)}. 마감이 비면 '급하지 않음'."""
    out = {}
    for line in read(HQ / "dashboard" / "pr_notes.md").splitlines():
        c = [x.strip() for x in line.strip().strip("|").split("|")]
        if len(c) in (4, 5) and c[1].isdigit():
            out[(c[0], c[1])] = (c[2], c[3] == "숨김", (c[4] if len(c) == 5 else "") or "급하지 않음")
    return out


def repos(prs, listed):
    rows = []
    today = datetime.now(KST).date()
    for repo, (project, role) in REPOS.items():
        if not (ROOT / repo / ".git").exists():
            rows.append({"repo": repo, "project": project, "role": role, "state": "못 읽음", "last_commit": "",
                         "days_quiet": None, "headline": "이 세션에 저장소가 없음", "next": "", "open_prs": None,
                         "in_list": repo in listed, "hq_header": False})
            continue
        last = git(repo, "log", "-1", "--format=%cs")
        quiet = (today - datetime.strptime(last, "%Y-%m-%d").date()).days if last else None
        head, nxt = headline(repo)
        stopped = repo in PAUSED
        state = "중단" if stopped else ("조용함" if quiet is not None and quiet > 7 else "움직임")
        rows.append({
            "repo": repo, "project": project, "role": role, "state": state, "last_commit": last,
            "days_quiet": quiet, "headline": head, "next": nxt,
            "open_prs": None if prs is None else sum(p["repo"] == repo for p in prs),
            "in_list": repo in listed,
            "hq_header": "ai-hq" in read(ROOT / repo / "CLAUDE.md") if repo != "ai-hq" else True,
        })
    return rows


# ---------- 조직도 (명부 + 저장소 현황·토큰·공개 점검으로 건강 상태) ----------
def units(data):
    """명부의 부서를 깊이 우선 순서로. 건강 = 자기 저장소들의 상태·토큰 만료·공개 점검 결과 중 가장 나쁜 것."""
    today = datetime.now(KST).date()
    repo_state = {r["repo"]: r["state"] for r in data.get("repos", [])}
    leaks = (data.get("leaks") or [{}])[0].get("findings", [])
    rows = registry.tree_rows(REG)
    for row in rows:
        bad, warn = [], []
        if row["status"] in ("active",):
            for n in row["repo_names"]:
                st = repo_state.get(n)
                if st == "못 읽음":
                    bad.append(f"{n} 못 읽음")
                elif st == "조용함":
                    warn.append(f"{n} 7일 넘게 커밋 없음")
        for t in registry.tokens(REG):
            if t["unit"] == row["id"] and re.fullmatch(r"\d{4}-\d\d-\d\d", t["expires"]):
                left = (datetime.strptime(t["expires"], "%Y-%m-%d").date() - today).days
                if left < 0:
                    bad.append(f"{t['name']} 만료")
                elif left <= 30:
                    warn.append(f"{t['name']} 만료 {left}일 전")
        for e in (data.get("envcheck") or [{}])[0].get("repos", []):
            if e["repo"] in row["repo_names"] and e["level"] != "초록":
                (bad if e["level"] == "빨강" else warn).append(f"시크릿 환경 {e['level']} ({e['repo']})")
        for f in leaks:
            if f["repo"] in row["repo_names"] and not f.get("allowed"):
                (bad if f["level"] == "빨강" else warn).append(f"공개 점검 {f['kind']} ({f['repo']})")
        if row["status"] in ("idea", "archived"):
            health = "—"
        elif bad:
            health = "나쁨"
        elif warn:
            health = "주의"
        elif row["status"] == "active" and not row["repo_names"]:
            health, warn = "주의", ["저장소가 본사에 안 붙음"]
        else:
            health = "좋음"
        row["health"] = health
        row["health_note"] = " · ".join(dict.fromkeys(bad + warn))
        row["open_prs"] = sum(1 for p in data.get("prs") or [] if p["repo"] in row["repo_names"])
        row["repo_names"] = ", ".join(row["repo_names"])
    return rows


# ---------- 기록된 AI 비용 (월·저장소별) ----------
def n_len(day):
    return 10 if day else 7


LEDGER_READ = []  # 이번에 읽은 SQLite 장부의 브랜치·실제 커밋 SHA (cost_unknown 요약에 붙여 무엇을 읽었는지 남김)


def ledger_ref(branch):
    """비용 장부 브랜치를 받아 두는 자리. 워크플로가 `git fetch origin +<branch>:<이 ref>` 로 받는다 (FETCH_HEAD 는 마지막에 받은 것이라 쓰지 않음)."""
    return f"refs/hq-ledger/{branch}"


def sqlite_ledger(repo_dir, branch, path):
    """그 저장소의 branch:path SQLite → (날짜별 [(날짜, 합계 usd, 건수)], 날짜별 {날짜: 비용 모름 건수}, 읽음 여부).
    usd 가 비었거나 숫자가 아닌 줄은 0원이 아니라 '모름'으로 센다. 못 읽으면 ([], {}, False)."""
    import sqlite3
    import tempfile
    if not re.fullmatch(r"[A-Za-z0-9._/-]+", branch or "") or ".." in branch:
        return [], {}, False
    try:
        sha = subprocess.run(["git", "-C", str(repo_dir), "rev-parse", "--verify", "-q", f"{ledger_ref(branch)}^{{commit}}"],
                             capture_output=True, text=True, timeout=30)
        if sha.returncode != 0:
            return [], {}, False
        LEDGER_READ.append({"repo": Path(repo_dir).name, "branch": branch, "path": path, "commit": sha.stdout.strip()})
        blob = subprocess.run(["git", "-C", str(repo_dir), "show", f"{sha.stdout.strip()}:{path}"],
                              capture_output=True, timeout=60, check=True).stdout
        if not blob:
            return [], {}, False
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "l.sqlite"
            f.write_bytes(blob)
            con = sqlite3.connect(f"file:{f}?mode=ro", uri=True)
            try:
                rows = con.execute("""SELECT substr(ts,1,10),
                    SUM(CASE WHEN typeof(usd) IN ('integer','real') AND usd>=0 THEN usd END),
                    SUM(CASE WHEN typeof(usd) IN ('integer','real') AND usd>0 THEN 1 ELSE 0 END),
                    SUM(CASE WHEN typeof(usd) IN ('integer','real') AND usd>=0 THEN 0 ELSE 1 END)
                    FROM cost_ledger GROUP BY 1""").fetchall()
            finally:
                con.close()
    except Exception:
        return [], {}, False
    known = [(w, float(u or 0), int(n)) for w, u, n, _ in rows if w and u]  # 예전처럼 0원 줄은 건수에 안 넣음
    unknown = {(w or ""): int(x) for w, _, _, x in rows if x}
    return known, unknown, True


def price_of(model):
    """모델 단가 (입력, 출력). 단가표에 없으면 None — 0원으로 치지 않는다."""
    return PRICE.get(model)


def csv_ledger(path, src):
    """CSV 장부 → (시각, usd 또는 None). None = 비용 모름 (단가표에 없는 모델·빈 칸·숫자 아님·음수).
    0 은 장부에 0 이라고 적힌 진짜 무료만. 파일이 없으면 아무것도 안 냄."""
    if not path.exists():
        return
    with open(path, encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            when = r.get(src["when"])
            try:
                if src["kind"] == "tokens":
                    price = price_of(r.get(src.get("model", "model")))
                    if price is None:
                        yield when, None
                        continue
                    pi, po = price
                    model = r[src.get("model", "model")]
                    usd = int(r[src.get("input", "input_tokens")]) * pi / 1e6 + int(r[src.get("output", "output_tokens")]) * po / 1e6
                    if src.get("cache_write") or src.get("cache_read"):  # 캐시 토큰 칸이 있는 장부만: 쓰기·읽기는 입력 단가의 배수
                        wx, rx = CACHE_X.get(model, (1.25, 0.1))
                        cw = int(r.get(src.get("cache_write", ""), 0) or 0)
                        cr = int(r.get(src.get("cache_read", ""), 0) or 0)
                        usd += (cw * wx + cr * rx) * pi / 1e6
                else:
                    raw = (r.get(src["usd"]) or "").strip()
                    usd = float(raw) if raw else None
                if usd is not None and (usd != usd or usd < 0):
                    usd = None
            except (ValueError, KeyError, TypeError):
                usd = None
            yield when, usd


def _cost_scan(day=False):
    """장부를 한 번 훑어 (기간·저장소별 [확인된 usd, 확인된 건수, 모름 건수], 저장소별 비용 모름 요약)."""
    n = n_len(day)
    s = defaultdict(lambda: [0.0, 0, 0])
    gaps = {}

    def gap(repo, key, cnt=1):
        g = gaps.setdefault(repo, {"repo": repo, "unknown_records": 0, "undated_unknown": 0, "unreadable_ledgers": []})
        if key == "unreadable":
            return g
        g["unknown_records"] += cnt
        if key == "undated":
            g["undated_unknown"] += cnt
        return g

    for r in _REG_REPOS:
        if not r["read"]:
            continue
        for src in registry.cost_sources(r):
            if src["kind"] == "sqlite":
                known, unknown, ok = sqlite_ledger(ROOT / r["name"], src["branch"], src["path"])
                if not ok:
                    gap(r["name"], "unreadable")["unreadable_ledgers"].append(f"{src['branch']}:{src['path']}")
                for when, usd, cnt in known:
                    k = (when[:n], r["name"])
                    s[k][0] += usd
                    s[k][1] += cnt
                for when, cnt in unknown.items():
                    if when:
                        s[(when[:n], r["name"])][2] += cnt
                    gap(r["name"], None if when else "undated", cnt)
            else:
                for when, usd in csv_ledger(ROOT / r["name"] / src["path"], src):
                    if usd is None:
                        if when:
                            s[(when[:n], r["name"])][2] += 1
                        gap(r["name"], None if when else "undated")
                    elif when and usd:  # 예전처럼 0원 줄은 건수에 안 넣음 (모름과는 다름)
                        k = (when[:n], r["name"])
                        s[k][0] += usd
                        s[k][1] += 1
    return s, sorted(gaps.values(), key=lambda g: g["repo"])


def costs(day=False):
    """월·저장소별 (day=True 면 날·저장소별 — 대시보드 선 그래프용). 장부 목록은 명부 cost_ledger 칸.
    cost_usd·records = 비용이 확인된 줄만, unknown_records = 비용을 모르는 줄 수 (0원으로 더하지 않음)."""
    s, _ = _cost_scan(day)
    return [{("date" if day else "month"): m, "repo": repo, "cost_usd": round(v[0], 4), "records": v[1],
             "unknown_records": v[2]}
            for (m, repo), v in sorted(s.items()) if v[1] or v[2]]


def cost_unknown():
    """저장소별 비용 모름 요약: 모름 줄 수, 날짜도 없는 줄 수, 못 읽은 장부, 읽은 장부 커밋(SHA)."""
    LEDGER_READ.clear()
    gaps = _cost_scan()[1]
    read = {}
    for x in LEDGER_READ:
        read.setdefault(x["repo"], []).append(f"{x['branch']}:{x['path']}@{x['commit'][:12]}")
    by = {g["repo"]: g for g in gaps}
    for repo, refs in read.items():
        by.setdefault(repo, {"repo": repo, "unknown_records": 0, "undated_unknown": 0, "unreadable_ledgers": []})["read_ledgers"] = sorted(set(refs))
    return sorted(by.values(), key=lambda g: g["repo"])


def todos(prs, usage=None):
    """dashboard/todos.md 표 + Actions 사용량 경고 + 표에 없는 승인 대기 PR (날짜 없음)."""
    rows = []
    warn = actions_usage.todo(usage[0]) if usage else None
    if warn:
        rows.append(warn)
    for line in read(HQ / "dashboard" / "todos.md").splitlines():
        c = [x.strip() for x in line.strip().strip("|").split("|")]
        if len(c) != 4 or c[0] in ("날짜", "") or set(c[0]) <= set("-"):
            continue
        when, task, repo, ref = c
        rank = "0" if when == "지금" else ("9" if when == "날짜 없음" else "1" + when)
        rows.append({"when": when, "rank": rank, "task": task, "repo": repo,
                     "link": ref if ref.startswith("https://") else "", "ref": "" if ref.startswith("https://") else ref})
    today = datetime.now(KST).date()
    for t in registry.tokens(REG):  # 토큰 만료일 = 명부 (dashboard/tokens.md 표도 명부에서 만든 것)
        if not re.fullmatch(r"\d{4}-\d\d-\d\d", t["expires"]):
            continue
        left = (datetime.strptime(t["expires"], "%Y-%m-%d").date() - today).days
        if left > 30:
            continue
        when = t["expires"] if left >= 0 else "지금"
        state = f"만료 {left}일 전" if left > 0 else ("오늘 만료" if left == 0 else f"만료 {-left}일 지남")
        rows.append({"when": when, "rank": "0" if when == "지금" else "1" + when,
                     "task": f"{t['name']} ({t['secret_in']}) 토큰 새로 만들기 ({state}) → {t['secret_in']} Settings → Secrets → Actions 에서 같은 이름으로 값 바꾸고, Claude 에게 '토큰 만료일 <새 날짜>'",
                     "repo": t["secret_in"], "link": "", "ref": "registry/units.yaml"})
    for p in prs or []:
        tag = f"#{p['number']}"
        if p["waiting_approval"] and not any(r["repo"] == p["repo"] and tag in r["task"] + r["link"] for r in rows):
            rows.append({"when": "날짜 없음", "rank": "9", "task": f"{tag} 승인 여부: {p['title']}", "repo": p["repo"],
                         "link": p["url"], "ref": ""})
    return sorted(rows, key=lambda r: r["rank"])


def decisions(prs=None):
    """dashboard/decisions.csv (사이트 버튼·처리 기록, 한 줄씩 덧붙임) → PR 마다 마지막 줄. 처리 안 된 승인이 만료됐거나 PR 내용이 바뀌었으면
    상태를 만료·대상 바뀜으로 바꿔 보여 준다 (expiry.py — 화면에 버튼이 다시 나옴). prs 가 없으면 시간만 본다."""
    heads = {(p["repo"], int(p["number"])): p["head"] for p in (prs or []) if p.get("head")}
    out = []
    for (repo, num), (r, status, why) in expiry.effective_all(expiry.read(HQ / "dashboard" / "decisions.csv"), heads=heads).items():
        if r["decision"] == "취소":
            continue
        out.append({"id": f"{repo}~{num}", "repo": repo, "number": int(num), "decision": r["decision"], "at": r["at"],
                    "status": status, "note": why or r.get("note", "")})
    return out


def ledger_rows():
    """비공개 보관함 ledger.jsonl → (최근 줄, 사슬 상태). 보관함이 없으면 빈 목록 (화면에 '아직 없음')."""
    import ledger as ledger_q
    return ledger_q.view()


def orders_ready():
    """비공개 보관함(ai-hq-inbox)을 받아 왔는지. 없으면 사이트 지시 칸을 끈다."""
    import orders as orders_q
    return (orders_q.INBOX / "orders.jsonl").exists()


def orders():
    """보관함 orders.jsonl ('본사에 지시' 큐) → 지시마다 현재 상태. 끝난 지시는 24시간 뒤 화면에서 빠짐, 최대 30개."""
    import orders as orders_q
    return orders_q.visible(orders_q.current())[:30]


def alert_rows(data):
    """타임라인에 넣는 '지금 경보' — 이번에 자료를 모은 시각 기준 (기록 파일 없이 지금 상태에서 뽑음). 이름·상태만, 실패 로그 없음."""
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = [{"at": now, "kind": "경보", "repo": r["repo"], "text": f"신호등 {r['state']} — {r['note']}"}
            for r in data.get("runs", []) if r["state"] in ("빨강", "노랑", "막힘")]
    today = datetime.now(KST).date()
    decided = {(d["repo"], d["number"]) for d in data.get("decisions", [])}
    for p in data.get("prs", []):
        if (p["repo"], p["number"]) in decided:
            continue  # 이미 승인·보류 눌렀으면 경보 아님
        if p.get("waiting_approval") and not p.get("no_button") and p.get("opened"):
            age = (today - datetime.strptime(p["opened"], "%Y-%m-%d").date()).days
            if age >= 4:
                rows.append({"at": now, "kind": "경보", "repo": p["repo"], "text": f"승인 {age}일째 대기 — #{p['number']}"})
    for g in data.get("cost_unknown", []):  # 비용 모름은 0원이 아님 — 합계가 실제보다 작을 수 있음
        if not (g.get("unknown_records") or g.get("unreadable_ledgers")):
            continue
        rows.append({"at": now, "kind": "경보", "repo": g["repo"], "text": cost_unknown_text(g)})
    return rows


def cost_unknown_text(g):
    parts = []
    if g.get("unknown_records"):
        parts.append(f"비용 모름 {g['unknown_records']}건" + (f"(날짜도 없음 {g['undated_unknown']}건)" if g.get("undated_unknown") else ""))
    if g.get("unreadable_ledgers"):
        parts.append(f"못 읽은 장부 {len(g['unreadable_ledgers'])}개")
    return " · ".join(parts) + " — 비용 합계가 실제보다 작을 수 있음 (단가표·장부 확인)"


def project_status(data):
    """프로젝트별 최근 보고 (status.py 한 줄 보고). 한 줄이 없으면 자기 저장소 마지막 커밋을 '최근 활동' 으로 붙인다."""
    import status
    last = {r["repo"]: r["last_commit"] for r in data.get("repos", []) if r.get("last_commit")}
    names = {u["id"]: [r["name"] for r in u.get("repos") or []] for u in REG.get("units", [])}
    rows = status.rows(REG)
    for r in rows:
        dates = [last[n] for n in names.get(r["unit"], []) if n in last]
        r["last_commit"] = max(dates) if dates else ""
    return rows


def merged_prs():
    """최근 머지된 PR 30개 (활동 타임라인용). 못 읽으면 빈 목록."""
    try:
        out = subprocess.run(["gh", "api", "-X", "GET", "search/issues", "-f", f"q=is:pr is:merged user:{OWNER}", "-f", "sort=updated",
                              "-f", "per_page=30"], capture_output=True, text=True, timeout=60)
        items = json.loads(out.stdout)["items"]
    except Exception:
        return []
    return [{"repo": i["repository_url"].rsplit("/", 1)[-1], "number": i["number"], "title": i["title"], "url": i["html_url"],
             "at": i["closed_at"]} for i in items if i.get("closed_at")]


def token_rows():
    """토큰 만료일 목록 (명부 기반). 날짜를 못 읽으면 left=None."""
    today = datetime.now(KST).date()
    names = {u["id"]: u["name"] for u in REG.get("units", [])}
    rows = []
    for t in registry.tokens(REG):
        ok = re.fullmatch(r"\d{4}-\d\d-\d\d", t["expires"])
        left = (datetime.strptime(t["expires"], "%Y-%m-%d").date() - today).days if ok else None
        rows.append({"name": t["name"], "unit": names.get(t["unit"], t["unit"]), "secret_in": t["secret_in"],
                     "expires": t["expires"], "left": left})
    return sorted(rows, key=lambda r: (r["left"] is None, r["left"] if r["left"] is not None else 0))


def order_templates():
    """dashboard/지시템플릿.md 표 → 지시 칸 버튼 (이름 | 지시 문장)."""
    rows = []
    for line in read(HQ / "dashboard" / "지시템플릿.md").splitlines():
        c = [x.strip() for x in line.strip().strip("|").split("|")]
        if len(c) == 2 and c[0] not in ("버튼", "") and not set(c[0]) <= set("-"):
            rows.append({"label": c[0], "text": c[1]})
    return rows


def stage_rows():
    """단계·관문 명부(registry/stages.json) → 대시보드 자료 stages·gates. 못 읽으면 빈 목록(화면은 '미수집')."""
    try:
        d = json.loads((HQ / "registry" / "stages.json").read_text(encoding="utf-8"))
        stages = [{**s, "evidence": " ".join(s.get("evidence", [])), "verify": json.dumps(s.get("verify", {}), ensure_ascii=False),
                   "updated": d.get("updated", "")} for s in d["stages"]]
        return {"stages": stages, "gates": d["gates"]}
    except (OSError, ValueError, KeyError, TypeError) as e:
        print("단계 명부 읽기 실패:", type(e).__name__)
        return {"stages": [], "gates": []}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    proj = projects()
    listed = {x.strip().split("/")[-1] for p in proj for x in p["repo"].split(",") if "/" in x}
    prs = open_prs()
    ledger_events, ledger_chain = ledger_rows()
    usage = actions_usage.measure()  # GitHub Actions 이번 달 사용량 추정 (읽기만)
    data = {
        "projects": proj,
        "repos": repos(prs, listed),
        "costs": costs(),
        "costs_daily": costs(day=True),
        "cost_unknown": cost_unknown(),
        "prs": prs or [],
        "actions_usage": usage,
        "todos": todos(prs, usage),
        "decisions": decisions(prs),
        "orders": orders(),
        "ledger": ledger_events,
        "ledger_chain": ledger_chain,
        "roadmap": roadmap_md.rows(read(HQ / "roadmap.md")),
        "roadmap_dates": roadmap_md.dates(read(HQ / "roadmap.md")),
        "roadmap_metrics": roadmap_md.metrics(read(HQ / "roadmap.md")),
        "merged": merged_prs(),
        "tokens": token_rows(),
        "templates": order_templates(),
        **stage_rows(),
        "built": [{"built_kst": datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
                   "hq_commit": git("ai-hq", "rev-parse", "--short", "HEAD"),
                   "prs_known": prs is not None,
                   "orders_ready": orders_ready()}],
    }
    # 공개 저장소 점검 (leakcheck.py): 찾은 게 있으면 '내가 할 일' 맨 위에 올린다. 실패해도 게시는 계속
    try:
        import leakcheck
        data["leaks"] = leakcheck.scan()
        (HQ / "dashboard" / "공개점검.md").write_text(leakcheck.report(data["leaks"]), encoding="utf-8")
        data["todos"] = leakcheck.todo(data["leaks"]) + data["todos"]
    except Exception as e:
        data["todos"] = [{"when": "지금", "rank": "0", "task": f"공개 저장소 점검이 실패함 ({type(e).__name__}) — Claude 에게 '공개 점검 고쳐줘'",
                          "repo": "ai-hq", "link": "", "ref": "dashboard/leakcheck.py"}] + data["todos"]
    try:  # 시크릿 이전 점검 (envcheck.py): 시크릿 이름·워크플로만 읽는다. 실패해도 게시는 계속
        import envcheck
        data["envcheck"] = envcheck.scan()
        data["todos"] = envcheck.todo(data["envcheck"]) + data["todos"]
    except Exception as e:
        data["envcheck"] = []
        print("시크릿 이전 점검 실패:", type(e).__name__)
    try:  # 매매 부서 주간 성적표 (읽기만). 실패해도 게시는 계속
        import scorecard
        data["scorecard"] = [scorecard.build(REG)]
    except Exception as e:
        data["scorecard"] = []
        print("성적표 실패:", type(e).__name__)
    data["units"] = units(data)
    data["runs"] = actions_runs.collect(sorted(REPOS), {r["name"] for r in _REG_REPOS if r["visibility"] == "private"})
    data["alerts"] = alert_rows(data)
    try:  # 프로젝트별 한 줄 보고 (읽기만). 실패해도 게시는 계속
        data["project_status"] = project_status(data)
    except Exception as e:
        data["project_status"] = []
        print("한 줄 보고 실패:", type(e).__name__)
    unknown = [r["name"] for r in data["project_status"] if r["claude_project"] == registry.UNKNOWN]
    if unknown:
        data["todos"].append({"when": "날짜 없음", "rank": "9",
                              "task": f"담당 Claude 프로젝트 이름 채우기: {', '.join(unknown)} — Claude 에게 '<부서>는 <프로젝트 이름> 프로젝트'",
                              "repo": "ai-hq", "link": "", "ref": "registry/units.yaml"})
    from collections import Counter  # 공개 Actions 로그에는 개수만 (저장소 이름·내용 없음)
    print("신호등 개수:", dict(Counter(r["state"] for r in data["runs"])))
    if REG_ERRORS:
        data["todos"] = [{"when": "지금", "rank": "0", "task": f"조직 명부 오류 {len(REG_ERRORS)}건: {REG_ERRORS[0]} — Claude 에게 '명부 고쳐줘'",
                          "repo": "ai-hq", "link": "", "ref": "registry/units.yaml"}] + data["todos"]
    for name, rows in data.items():
        (OUT / f"{name}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"{name}.json: {len(rows)}줄")


if __name__ == "__main__":
    main()
