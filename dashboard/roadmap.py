"""전체 개발 로드맵 (roadmap.md) 읽기·정리.

roadmap.md 의 체크 항목(- [x] / - [ ])을 세어 단계·프로젝트 진행률을 계산한다.
- parse(text): 프로젝트·단계 목록 (build.py 가 대시보드 자료로 씀)
- 직접 실행: roadmap.md 안의 '> 진행:' 줄과 요약 표를 다시 써 넣는다 (다른 글은 건드리지 않음)

실행: python dashboard/roadmap.py   (ai-hq 폴더에서)
"""
import re
from pathlib import Path

PATH = Path(__file__).resolve().parent.parent / "roadmap.md"
SKIP = "아직 시작 안 함"
BEGIN, END = "<!-- 요약 시작 -->", "<!-- 요약 끝 -->"


def bar(pct, n=10):
    k = round(pct / 100 * n)
    return "█" * k + "░" * (n - k)


def parse(text):
    """→ [{name, repos, goal, pct, current, phases:[{order, name, done, total, pct, status, current, remaining}]}]"""
    projects, proj, phase = [], None, None
    for line in text.splitlines():
        if line.startswith("## "):
            name = line[3:].strip()
            phase = None
            proj = None
            if name != SKIP and not name.startswith("고치는 법"):
                proj = {"name": name, "repos": "", "goal": "", "phases": []}
                projects.append(proj)
        elif proj is None:
            continue
        elif line.startswith("### "):
            m = re.match(r"### (\d+)\.\s*(.+)", line)
            if m:
                phase = {"order": int(m.group(1)), "name": m.group(2).strip(), "items": []}
                proj["phases"].append(phase)
        elif phase is None and line.startswith("- 저장소:"):
            proj["repos"] = line.split(":", 1)[1].strip()
        elif phase is None and line.startswith("- 목표:"):
            proj["goal"] = line.split(":", 1)[1].strip()
        elif phase is not None:
            m = re.match(r"- \[([ xX])\]\s*(.+)", line)
            if m:
                phase["items"].append((m.group(1) != " ", m.group(2).strip()))
    out = []
    for p in projects:
        phases, seen = [], False
        for ph in p["phases"]:
            total = len(ph["items"])
            done = sum(d for d, _ in ph["items"])
            pct = round(done / total * 100) if total else 0
            current = not seen and pct < 100
            seen = seen or current
            status = "완료" if pct == 100 else ("진행 중" if done or current else "대기")
            phases.append({"order": ph["order"], "name": ph["name"], "done": done, "total": total, "pct": pct,
                           "status": status, "current": current,
                           "remaining": [t for d, t in ph["items"] if not d]})
        if phases:
            out.append({"name": p["name"], "repos": p["repos"], "goal": p["goal"],
                        "pct": round(sum(x["pct"] for x in phases) / len(phases)), "phases": phases})
    return out


def rows(text):
    """대시보드 자료: 단계마다 한 줄 (프로젝트 값은 줄마다 되풀이)."""
    out = []
    for p in parse(text):
        for ph in p["phases"]:
            out.append({"id": f"{p['name']}~{ph['order']}", "project": p["name"], "repos": p["repos"], "goal": p["goal"],
                        "project_pct": p["pct"], "order": ph["order"], "phase": ph["name"], "pct": ph["pct"],
                        "done": ph["done"], "total": ph["total"], "status": ph["status"], "current": ph["current"],
                        "next": ph["remaining"][0] if ph["remaining"] else "",
                        "remaining": "\n".join(ph["remaining"])})
    return out


def summary(projects):
    total = round(sum(p["pct"] for p in projects) / len(projects)) if projects else 0
    lines = [f"**전체 `{bar(total)}` {total}%** (프로젝트 {len(projects)}개 평균)", "",
             "| 프로젝트 | 진행률 | 지금 여기 | 바로 다음 할 일 |", "|---|---|---|---|"]
    for p in projects:
        cur = next((x for x in p["phases"] if x["current"]), None)
        where = f"{cur['order']}단계 {cur['name']} ({cur['pct']}%)" if cur else "모든 단계 완료"
        nxt = cur["remaining"][0] if cur and cur["remaining"] else ""
        lines.append(f"| {p['name']} | `{bar(p['pct'])}` {p['pct']}% | {where} | {nxt} |")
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
            mark = " · ▶ 지금 여기" if x["current"] else ""
            out.append(f"> 진행: `{bar(x['pct'])}` {x['pct']}% ({x['done']}/{x['total']}) · {x['status']}{mark}")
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
        print(f"{p['name']}: {p['pct']}%")
    print("바뀜" if new != old else "그대로")
