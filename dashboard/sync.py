"""로드맵 자동 연결: 각 저장소의 실제 상태를 읽어 roadmap.md 를 고친다. 다른 저장소는 읽기만 한다.

1. 문서 연결 — roadmap.md 의 `<!-- 자동 시작: <저장소> <경로> -->` ~ `<!-- 자동 끝 -->` 사이를
   그 저장소 로드맵 문서(옆 폴더에 받아 둔 것)에서 다시 만든다. 문서가 없으면 그대로 둔다.
   읽는 형식 2가지: 본사 형식(`### 번호. 이름` + `- [x]`/`- [~]`/`- [ ]` 항목 — momentum-bot·oci-auto-retry·chart-ai·earnings-ai·swing-lab),
   표 형식(`### A. 이름 — 3/5` 아래 표, 첫 칸 상태 ✅🔵⚪🟡⛔, `## 중기`·`## 장기` 표 — ai-securities).
2. PR 연결 — 항목 끝의 `@저장소#번호` 표시를 GitHub 상태로 맞춘다 (모든 저장소).
   전부 머지됨 → [x] · 하나라도 열림 → [~] ('(너)' 결정 항목은 그대로) · 머지 없이 닫힘 → 그대로 두고 알림. gh 가 없으면 건너뜀.

실행: python dashboard/sync.py   (ai-hq 폴더에서. 끝에 roadmap.py 의 진행률 다시 쓰기까지 함)
"""
import json
import re
import subprocess
from pathlib import Path

import roadmap as roadmap_md

HQ = Path(__file__).resolve().parent.parent
ROOT = HQ.parent
OWNER = "lsyzxc123-tech"
AUTO = re.compile(r"<!-- 자동 시작: (\S+) (\S+) -->\n.*?<!-- 자동 끝 -->", re.S)
TAG = re.compile(r"@([\w.-]+)#(\d+)")
MARK = {"✅": "x", "🔵": "~", "⚪": " ", "🟡": " ", "⛔": " "}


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


def from_doc(text, first):
    """저장소 로드맵 문서 → 본사 형식 단계 글. 단계 번호는 first 부터."""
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


def link_docs(text, log):
    """자동 구간을 위에서부터 차례로 다시 만든다. 단계 번호는 같은 프로젝트에서 앞에 이미 만든 구간 다음부터 이어 매긴다."""
    out, pos = "", 0
    for m in AUTO.finditer(text):
        out += text[pos:m.start()]
        pos = m.end()
        repo, path = m.group(1), m.group(2)
        src = ROOT / repo / path
        if not src.exists():
            log.append(f"문서 연결 건너뜀: {repo}/{path} 없음")
            out += m.group(0)
            continue
        first = max([int(x) for x in re.findall(r"^### (\d+)\.", out[out.rfind("\n## "):], re.M)] or [0]) + 1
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


def main():
    log = []
    old = roadmap_md.PATH.read_text(encoding="utf-8")
    new = roadmap_md.rewrite(link_prs(link_docs(old, log), log))
    roadmap_md.PATH.write_text(new, encoding="utf-8")
    print("\n".join(log) or "연결할 것 없음")
    print("바뀜" if new != old else "그대로")


if __name__ == "__main__":
    main()
