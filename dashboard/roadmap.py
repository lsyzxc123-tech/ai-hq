"""전체 개발 로드맵 (roadmap.md) 읽기·정리.

roadmap.md 의 항목(- [x] 완료 / - [~] 진행 중 / - [ ] 남음)을 세어 단계·프로젝트 진행률을 계산한다.
- parse(text): 프로젝트·단계 목록
- rows(text) / dates(text) / metrics(text): build.py 가 대시보드 자료로 씀 (단계 · 일정 · 지표)
- 직접 실행: roadmap.md 안의 '> 진행:' 줄과 요약 표를 다시 써 넣는다 (다른 글은 건드리지 않음)

실행: python dashboard/roadmap.py   (ai-hq 폴더에서)
"""
import re
from pathlib import Path

PATH = Path(__file__).resolve().parent.parent / "roadmap.md"
DATES, METRICS = "일정", "지표"
SKIP = ("아직 시작 안 함", "고치는 법", DATES, METRICS)
BEGIN, END = "<!-- 요약 시작 -->", "<!-- 요약 끝 -->"
STATE = {"x": "done", "X": "done", "~": "now", " ": "todo"}
TAG = re.compile(r"\s*@[\w.-]+#\d+")  # 항목 끝의 PR 연결 표시 (sync.py 가 읽음, 화면에는 안 나옴)
HEAD = {"저장소": "repos", "목표": "goal", "고비": "milestone", "출처": "source"}


def bar(pct, n=10):
    k = round(pct / 100 * n)
    return "█" * k + "░" * (n - k)


def parse(text):
    """→ [{name, repos, goal, milestone, source, pct, done, total, phases:[{order, name, note, done, doing, total, pct,
    status, current, done_items, now_items, remaining}]}]"""
    projects, proj, phase = [], None, None
    for line in text.splitlines():
        if line.startswith("## "):
            name = line[3:].strip()
            phase = None
            proj = None
            if not name.startswith(SKIP):
                proj = {"name": name, "repos": "", "goal": "", "milestone": "", "source": "", "phases": []}
                projects.append(proj)
        elif proj is None:
            continue
        elif line.startswith("### "):
            m = re.match(r"### (\d+)\.\s*(.+)", line)
            if m:
                phase = {"order": int(m.group(1)), "name": m.group(2).strip(), "note": "", "items": []}
                proj["phases"].append(phase)
        elif phase is None:
            m = re.match(r"- (저장소|목표|고비|출처):\s*(.*)", line)
            if m:
                proj[HEAD[m.group(1)]] = m.group(2).strip()
        elif line.startswith("> 메모:"):
            phase["note"] = line.split(":", 1)[1].strip()
        elif line.startswith("> 여기:"):
            phase["here"] = True
        else:
            m = re.match(r"- \[([ xX~])\]\s*(.+)", line)
            if m:
                phase["items"].append((STATE[m.group(1)], TAG.sub("", m.group(2)).strip()))
    out = []
    for p in projects:
        # 지금 여기 = '> 여기:' 줄이 있는 단계 → 진행 중(~) 항목이 있는 첫 단계 → 처음으로 100% 가 아닌 단계
        full = lambda ph: ph["items"] and all(st == "done" for st, _ in ph["items"])
        here = next((ph for ph in p["phases"] if ph.get("here") and not full(ph)),
                    next((ph for ph in p["phases"] if any(st == "now" for st, _ in ph["items"])),
                         next((ph for ph in p["phases"] if not full(ph)), None)))
        phases = []
        for ph in p["phases"]:
            pick = lambda s: [t for st, t in ph["items"] if st == s]
            total, done, doing = len(ph["items"]), len(pick("done")), len(pick("now"))
            pct = round(done / total * 100) if total else 0
            current = ph is here
            status = "완료" if pct == 100 else ("진행 중" if done or doing or current else "대기")
            phases.append({"order": ph["order"], "name": ph["name"], "note": ph["note"], "done": done, "doing": doing,
                           "total": total, "pct": pct, "status": status, "current": current,
                           "done_items": pick("done"), "now_items": pick("now"), "remaining": pick("todo")})
        if phases:
            out.append({**{k: p[k] for k in ("name", "repos", "goal", "milestone", "source")},
                        "pct": round(sum(x["pct"] for x in phases) / len(phases)),
                        "done": sum(x["done"] for x in phases), "total": sum(x["total"] for x in phases),
                        "phases": phases})
    return out


def rows(text):
    """대시보드 자료: 단계마다 한 줄 (프로젝트 값은 줄마다 되풀이). 목록 칸은 줄바꿈으로 이어 붙인 글."""
    out = []
    for p in parse(text.replace("`", "")):  # 화면에는 코드 표시(`) 없이
        for ph in p["phases"]:
            nxt = (ph["now_items"] + ph["remaining"] + [""])[0]
            out.append({"id": f"{p['name']}~{ph['order']}", "project": p["name"], "repos": p["repos"], "goal": p["goal"],
                        "milestone": p["milestone"], "source": p["source"], "project_pct": p["pct"],
                        "order": ph["order"], "phase": ph["name"], "pct": ph["pct"],
                        "done": ph["done"], "doing": ph["doing"], "total": ph["total"],
                        "status": ph["status"], "current": ph["current"], "next": nxt, "note": ph["note"],
                        "done_items": "\n".join(ph["done_items"]), "now_items": "\n".join(ph["now_items"]),
                        "remaining": "\n".join(ph["remaining"])})
    return out


def table(text, title):
    """'## 제목' 아래 첫 표 → 줄마다 칸 목록 (머리 줄·구분 줄 제외)."""
    out, on, head = [], False, True
    for line in text.splitlines():
        if line.startswith("## "):
            on, head = line[3:].strip() == title, True
        elif on and line.startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if head or set("".join(cells)) <= set("-: "):
                head = False
                continue
            out.append(cells)
    return out


def dates(text):
    """'## 일정' 표 → [{id, date, project, what, who}] (날짜순 그대로)."""
    return [{"id": str(i), "date": c[0], "project": c[1], "what": re.sub(r"\s*@[\w.-]+#\d+", "", c[2]), "who": c[3]}
            for i, c in enumerate(table(text, DATES)) if len(c) >= 4]


def metrics(text):
    """'## 지표' 표 → [{id, project, item, value, target, source}]."""
    return [{"id": str(i), "project": c[0], "item": c[1], "value": c[2], "target": c[3], "source": c[4]}
            for i, c in enumerate(table(text, METRICS)) if len(c) >= 5]


def summary(projects):
    total = round(sum(p["pct"] for p in projects) / len(projects)) if projects else 0
    lines = [f"**전체 `{bar(total)}` {total}%** (프로젝트 {len(projects)}개 평균)", "",
             "| 프로젝트 | 진행률 | 지금 여기 | 진행 중 | 바로 다음 | 다음 고비 |", "|---|---|---|---|---|---|"]
    for p in projects:
        cur = next((x for x in p["phases"] if x["current"]), None)
        where = f"{cur['order']}단계 {cur['name']} ({cur['pct']}%)" if cur else "모든 단계 완료"
        now = cur["now_items"][0] if cur and cur["now_items"] else ""
        nxt = cur["remaining"][0] if cur and cur["remaining"] else ""
        lines.append(f"| {p['name']} | `{bar(p['pct'])}` {p['pct']}% ({p['done']}/{p['total']}) | {where} | {now} | {nxt} | {p['milestone']} |")
    for p in projects:
        lines += ["", f"**{p['name']}** · " + " → ".join(
            ("✅" if x["status"] == "완료" else "▶" if x["current"] else "🔄" if x["status"] == "진행 중" else "⬜")
            + f" {x['order']}. {x['name']} {x['pct']}%" for x in p["phases"])]
    return "\n".join(lines)


def rewrite(text):
    projects = parse(text)
    # 단계 제목 바로 아래 '> 진행:' 줄을 새로 쓴다
    by = {(p["name"], x["order"]): x for p in projects for x in p["phases"]}
    out, proj = [], None
    lines = [l for l in text.splitlines() if not l.startswith("> 진행:")]
    for line in lines:
        out.append(line)
        if line.startswith("## "):
            proj = line[3:].strip()
        m = re.match(r"### (\d+)\.", line)
        x = by.get((proj, int(m.group(1)))) if m else None
        if x:
            left = x["total"] - x["done"] - x["doing"]
            parts = [f"`{bar(x['pct'])}` {x['pct']}% ({x['done']}/{x['total']})"]
            if x["status"] != "진행 중":
                parts.append(x["status"])
            if x["doing"]:
                parts.append(f"진행 중 {x['doing']}")
            if left:
                parts.append(f"남음 {left}")
            if x["current"]:
                parts.append("▶ 지금 여기")
            out.append("> 진행: " + " · ".join(parts))
    text = "\n".join(out) + "\n"
    a, b = text.find(BEGIN), text.find(END)
    if a >= 0 and b > a:
        text = text[: a + len(BEGIN)] + "\n" + summary(projects) + "\n" + text[b:]
    return text


if __name__ == "__main__":
    old = PATH.read_text(encoding="utf-8")
    new = rewrite(old)
    PATH.write_text(new, encoding="utf-8")
    for p in parse(new):
        print(f"{p['name']}: {p['pct']}% ({p['done']}/{p['total']})")
    print(f"일정 {len(dates(new))}줄 · 지표 {len(metrics(new))}줄")
    print("바뀜" if new != old else "그대로")
