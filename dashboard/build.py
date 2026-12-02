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

import roadmap as roadmap_md
import usage as actions_usage

HQ = Path(__file__).resolve().parent.parent
ROOT = HQ.parent
OUT = HQ / "dashboard" / "data"
OWNER = "lsyzxc123-tech"
KST = timezone(timedelta(hours=9))

# 1M 토큰당 USD. 값은 저장소 기록에서 맞춘 것:
# haiku = chart-ai api_usage.csv 행(76247 in / 32981 out → $0.0241), ai-securities 배치가(0.05/0.25)의 2배
# sonnet = chart-ai review 행(10651 in / 1277 out → $0.0341)
PRICE = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2.0, 10.0)}

# 저장소 → (본사 명단의 프로젝트, 한 줄 역할). 명단(projects.md)에 저장소가 없으면 in_list=False 로 표시.
REPOS = {
    "ai-hq": ("AI 본사", "공통 규칙·프로젝트 명단"),
    "ai-securities": ("AI 증권사", "섀도 매매 본부 (게이트·장부·부서 점수)"),
    "ai-securities-engine": ("AI 증권사", "실행 저장소 — 코드·자동 실행만 (공개), 핵심은 ai-securities"),
    "ai-securities-dashboard": ("AI 증권사", "증권사 대시보드 게시용"),
    "chart-ai": ("AI 증권사", "차트 분석 AI 부서 (핵심 — 비공개)"),
    "chart-ai-engine": ("AI 증권사", "실행 저장소 — 코드·자동 실행만 (공개), 핵심은 chart-ai"),
    "earnings-ai": ("AI 증권사", "실적 발표문 채점 AI 부서 (핵심 — 비공개)"),
    "earnings-ai-engine": ("AI 증권사", "실행 저장소 — 코드·자동 실행만 (공개), 핵심은 earnings-ai"),
    "swing-lab": ("AI 증권사", "RSI(2) 스크리너·백테스트 부서 (핵심 — 비공개)"),
    "swing-lab-engine": ("AI 증권사", "실행 저장소 — 코드·자동 실행만 (공개), 핵심은 swing-lab"),
    "momentum-bot": ("모멘텀 봇", "모멘텀 봇 (v1 종료, v2 설계)"),
    "oci-auto-retry": ("OCI 무료 서버 확보", "OCI 무료 서버 자동 확보"),
    "price-tag-atlas": ("Price Tag Atlas (유튜브)", "유튜브 영상 제작·게시 파이프라인"),
    "price-tag-atlas-pipeline": ("Price Tag Atlas (유튜브)", "실행 저장소 — 코드·자동 실행만 (공개), 운영 자료는 price-tag-atlas"),
    "price-tag-atlas-site": ("Price Tag Atlas (유튜브)", "채널 홈·개인정보 처리방침 페이지 (공개)"),
    "bid-brief": ("공고브리프", "베타 신청 페이지 (공개)"),
}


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
             "waiting_approval": "승인" in i["title"], "draft": bool(i.get("draft")),
             **dict(zip(("note", "no_button"), notes.get((i["repository_url"].rsplit("/", 1)[-1], str(i["number"])), ("", False))))}
            for i in items]


def pr_notes():
    """dashboard/pr_notes.md 표 → {(저장소, PR 번호): ('승인하면 …' 한 줄, 버튼 숨김 여부)}."""
    out = {}
    for line in read(HQ / "dashboard" / "pr_notes.md").splitlines():
        c = [x.strip() for x in line.strip().strip("|").split("|")]
        if len(c) == 4 and c[1].isdigit():
            out[(c[0], c[1])] = (c[2], c[3] == "숨김")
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
        stopped = repo == "momentum-bot"
        state = "중단" if stopped else ("조용함" if quiet is not None and quiet > 7 else "움직임")
        rows.append({
            "repo": repo, "project": project, "role": role, "state": state, "last_commit": last,
            "days_quiet": quiet, "headline": head, "next": nxt,
            "open_prs": None if prs is None else sum(p["repo"] == repo for p in prs),
            "in_list": repo in listed,
            "hq_header": "ai-hq" in read(ROOT / repo / "CLAUDE.md") if repo != "ai-hq" else True,
        })
    return rows


# ---------- 기록된 AI 비용 (월·저장소별) ----------
def costs():
    s = defaultdict(lambda: [0.0, 0])

    def add(repo, when, usd):
        if when and usd:
            k = (when[:7], repo)
            s[k][0] += usd
            s[k][1] += 1

    for r in csv.DictReader(open(ROOT / "chart-ai/results/api_usage.csv", encoding="utf-8")) \
            if (ROOT / "chart-ai/results/api_usage.csv").exists() else []:
        add("chart-ai", r["date"], float(r["cost_usd"] or 0))
    for f in ["journal", "backfill_scores", "midcap_scores"]:
        p = ROOT / f"earnings-ai/data/{f}.csv"
        for r in csv.DictReader(open(p, encoding="utf-8")) if p.exists() else []:
            try:
                add("earnings-ai", r["scored_kst"], float(r["cost_usd"] or 0))
            except ValueError:
                pass
    p = ROOT / "ai-securities/ledger/api_usage.csv"
    for r in csv.DictReader(open(p, encoding="utf-8")) if p.exists() else []:
        pi, po = PRICE.get(r["model"], (0, 0))
        add("ai-securities", r["timestamp_utc"], int(r["input_tokens"]) * pi / 1e6 + int(r["output_tokens"]) * po / 1e6)
    p = ROOT / "ai-securities/ledger/autoloop_cost.csv"
    for r in csv.DictReader(open(p, encoding="utf-8")) if p.exists() else []:
        add("ai-securities", r["timestamp_utc"], float(r["cost_usd"] or 0))
    return [{"month": m, "repo": repo, "cost_usd": round(v[0], 4), "records": v[1]}
            for (m, repo), v in sorted(s.items())]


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
    for line in read(HQ / "dashboard" / "tokens.md").splitlines():
        c = [x.strip() for x in line.strip().strip("|").split("|")]
        if len(c) != 4 or not re.fullmatch(r"\d{4}-\d\d-\d\d", c[2]):
            continue
        left = (datetime.strptime(c[2], "%Y-%m-%d").date() - today).days
        if left > 14:
            continue
        when = c[2] if left >= 0 else "지금"
        state = f"만료 {left}일 전" if left > 0 else ("오늘 만료" if left == 0 else f"만료 {-left}일 지남")
        rows.append({"when": when, "rank": "0" if when == "지금" else "1" + when,
                     "task": f"{c[0]} 토큰 새로 만들기 ({state}) → {c[3]}", "repo": "ai-hq", "link": "",
                     "ref": "dashboard/tokens.md"})
    for p in prs or []:
        tag = f"#{p['number']}"
        if p["waiting_approval"] and not any(r["repo"] == p["repo"] and tag in r["task"] + r["link"] for r in rows):
            rows.append({"when": "날짜 없음", "rank": "9", "task": f"{tag} 승인 여부: {p['title']}", "repo": p["repo"],
                         "link": p["url"], "ref": ""})
    return sorted(rows, key=lambda r: r["rank"])


def decisions():
    """dashboard/decisions.csv (사이트 버튼·처리 기록, 한 줄씩 덧붙임) → PR 마다 마지막 줄."""
    p = HQ / "dashboard" / "decisions.csv"
    last = {}
    for r in csv.DictReader(open(p, encoding="utf-8")) if p.exists() else []:
        last[f"{r['repo']}~{r['number']}"] = r
    return [{"id": k, "repo": r["repo"], "number": int(r["number"]), "decision": r["decision"], "at": r["at"],
             "status": r["status"], "note": r.get("note", "")} for k, r in last.items() if r["decision"] != "취소"]


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    proj = projects()
    listed = {x.strip().split("/")[-1] for p in proj for x in p["repo"].split(",") if "/" in x}
    prs = open_prs()
    usage = actions_usage.measure()  # GitHub Actions 이번 달 사용량 추정 (읽기만)
    data = {
        "projects": proj,
        "repos": repos(prs, listed),
        "costs": costs(),
        "prs": prs or [],
        "actions_usage": usage,
        "todos": todos(prs, usage),
        "decisions": decisions(),
        "roadmap": roadmap_md.rows(read(HQ / "roadmap.md")),
        "roadmap_dates": roadmap_md.dates(read(HQ / "roadmap.md")),
        "roadmap_metrics": roadmap_md.metrics(read(HQ / "roadmap.md")),
        "built": [{"built_kst": datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
                   "hq_commit": git("ai-hq", "rev-parse", "--short", "HEAD"),
                   "prs_known": prs is not None}],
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
    for name, rows in data.items():
        (OUT / f"{name}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"{name}.json: {len(rows)}줄")


if __name__ == "__main__":
    main()
