"""전체 개발 로드맵 (roadmap.md) 읽기·정리.

roadmap.md 의 항목(- [x] 완료 / - [~] 진행 중 / - [ ] 남음)을 세어 단계·프로젝트 진행률을 계산한다.
- parse(text): 프로젝트·단계 목록
- rows(text) / dates(text) / metrics(text): build.py 가 대시보드 자료로 씀 (단계 · 일정 · 지표)
- 직접 실행: roadmap.md 안의 '> 진행:' 줄과 요약 표를 다시 써 넣는다 (다른 글은 건드리지 않음)

실행: python dashboard/roadmap.py   (ai-hq 폴더에서)
"""
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

PATH = Path(__file__).resolve().parent.parent / "roadmap.md"
DATES, METRICS = "일정", "지표"
HISTORY, DELTA = "일정 이력", "진행률 변동 기록"
G7 = "7단계 기록"  # 본사 개발 순서 단계별 가중 진행률 기록 표 (날짜 | 1~7단계 %) — 7일 변동 계산용
SKIP = ("아직 시작 안 함", "고치는 법", DATES, METRICS, HISTORY, DELTA, G7)
CLOSED = "종료"  # 프로젝트 머리의 `- 상태: 종료 (날짜) 사유` — 활성 목록·평균에서만 빼고 기록은 그대로 둔다
G7_PROJECT = "본사 개발 순서"
STAGES = Path(__file__).resolve().parent.parent / "registry" / "stages.json"
KST = timezone(timedelta(hours=9))
BEGIN, END = "<!-- 요약 시작 -->", "<!-- 요약 끝 -->"
STATE = {"x": "done", "X": "done", "~": "now", " ": "todo"}
WEIGHT = re.compile(r"\s*\{(\d)\}")  # 항목의 무게 {1}~{9}: 서버 실증·운영 관문 3 · 구현·검증 2 · 문서·시제품 1 (없으면 1)
TAG = re.compile(r"\s*@[\w.-]+#\d+")  # 항목 끝의 PR 연결 표시 (sync.py 가 읽음, 화면에는 안 나옴)
HEAD = {"저장소": "repos", "목표": "goal", "고비": "milestone", "출처": "source", "상태": "state"}


def bar(pct, n=10):
    k = round(pct / 100 * n)
    return "█" * k + "░" * (n - k)


def parse(text, closed=False):
    """closed=False(기본): 활성 프로젝트만. closed=True: 종료 프로젝트도 (rewrite·종료 목록용).
    → [{name, repos, goal, milestone, source, pct, done, total, phases:[{order, name, note, done, doing, total, pct,
    status, current, done_items, now_items, remaining}]}]"""
    projects, proj, phase = [], None, None
    for line in text.splitlines():
        if line.startswith("## "):
            name = line[3:].strip()
            phase = None
            proj = None
            if not name.startswith(SKIP):
                proj = {"name": name, "repos": "", "goal": "", "milestone": "", "source": "", "state": "", "phases": []}
                projects.append(proj)
        elif proj is None:
            continue
        elif line.startswith("### "):
            m = re.match(r"### (\d+)\.\s*(.+)", line)
            if m:
                phase = {"order": int(m.group(1)), "name": m.group(2).strip(), "note": "", "items": [], "w": []}
                proj["phases"].append(phase)
        elif phase is None:
            m = re.match(r"- (저장소|목표|고비|출처|상태):\s*(.*)", line)
            if m:
                proj[HEAD[m.group(1)]] = m.group(2).strip()
        elif line.startswith("> 메모:"):
            phase["note"] = line.split(":", 1)[1].strip()
        elif line.startswith("> 여기:"):
            phase["here"] = True
        else:
            m = re.match(r"- \[([ xX~])\]\s*(.+)", line)
            if m:
                wm = WEIGHT.search(m.group(2))
                phase["w"].append(int(wm.group(1)) if wm else 1)
                phase["items"].append((STATE[m.group(1)], WEIGHT.sub("", TAG.sub("", m.group(2))).strip()))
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
            wt = sum(ph["w"])  # 가중 진행률: 완료 항목 무게 ÷ 전체 무게 (진행 중은 0)
            wd = sum(w for (st, _), w in zip(ph["items"], ph["w"]) if st == "done")
            wpct = round(wd / wt * 100) if wt else 0
            status = "완료" if pct == 100 else ("진행 중" if done or doing or current else "대기")
            phases.append({"order": ph["order"], "name": ph["name"], "note": ph["note"], "done": done, "doing": doing,
                           "total": total, "pct": pct, "wpct": wpct, "wdone": wd, "wtotal": wt, "status": status, "current": current,
                           "done_items": pick("done"), "now_items": pick("now"), "remaining": pick("todo")})
        if phases:
            is_closed = p["state"] == CLOSED or p["state"].startswith(CLOSED + " (")
            if is_closed and not closed:
                continue
            out.append({**{k: p[k] for k in ("name", "repos", "goal", "milestone", "source")}, "closed": is_closed,
                        "closed_note": p["state"] if is_closed else "",
                        "pct": round(sum(x["pct"] for x in phases) / len(phases)),
                        "done": sum(x["done"] for x in phases), "total": sum(x["total"] for x in phases),
                        "phases": phases})
    return out


def g7_history(text):
    """'## 7단계 기록' 표 → [(날짜, [단계별 %])] 오래된 순."""
    out = []
    for c in table(text, G7):
        try:
            out.append((datetime.strptime(c[0], "%Y-%m-%d").date(), [int(x.strip("% ")) for x in c[1:8]]))
        except (ValueError, IndexError):
            continue
    return sorted(out)


def g7_prev(text, today=None):
    """7일 이상 지난 가장 최근 기록 (날짜, [%]) — 없으면 None (기록이 아직 7일 안 쌓임)."""
    today = today or today_kst()
    old = [r for r in g7_history(text) if (today - r[0]).days >= 7]
    return old[-1] if old else None


def rows(text):
    """대시보드 자료: 단계마다 한 줄 (프로젝트 값은 줄마다 되풀이). 목록 칸은 줄바꿈으로 이어 붙인 글."""
    out = []
    prev = g7_prev(text)
    for p in parse(text.replace("`", "")):  # 화면에는 코드 표시(`) 없이
        for ph in p["phases"]:
            pv = prev[1][ph["order"] - 1] if prev and p["name"] == G7_PROJECT and ph["order"] <= len(prev[1]) else None
            nxt = (ph["now_items"] + ph["remaining"] + [""])[0]
            out.append({"id": f"{p['name']}~{ph['order']}", "project": p["name"], "repos": p["repos"], "goal": p["goal"],
                        "milestone": p["milestone"], "source": p["source"], "project_pct": p["pct"],
                        "order": ph["order"], "phase": ph["name"], "pct": ph["pct"],
                        "wpct": ph["wpct"], "wdone": ph["wdone"], "wtotal": ph["wtotal"],
                        "wprev": "" if pv is None else pv, "wprev_date": prev[0].isoformat() if pv is not None else "",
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


DATE_TOK = re.compile(r"(?:(\d{4})-)?(\d\d)-(\d\d)")
STATES = ("예정", "기한 초과", "보류", "완료")  # 일정 표 5번째 칸(상태). 비워 두면 날짜로만 정함 — 완료는 근거 있을 때 손으로만


def last_date(cell, today):
    """일정 표 날짜 칸 → 가장 늦은 날짜. '지금'·날짜 없음이면 None. 연도가 없으면 올해 (오늘보다 6달 넘게 앞이면 내년)."""
    out = []
    for y, m, d in DATE_TOK.findall(cell):
        try:
            dt = datetime(int(y) if y else today.year, int(m), int(d)).date()
        except ValueError:
            continue
        if not y and not out and (today - dt).days > 183:
            dt = dt.replace(year=dt.year + 1)
        elif not y and not out and (dt - today).days > 183:
            dt = dt.replace(year=dt.year - 1)
        elif not y and out and dt < out[-1]:  # '12-28~01-03' 처럼 범위가 해를 넘김
            dt = dt.replace(year=dt.year + 1)
        out.append(dt)
    return max(out) if out else None


def today_kst():
    return datetime.now(KST).date()


def date_state(cell, who, explicit, today):
    """일정 한 줄의 상태 = 예정 / 기한 초과 / 보류 / 완료. 날짜가 지났다는 이유만으로 완료로 보지 않는다 (기한 초과 = 아직 안 끝남·확인 필요)."""
    if explicit in STATES:
        return explicit
    d = last_date(cell, today)
    if "뒤" in cell:  # '12-09 뒤' = 그 날 이후 언제든 (마감이 아니라 시작 가능 시점)
        return "예정"
    return "기한 초과" if d and d < today else "예정"


def dates(text, today=None):
    """'## 일정' 표 → [{id, date, project, what, who, state}] (날짜순 그대로). 5번째 칸이 있으면 상태, 없으면 날짜로 정함.
    기한 초과·보류는 화면에서 보이게 `what` 앞에 [표시] 를 붙인다."""
    today = today or today_kst()
    out = []
    for i, c in enumerate(table(text, DATES)):
        if len(c) < 4:
            continue
        st = date_state(c[0], c[3], c[4] if len(c) > 4 else "", today)
        what = re.sub(r"\s*@[\w.-]+#\d+", "", c[2])
        out.append({"id": str(i), "date": c[0], "project": c[1], "what": (f"[{st}] " if st in ("기한 초과", "보류", "완료") else "") + what,
                    "who": c[3], "state": st})
    return out


def history(text):
    """'## 일정 이력' 표 → [{date, project, what, state, evidence}]. 끝났거나 접은 일정 기록 (지우지 않고 옮겨 둠)."""
    return [{"date": c[0], "project": c[1], "what": c[2], "state": c[3], "evidence": c[4] if len(c) > 4 else ""}
            for c in table(text, HISTORY) if len(c) >= 4]


def metrics(text):
    """'## 지표' 표 → [{id, project, item, value, target, source}]."""
    return [{"id": str(i), "project": c[0], "item": c[1], "value": c[2], "target": c[3], "source": c[4]}
            for i, c in enumerate(table(text, METRICS)) if len(c) >= 5]


def stage_indicators(path=None):
    """registry/stages.json 에서 운영 검증·준비 지표를 읽는다 (새 계산 엔진 아님 — 브리핑 ③④ 와 같은 기록 형식 기준).
    못 읽으면 None. 실제 PASS = level real·result PASS 가 있고 같은 관문에 real 의 FAIL·NOT_RUN 이 없음."""
    try:
        d = json.loads(Path(path or STAGES).read_text(encoding="utf-8"))
        gates = [g for g in d["gates"] if isinstance(g, dict)]
        ev = lambda g: [e for e in (g.get("evidence") or []) if isinstance(e, dict)]
        real = sum(1 for g in gates if any(e.get("level") == "real" and e.get("result") == "PASS" for e in ev(g))
                   and not any(e.get("level") == "real" and e.get("result") != "PASS" for e in ev(g)))
        cnt = lambda st, k: sum(1 for g in gates if g.get("status") == st and g.get("kind") == k)
        stages = [x for x in d["stages"] if isinstance(x, dict)]
        order = list(d.get("completions") or [])
        rank = lambda x: order.index(x.get("completion")) if x.get("completion") in order else -1
        at_least = lambda lvl: sum(1 for x in stages if rank(x) >= order.index(lvl)) if lvl in order else None
        unset = sum(1 for x in stages if x.get("completion") not in order)
        return {"completion": {"synthetic": at_least("SYNTHETIC_PASS"), "operational": at_least("OPERATIONAL_PASS"), "stable": at_least("STABLE"), "unset": unset,
                               "blocked": sum(1 for x in stages if "BLOCKED" in (x.get("flags") or []))},
                "real": real, "gates": len(gates), "blocker": cnt("open", "blocker"), "verify": cnt("open", "verify"),
                "approval": cnt("open", "approval"), "stages": len(stages),
                "stages_done": sum(1 for x in stages if x.get("state") == "done"), "updated": d.get("updated", "")}
    except Exception:
        return None


def summary(projects, closed=(), stg=None):
    """projects = 활성만. closed = 종료 프로젝트 목록 (평균에서 빠진 이유를 같이 적는다 — 종료로 숫자가 바뀐 건 개발 성과가 아님)."""
    total = round(sum(p["pct"] for p in projects) / len(projects)) if projects else 0
    lines = [f"**체크리스트 완료율 `{bar(total)}` {total}%** (활성 프로젝트 {len(projects)}개 평균 · 항목 수 비율 — 작업량·운영 검증률 아님)"]
    if closed:
        lines.append("종료(평균에서 제외, 기록 보존): " + " · ".join(f"{p['name']} — {p['closed_note']}" for p in closed))
    if stg:
        lines.append(f"실제 운영 검증률: 관문 {stg['real']}/{stg['gates']}개에 실제 PASS 기록 (합성 PASS 는 안 셈) · 개발 단계 상태: {stg['stages_done']}/{stg['stages']}단계 완료(stages.json {stg['updated']}) · "
                     f"열린 차단 {stg['blocker']} · 검증 {stg['verify']} · 승인 {stg['approval']}")
        c = stg["completion"]
        lines.append("완료 수준(단계 기준, 합성 완료와 운영 완료는 다름): " + (f"합성 검증 이상 {c['synthetic']}/{stg['stages']} · 실제 운영 검증 이상 {c['operational']}/{stg['stages']} · 안정 운영 {c['stable']}/{stg['stages']} · 막힘 표시 {c['blocked']}단계" + (f" · 수준 미기재 {c['unset']}단계(UNKNOWN)" if c["unset"] else "")
                     if c["synthetic"] is not None else "UNKNOWN (stages.json completions 를 못 읽음)"))
    else:
        lines.append("실제 운영 검증률: UNKNOWN (registry/stages.json 을 못 읽음) · 작업량 기준 진행률: UNKNOWN (입력 없음)")
    lines += ["", "| 프로젝트 | 진행률 | 지금 여기 | 진행 중 | 바로 다음 | 다음 고비 |", "|---|---|---|---|---|---|"]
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


def rewrite(text, stages_path=None):
    allp = parse(text, closed=True)
    projects = [p for p in allp if not p["closed"]]
    # 단계 제목 바로 아래 '> 진행:' 줄을 새로 쓴다 (종료 프로젝트 것도 — 기록은 그대로 보임)
    by = {(p["name"], x["order"]): x for p in allp for x in p["phases"]}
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
        text = text[: a + len(BEGIN)] + "\n" + summary(projects, [p for p in allp if p["closed"]], stage_indicators(stages_path)) + "\n" + text[b:]
    return text


def audit(text, today=None, reg=None, stages_path=None):
    """로드맵·명부·stages.json·실제 날짜의 어긋남을 찾아 [(종류, 내용)] 로 돌려준다. 읽기만 한다 — 상태를 자동으로 고치지 않는다.
    종류: 기한 초과 · 불일치 · 확인 필요 · UNKNOWN. (끝났는지는 근거를 아는 사람이 정한다)"""
    today = today or today_kst()
    out = []
    # 1. 일정 표: 날짜가 지났는데 상태가 안 바뀐 줄
    for r in dates(text, today):
        if r["state"] == "기한 초과":
            out.append(("기한 초과", f"일정 {r['date']} {r['project']} — {r['what'].replace('[기한 초과] ', '')[:60]} (끝났는지 근거 확인 → 완료·보류로 옮기거나 날짜 고침)"))
    for r in dates(text, today):
        d = last_date(r["date"], today)
        if "뒤" in r["date"] and d and d < today and r["state"] == "예정":
            out.append(("확인 필요", f"일정 {r['date']} {r['project']} — 시작 가능 시점이 지났는데 아직 일정에 남아 있음: {r['what'][:50]}"))
    for c in table(text, DATES):
        if len(c) > 4 and c[4] and c[4] not in STATES:
            out.append(("확인 필요", f"일정 '{c[2][:40]}' 상태 칸 '{c[4]}' 은 알 수 없는 값 (예정·기한 초과·보류·완료 중 하나) — 날짜로만 판정 중"))
    # 2. 미완료 항목인데 적힌 날짜가 전부 지남
    for p in parse(text):
        for ph in p["phases"]:
            for t in ph["now_items"] + ph["remaining"]:
                t2 = re.sub(r"(?:사용자 |, )\d\d-\d\d(?: \d\d:\d\d)?\)", ")", t)  # 글을 쓴 날짜(기록)는 마감이 아님
                d = last_date(t2, today)
                if d and d < today and "(너)" not in t and "보류" not in t and re.search(r"(?<![\d-])\d\d-\d\d", t2):
                    out.append(("확인 필요", f"{p['name']} {ph['order']}단계 미완료인데 날짜 지남({d.strftime('%m-%d')}): {t[:60]}"))
    # 3. 명부 ↔ 로드맵 종료 표시
    if reg:
        try:
            import registry
            closed = {p["name"] for p in parse(text, closed=True) if p["closed"]}
            active = {p["name"] for p in parse(text)}
            for u in registry.units(reg):
                sec = registry.section(reg, u["id"]) if isinstance(u, dict) and u.get("id") else None
                if not sec:
                    continue
                if u.get("status") == "archived" and sec in active:
                    out.append(("불일치", f"명부 {u['id']} 는 보관(종료)인데 로드맵 '{sec}' 은 활성 — 머리에 '- 상태: 종료 (날짜) 사유' 추가"))
                if u.get("status") == "active" and sec in closed:
                    out.append(("불일치", f"로드맵 '{sec}' 은 종료 표시인데 명부 {u['id']} 는 활성"))
        except Exception as e:
            out.append(("UNKNOWN", f"명부 대조 못 함 ({type(e).__name__})"))
    # 4. stages.json 안의 어긋남: 완료 단계에 열린 차단 관문
    try:
        d = json.loads(Path(stages_path or STAGES).read_text(encoding="utf-8"))
        st = {x["id"]: x for x in d["stages"] if isinstance(x, dict)}
        high = ("OPERATIONAL_PASS", "STABLE")
        bad = sorted({g["stage"] for g in d["gates"] if isinstance(g, dict) and g.get("status") == "open" and g.get("kind") == "blocker"
                      and st.get(g.get("stage"), {}).get("state") == "done" and st.get(g.get("stage"), {}).get("completion") in (None,) + high})
        if bad:
            out.append(("불일치", f"stages.json: 완료(done) 단계 {', '.join(bad)} 에 열린 차단 관문이 있는데 완료 수준(completion)이 없거나 운영 완료로 적혀 있음 — 합성 완료(SYNTHETIC_PASS)와 운영 완료를 구분해 적기"))
        lacking = sorted(x["id"] for x in st.values() if x.get("state") == "done" and x.get("completion") is None)
        if lacking and not bad:
            out.append(("확인 필요", f"stages.json 완료 단계 {', '.join(lacking)} 의 완료 수준(completion) 미기재"))
        age = (today - datetime.strptime(d.get("updated", ""), "%Y-%m-%d").date()).days
        if age > 3:
            out.append(("확인 필요", f"stages.json 마지막 갱신 {d['updated']} ({age}일 전)"))
    except Exception as e:
        out.append(("UNKNOWN", f"stages.json 대조 못 함 ({type(e).__name__})"))
    # 5. 머리 '마지막 갱신' 이 너무 오래됨
    m = re.search(r"마지막 갱신: \*\*(\d{4})-(\d\d)-(\d\d) (\d\d):(\d\d) KST", text)
    if m:
        age = (datetime.now(KST).replace(tzinfo=None) if today == today_kst() else datetime(today.year, today.month, today.day, 12)) - datetime(*map(int, m.groups()))
        if age > timedelta(days=2):
            out.append(("확인 필요", f"roadmap.md 마지막 갱신 {int(age.total_seconds() // 3600)}시간 전"))
    else:
        out.append(("UNKNOWN", "roadmap.md 머리에서 마지막 갱신 시각을 못 읽음"))
    return out


def snapshot(text, today=None):
    """'## 7단계 기록' 표에 오늘 줄을 더한다 (이미 있으면 그대로). 본사 개발 순서 단계별 가중 진행률."""
    today = today or today_kst()
    if any(d == today for d, _ in g7_history(text)):
        return text
    p = next((x for x in parse(text) if x["name"] == G7_PROJECT), None)
    if not p:
        return text
    row = "| " + today.isoformat() + " | " + " | ".join(str(ph["wpct"]) for ph in p["phases"]) + " |"
    lines = text.split("\n")
    i = next(k for k, l in enumerate(lines) if l.strip() == "## " + G7)
    j = i + 1
    while j < len(lines) and not lines[j].startswith("|"):
        j += 1
    while j < len(lines) and lines[j].startswith("|"):
        j += 1
    lines.insert(j, row)
    return "\n".join(lines)


if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["snapshot"]:
        PATH.write_text(snapshot(PATH.read_text(encoding="utf-8")), encoding="utf-8")
        sys.exit(0)
    if sys.argv[1:] == ["audit"]:
        try:
            import registry
            reg = registry.load()
        except Exception:
            reg = None
        found = audit(PATH.read_text(encoding="utf-8"), reg=reg)
        for k, t in found:
            print(f"[{k}] {t}")
        print(f"어긋남·확인 필요 {len(found)}건 (읽기만 함, 아무것도 고치지 않음)")
        sys.exit(0)
    old = PATH.read_text(encoding="utf-8")
    new = rewrite(old)
    PATH.write_text(new, encoding="utf-8")
    for p in parse(new):
        print(f"{p['name']}: {p['pct']}% ({p['done']}/{p['total']})")
    print(f"일정 {len(dates(new))}줄 · 지표 {len(metrics(new))}줄")
    print("바뀜" if new != old else "그대로")
