"""로드맵 자동 연결: 각 저장소의 실제 상태를 읽어 roadmap.md 를 고친다. 다른 저장소는 읽기만 한다.

1. 문서 연결 — roadmap.md 의 `<!-- 자동 시작: <저장소> <경로> -->` ~ `<!-- 자동 끝 -->` 사이를
   그 저장소 로드맵 문서(옆 폴더에 받아 둔 것)에서 다시 만든다. 문서가 없으면 그대로 둔다.
   읽는 형식 3가지: 본사 형식(`### 번호. 이름` + `- [x]`/`- [~]`/`- [ ]` 항목 — momentum-bot·oci-auto-retry·chart-ai·earnings-ai·swing-lab),
   표 형식(`### A. 이름 — 3/5` 아래 표, 첫 칸 상태 ✅🔵⚪🟡⛔, `## 중기`·`## 장기` 표 — ai-securities),
   단계 문서 형식(`## 현재 위치` 의 `번호 이름 막대 NN%` 줄 + `### 번호. 이름` 아래 들여 쓴 `- [x]`/`- [ ]` — price-tag-atlas `docs/ROADMAP.md`).
   경로 자리에 `PR` 이라고 쓰면 (`<!-- 자동 시작: <저장소> PR -->`) 문서 대신 그 저장소의 PR 목록으로 단계 하나를 만든다
   (열림 → 진행 중, 머지 → 완료, 머지 없이 닫힘 → 뺌). 로드맵 문서를 둘 수 없는 공개 실행 저장소용 — ai-securities-engine·chart-ai-engine·earnings-ai-engine·swing-lab-engine·price-tag-atlas-pipeline.
   GitHub 을 못 읽으면 그대로 둔다.
3. 일정 정리 — `## 일정` 표에서 `@저장소#번호` 의 PR 이 끝난 줄은 `## 일정 이력` 으로 옮긴다 (지우지 않음). 날짜가 지난 줄은 그대로 두고 화면에 `기한 초과` 로 보이게 하고 알림만 (날짜가 지났다고 완료로 보지 않음) (prune_dates).
2. PR 연결 — 항목 끝의 `@저장소#번호` 표시를 GitHub 상태로 맞춘다 (모든 저장소).
   전부 머지됨 → [x] · 하나라도 열림 → [~] ('(너)' 결정 항목은 그대로) · 머지 없이 닫힘 → 그대로 두고 알림. gh 가 없으면 건너뜀.

4. 하위 요약 — `<!-- 하위 시작: 프로젝트 이름 -->` ~ `<!-- 하위 끝 -->` 사이를 그 프로젝트의 단계 목록(항목 하나 = 단계 하나)으로 만든다 (link_rollup).

0. 명부 연결 — 명부(registry/units.yaml)에서 로드맵을 읽는 저장소(roadmap: 경로 또는 PR)인데 roadmap.md 에 자동 구간이 없으면
   그 부서의 `## 로드맵 칸`(roadmap_section) 끝에 자동 구간을 새로 넣는다. 칸이 없으면 `## 일정` 앞에 새 칸을 만든다.
   → 새 부서·저장소는 명부에 한 항목만 넣으면 로드맵이 따라온다. 명부에 없는 자동 구간은 알림만 한다.

실행: python dashboard/sync.py   (ai-hq 폴더에서. 끝에 roadmap.py 의 진행률 다시 쓰기까지 함)
"""
import difflib
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import registry
import roadmap as roadmap_md

HQ = Path(__file__).resolve().parent.parent
ROOT = HQ.parent
OWNER = "lsyzxc123-tech"
AUTO = re.compile(r"<!-- 자동 시작: (\S+) (\S+) -->\n.*?<!-- 자동 끝 -->", re.S)
ROLLUP = re.compile(r"<!-- 하위 시작: (.+?) -->\n.*?<!-- 하위 끝 -->", re.S)
TAG = re.compile(r"@([\w.-]+)#(\d+)")
MARK = {"✅": "x", "🔵": "~", "⚪": " ", "🟡": " ", "⛔": " "}
PR_KEEP = 10  # PR 단계에 남기는 머지된 PR 수 (최근 것부터). 열린 PR 은 전부 보인다


def clean(s):
    s = re.sub(r"~~(.*?)~~", r"\1", s)
    return re.sub(r"\s+", " ", s.replace("**", "").replace("`", "")).strip()


def table_rows(lines):
    """표 줄 → (머리 칸 이름, 줄마다 칸 목록)."""
    rows = [[c.strip() for c in l.strip().strip("|").split("|")] for l in lines if l.startswith("|")]
    rows = [r for r in rows if not set("".join(r)) <= set("-: ")]
    return (rows[0], rows[1:]) if rows else ([], [])


def items_of(lines):
    """표 한 개 → [(표시, 항목 글)]. 상태 칸의 그림으로 완료·진행 중·남음을 정하고 🟡 는 사용자 결정 '(너)'."""
    head, rows = table_rows(lines)
    col = lambda *names: next((i for i, h in enumerate(head) if h in names), None)
    st, what, when = col("상태"), col("항목", "단계"), col("목표일", "시점")
    out = []
    for r in rows:
        if st is None or what is None or len(r) <= max(st, what):
            continue
        sym = next((k for k in MARK if k in r[st]), None)
        if sym is None:
            continue
        text = clean(r[what])
        if when is not None and len(r) > when and r[when] and r[when] != "—":
            text += f" ({clean(r[when])})"
        extra = clean(r[st].replace(sym, ""))
        if extra:
            text += f" — {extra}"
        if sym == "🟡" and "(너)" not in text:
            text += " (너)"
        out.append((MARK[sym], text))
    return out


def from_hq_doc(text, first):
    """본사 형식(### 번호. 이름 + - [x]/[~]/[ ] 항목)으로 쓴 저장소 문서 → 단계 번호만 first 부터 다시 매겨 그대로 옮김."""
    out, n, on = [], first, False
    for line in text.splitlines():
        m = re.match(r"### \d+\.\s*(.+)", line)
        if m:
            if on:
                out.append("")
            out.append(f"### {n}. {m.group(1).strip()}")
            n, on = n + 1, True
        elif line.startswith("#"):
            on = False
        elif on and (re.match(r"- \[[ xX~]\] ", line) or line.startswith(("> 메모:", "> 여기:"))):
            out.append(line.rstrip())
    return "\n".join(out).rstrip()


def cut(s, n=110):
    return s if len(s) <= n else s[:n].rstrip() + "…"


def from_stage_doc(text):
    """단계 문서 형식(price-tag-atlas docs/ROADMAP.md) → 본사 형식. 단계 번호·이름은 원본 그대로 (0단계부터).
    항목은 단계 아래의 체크 줄. 체크 줄이 없는 단계는 원본 표시(100% → 완료, 0% → 남음, 그 사이 → 진행 중)로 한 줄을 만든다.
    줄 그은(~~) 항목은 다른 것으로 대체된 일이라 뺀다. 원본이 손으로 적은 % 는 메모에 남긴다 (본사 % 는 항목 수라 다를 수 있음)."""
    top = {}
    for m in re.finditer(r"^(\d+)\s+(.+?)\s+[█░]+\s+(\d+)%[ \t]*(.*)$", text, re.M):
        rest = m.group(4)
        top[int(m.group(1))] = {"name": m.group(2).strip(), "pct": int(m.group(3)), "here": "◀" in rest,
                                "note": clean(rest.replace("◀", "").replace("✔", ""))}
    stages, cur = [], None
    for line in text.splitlines():
        m = re.match(r"### (\d+)\.\s*(.+)", line)
        if m:
            cur = {"n": int(m.group(1)), "name": clean(m.group(2)), "items": [], "goal": ""}
            stages.append(cur)
        elif line.startswith("#") or line.startswith("---"):
            cur = None
        elif cur is not None:
            i = re.match(r"\s*- \[([ xX~])\] (.+)", line)
            if i and not i.group(2).startswith("~~"):
                cur["items"].append((i.group(1).lower(), cut(clean(i.group(2)))))
            elif line.startswith("- 산출물:") and not cur["goal"]:
                cur["goal"] = cut(clean(line.split(":", 1)[1]))
    out = []
    for st in stages:
        t = top.get(st["n"], {})
        out.append(f"### {st['n']}. {t.get('name') or st['name']}")
        if t.get("here"):
            out.append("> 여기: 원본 문서가 '진행 중'으로 표시")
        if t:
            out.append(cut(f"> 메모: 원본 문서 표시 {t['pct']}%" + (f" · {t['note']}" if t["note"] else ""), 170))
        items = st["items"]
        if not items:
            mark = "x" if t.get("pct") == 100 else ("~" if t.get("pct") else " ")
            items = [(mark, st["goal"] or st["name"])]
        out += [f"- [{s}] {x}" for s, x in items]
        out.append("")
    return "\n".join(out).rstrip()


def from_doc(text, first):
    """저장소 로드맵 문서 → 본사 형식 단계 글. 단계 번호는 first 부터."""
    if re.search(r"^## 현재 위치", text, re.M):
        return from_stage_doc(text)
    if re.search(r"^### \d+\.", text, re.M) and not re.search(r"^### [A-Z]\. ", text, re.M):
        return from_hq_doc(text, first)
    blocks, cur = [], None
    for line in text.splitlines():
        m = re.match(r"### ([A-Z])\. (.+?)(?: — .*)?$", line)
        m2 = re.match(r"## (중기|장기)[^\n]*", line)
        if m:
            cur = {"name": clean(m.group(2)), "here": "지금 여기" in line, "lines": [], "notes": []}
            blocks.append(cur)
        elif m2:
            cur = {"name": clean(line[3:]), "here": False, "lines": [], "notes": []}
            blocks.append(cur)
        elif line.startswith("## "):
            cur = None
        elif cur is not None:
            if line.startswith("|"):
                cur["lines"].append(line)
            elif line.startswith("- ") and not cur["notes"]:
                cur["notes"].append(clean(line[2:]))
    out, n = [], first
    for b in blocks:
        items = items_of(b["lines"])
        if not items:
            continue
        out.append(f"### {n}. {b['name']}")
        if b["here"]:
            out.append("> 여기: 원본 문서가 '지금 여기'로 표시")
        if b["notes"]:
            out.append(f"> 메모: {b['notes'][0]}")
        out += [f"- [{s}] {t}" for s, t in items]
        out.append("")
        n += 1
    return "\n".join(out).rstrip()


PR_PAGE_CAP = 5  # PR 목록 쪽 수 상한(쪽당 100). 넘으면 '일부만 읽음' 으로 표시


def _pulls(repo, state):
    """공개 저장소 PR 목록을 쪽 넘겨 읽는다 (생성 최신순). → (목록, 끝까지 읽음 여부) 또는 못 읽으면 None."""
    prs = []
    for page in range(1, PR_PAGE_CAP + 1):
        try:
            out = subprocess.run(["gh", "api", "-X", "GET", f"repos/{OWNER}/{repo}/pulls", "-f", f"state={state}",
                                  "-f", "sort=created", "-f", "direction=desc", "-f", "per_page=100", "-f", f"page={page}"],
                                 capture_output=True, text=True, timeout=60)
            got = json.loads(out.stdout)
            if out.returncode != 0 or not isinstance(got, list):
                return None
        except Exception:
            return None
        prs += [p for p in got if isinstance(p, dict)]
        if len(got) < 100:
            return prs, True
    return prs, False


def from_prs(repo, first):
    """공개 실행 저장소의 PR 목록 → 본사 형식 단계 1개. 못 읽으면 None.
    항목 끝에 `@저장소#번호` 를 붙여 두므로 뒤의 PR 연결(link_prs)과도 맞는다. 제목은 그 저장소에 이미 공개된 글이다.
    열린 PR 과 닫힌 PR 을 따로 읽어, 오래 열려 있는 PR 이 100개 너머로 밀려도 빠지지 않는다 (12-15 GPT 점검 3번)."""
    o, c = _pulls(repo, "open"), _pulls(repo, "closed")
    if o is None or c is None:
        return None
    prs, complete = o[0] + c[0], o[1] and c[1]
    opened = [p for p in prs if p.get("state") == "open"]
    merged = sorted((p for p in prs if p.get("merged_at")), key=lambda p: p["merged_at"], reverse=True)
    lines = [f"### {first}. 실행 저장소 PR ({repo}, 공개)",
             f"> 메모: 이 저장소의 PR 목록을 자동으로 읽음 (열림 → 진행 중, 머지 → 완료). 머지된 것은 최근 {PR_KEEP}개만 남김"
             + ((f" (전체 {len(merged)}개)" if complete else f" (읽은 {len(prs)}개 중 {len(merged)}개, 더 오래된 PR 은 못 읽음)") if len(merged) > PR_KEEP or not complete else "")]
    title = lambda p: cut(clean(p.get("title") or "").replace("@", "＠"), 90)
    lines += [f"- [~] PR #{p['number']} {title(p)}{' (초안)' if p.get('draft') else ''} @{repo}#{p['number']}" for p in opened]
    lines += [f"- [x] PR #{p['number']} {title(p)} ({p['merged_at'][5:10]} 머지) @{repo}#{p['number']}" for p in merged[:PR_KEEP]]
    if not opened and not merged:
        lines.append("- [ ] 아직 PR 없음")
    return "\n".join(lines)


def link_docs(text, log):
    """자동 구간을 위에서부터 차례로 다시 만든다. 단계 번호는 같은 프로젝트에서 앞에 이미 만든 구간 다음부터 이어 매긴다."""
    out, pos = "", 0
    for m in AUTO.finditer(text):
        out += text[pos:m.start()]
        pos = m.end()
        repo, path = m.group(1), m.group(2)
        first = max([int(x) for x in re.findall(r"^### (\d+)\.", out[out.rfind("\n## "):], re.M)] or [0]) + 1
        if path == "PR":
            body = from_prs(repo, first)
            if body is None:
                log.append(f"PR 목록 건너뜀: {repo} 못 읽음")
                out += m.group(0)
            else:
                log.append(f"PR 목록: {repo} → 항목 {body.count('- [')}개")
                out += f"<!-- 자동 시작: {repo} PR -->\n{body}\n<!-- 자동 끝 -->"
            continue
        src = ROOT / repo / path
        if not src.exists():
            log.append(f"문서 연결 건너뜀: {repo}/{path} 없음")
            out += m.group(0)
            continue
        body = from_doc(src.read_text(encoding="utf-8"), first)
        log.append(f"문서 연결: {repo}/{path} → 단계 {body.count('### ')}개")
        out += f"<!-- 자동 시작: {repo} {path} -->\n{body}\n<!-- 자동 끝 -->"
    return out + text[pos:]


def pr_state(repo, num, cache):
    key = (repo, num)
    if key not in cache:
        try:
            out = subprocess.run(["gh", "api", f"repos/{OWNER}/{repo}/pulls/{num}"], capture_output=True, text=True, timeout=30)
            d = json.loads(out.stdout)
            cache[key] = "merged" if d.get("merged_at") else d.get("state")  # open / closed / None
        except Exception:
            cache[key] = None
    return cache[key]


def link_prs(text, log):
    cache, out = {}, []
    for line in text.splitlines():
        m = re.match(r"- \[([ xX~])\] (.+)", line)
        tags = TAG.findall(line) if m else []
        if tags:
            states = [pr_state(r, n, cache) for r, n in tags]
            new = m.group(1)
            if all(s == "merged" for s in states):
                new = "x"
            elif "open" in states and m.group(1) == " " and "(너)" not in line:  # 사용자 결정 항목은 진행 중으로 올리지 않음
                new = "~"
            elif "closed" in states and m.group(1) != "x":
                log.append(f"확인 필요 (머지 없이 닫힘): {m.group(2)}")
            if new != m.group(1):
                log.append(f"PR 연결: [{m.group(1)}] → [{new}] {m.group(2)}")
                line = f"- [{new}] {m.group(2)}"
        out.append(line)
    return "\n".join(out) + "\n"

last_date = roadmap_md.last_date  # 일정 날짜 읽기는 roadmap.py 한 곳 (시험이 sync.last_date 로도 부름)


def to_history(text, rows):
    """끝난 일정 줄을 '## 일정 이력' 표 끝에 옮겨 적는다 (없으면 '## 지표' 앞에 새로 만듦). 지우지 않고 근거와 함께 남긴다."""
    if not rows:
        return text
    lines = text.split("\n")
    head = next((i for i, l in enumerate(lines) if l.strip() == f"## {roadmap_md.HISTORY}"), None)
    new = ["| " + " | ".join(x.replace("|", "/") for x in r) + " |" for r in rows]
    if head is None:
        at = next((i for i, l in enumerate(lines) if l.strip() == f"## {roadmap_md.METRICS}"), len(lines))
        lines[at:at] = [f"## {roadmap_md.HISTORY}", "끝나거나 접은 일정을 지우지 않고 옮겨 둔 기록. 상태는 완료(근거 있음) · 닫힘(머지 없이 닫힘) · 보류.", "",
                        "| 날짜 | 프로젝트 | 일 | 상태 | 근거 |", "|---|---|---|---|---|"] + new + [""]
    else:
        end = next((i for i in range(head + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
        while end > head + 1 and not lines[end - 1].strip():
            end -= 1
        lines[end:end] = new
    return "\n".join(lines)


def prune_dates(text, log, today=None):
    """'## 일정' 표 자동 정리.
    ① 줄 끝 `@저장소#번호` 의 PR 이 열려 있지 않으면(머지·닫힘) 줄을 '## 일정 이력' 으로 옮긴다 (머지 = 완료 근거, 닫힘 = 머지 없이 닫힘).
    ② 날짜가 지난 줄은 지우지 않는다. 날짜가 지났다고 끝난 게 아니다 — 화면에는 `기한 초과` 로 보이고 알림만 낸다 (끝났다는 근거를 아는 쪽이 완료·보류로 옮김).
    GitHub 을 못 읽으면(상태 None) 그 줄은 그대로 둔다."""
    today = today or datetime.now(timezone(timedelta(hours=9))).date()
    cache, out, on, moved = {}, [], False, []
    for line in text.splitlines():
        if line.startswith("## "):
            on = line[3:].strip() == roadmap_md.DATES
        if on and line.startswith("|"):
            c = [x.strip() for x in line.strip().strip("|").split("|")]
            if len(c) >= 4 and c[0] not in ("날짜", "") and not set("".join(c)) <= set("-: "):
                tags = TAG.findall(line)
                states = [pr_state(r, n, cache) for r, n in tags]
                d = last_date(c[0], today)
                if states and all(st in ("merged", "closed") for st in states):
                    log.append(f"일정 이력으로 옮김 (PR 끝남): {c[1]} {c[2][:50]}")
                    ok = all(st == "merged" for st in states)
                    moved.append([c[0], c[1], TAG.sub("", c[2]).strip(), "완료" if ok else "닫힘", ("PR 머지 " if ok else "PR 머지 없이 닫힘 ") + " ".join(f"{r}#{n}" for r, n in tags)])
                    continue
                if d and d < today and not (len(c) > 4 and c[4] in ("완료", "보류")):
                    log.append(f"기한 초과 (끝났는지 확인 필요, 줄은 그대로 둠): {c[0]} {c[1]} {c[2][:50]} [{c[3]}]")
        out.append(line)
    return to_history("\n".join(out) + "\n", moved)


def ensure_sections(text, reg, log):
    """명부에서 로드맵을 읽는 저장소마다 자동 구간이 있게 한다 (없으면 넣음). 다른 줄은 건드리지 않는다."""
    have = {(m.group(1), m.group(2)) for m in AUTO.finditer(text)}
    want = registry.roadmap_links(reg)
    for sec, repo, path in want:
        if (repo, path) in have:
            continue
        if any(r == repo for r, _ in have):
            log.append(f"명부와 다름: {repo} 자동 구간의 경로가 명부({path})와 다름 — 그대로 둠")
            continue
        lines = text.split("\n")
        head = next((i for i, l in enumerate(lines) if l.strip() == f"## {sec}"), None)
        end = len(lines) if head is None else next((i for i in range(head + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
        nums = [] if head is None else [int(m.group(1)) for l in lines[head + 1:end] for m in [re.match(r"### (\d+)\.", l)] if m]
        block = (f"<!-- 자동 시작: {repo} {path} -->\n### {max(nums or [0]) + 1}. {repo} (명부에서 자동 추가 — 다음 연결 때 채워짐)\n"
                 f"- [ ] 아직 못 읽음\n<!-- 자동 끝 -->\n")
        if head is None:  # 칸이 없음 → '## 일정' 앞에 새 칸
            unit = next((u for u in registry.units(reg) if registry.section(reg, u["id"]) == sec), {})
            new = [f"## {sec}", f"- 저장소: {repo}", f"- 목표: {unit.get('role', '')}", "- 고비: ",
                   "- 출처: 명부(registry/units.yaml)에서 자동으로 만든 칸", ""] + block.split("\n")
            at = next((i for i, l in enumerate(lines) if l.strip() == "## 일정"), len(lines))
            lines[at:at] = new
            log.append(f"명부 연결: '{sec}' 칸 새로 만들고 {repo} {path} 넣음")
        else:
            while end > head + 1 and not lines[end - 1].strip():
                end -= 1
            lines[end:end] = [""] + block.rstrip("\n").split("\n")
            log.append(f"명부 연결: '{sec}' 칸에 {repo} {path} 넣음")
        text = "\n".join(lines)
        have.add((repo, path))
    known = {(r, p) for _, r, p in want}
    for repo, path in sorted(have - known):
        log.append(f"명부에 없는 자동 구간: {repo} {path} (명부에 넣거나 roadmap.md 에서 빼기)")
    return text


def link_rollup(text, log):
    """`<!-- 하위 시작: 프로젝트 이름 -->` ~ `<!-- 하위 끝 -->` 사이를 그 프로젝트의 단계 목록으로 다시 만든다 (단계 하나 = 항목 하나).
    완료 100% → [x] · 진행 중 → [~] · 대기 → [ ]. 단계 이름·수는 로드맵 글에서 읽음. 없는 프로젝트면 그대로 둠."""
    projects = {p["name"]: p for p in roadmap_md.parse(text.replace("`", ""))}
    mark = {"완료": "x", "진행 중": "~"}

    def fill(m):
        p = projects.get(m.group(1).strip())
        if not p or not p["phases"]:
            log.append(f"하위 요약 건너뜀: {m.group(1)} 없음")
            return m.group(0)
        body = "\n".join(f"- [{mark.get(ph['status'], ' ')}] {ph['name']}" for ph in p["phases"])
        log.append(f"하위 요약: {p['name']} → 항목 {len(p['phases'])}개")
        return f"<!-- 하위 시작: {m.group(1)} -->\n{body}\n<!-- 하위 끝 -->"
    return ROLLUP.sub(fill, text)


def main():
    check = "--check" in sys.argv[1:]
    log = []
    old = roadmap_md.PATH.read_text(encoding="utf-8")
    try:
        reg = registry.load()
        err, _ = registry.validate(reg)
        text = old if err else ensure_sections(old, reg, log)
        if err:
            log.append(f"명부 오류 {len(err)}건 — 명부 연결 건너뜀 (python dashboard/registry.py check)")
    except Exception as e:
        text = old
        log.append(f"명부를 못 읽어 명부 연결 건너뜀 ({type(e).__name__})")
    new = roadmap_md.rewrite(link_rollup(prune_dates(link_prs(link_docs(text, log), log), log), log))
    if check:  # 쓰지 않고 main 의 roadmap.md 가 자동 연결 결과와 얼마나 다른지만 본다 (게시 때 sync 결과는 커밋되지 않아 낡아지기 쉬움)
        diff = sum(1 for l in difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=0) if l[:1] in "+-" and l[:3] not in ("+++", "---"))
        print("\n".join(log) or "연결할 것 없음")
        print(f"커밋된 roadmap.md 와 자동 연결 결과가 다른 줄 약 {diff}개 (쓰지 않음)" if diff else "커밋된 roadmap.md 가 자동 연결 결과와 같음")
        return
    roadmap_md.PATH.write_text(new, encoding="utf-8")
    print("\n".join(log) or "연결할 것 없음")
    print("바뀜" if new != old else "그대로")


if __name__ == "__main__":
    main()
