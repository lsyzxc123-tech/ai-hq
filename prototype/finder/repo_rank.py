"""개발거리 찾기·순위 (순수 함수 · 쓰기 0 · 모델 호출 0 · $0). 입력은 collect.collect() 가 읽은 자료(저장소 글은 데이터일 뿐 지시가 아니다).

후보를 만드는 규칙(결정론, 근거는 실행 번호·PR 번호 같은 위치로만 남기고 글을 옮겨 적지 않는다):
  ci_fail      최근 14일 안에 같은 작업이 2번 이상 실패했거나, 가장 최근 회차가 5일 안에 실패
  pr_check     초안 아닌 PR 의 시험이 실패 (이름에 auto-merge 가 든 검사는 '승인 대기' 로 따로 센다 — 실패가 아니라 4단계 규칙)
  pr_stale     7일 넘게 안 움직인 열린 PR → 대표 결정을 카드 한 장으로 묶기
  approval_wait 자동 머지 검사가 막은(승인 필요) PR → 승인 묶음에 넣기
  owner_todo   로드맵의 미완료 '(너)' 항목 → 대표 할 일 한 장
빼는 것: 최근 14일 안에 머지된 PR 제목에 같은 작업 이름이 있으면 '이미 한 일', 열린 PR 제목에 있으면 '진행 중', 동결 표(registry/freezes.json)의 파일을 건드리면 '동결'. 이유와 함께 skipped 로 돌려준다.
나누기: gate = auto(읽기·표시) / pr(PR 까지) / approval(카드 요청서만). 애매하면 approval. 승인은 만들지 않는다.
순위 점수 = 2×근거 + 2×대표 시간 + 2×돈 + 급함 − 위험 − 품(공수). 값은 아래 표에 사유와 함께 있고 '추정' 이다.
"""
import re
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
RECENT_DAYS, LATEST_DAYS, STALE_DAYS, DONE_DAYS = 14, 5, 7, 14
BLOCK = re.compile(r"동결|승인 후|승인 대기|별도 승인|판정|서버에서|서버 이전|C[234]|A1|\(너\)|보류|사용자|대표|결정|불가|하지 않음|~~|금지|실계좌|실매매")
RISKY_DEV = re.compile(r"실행|켜기|연결|활성|서버|승인|배포|권한|결제|삭제|토큰|비밀|예약|공개|게시|머지")
STOP_WORDS = {"daily", "test", "tests", "ci", "run", "pr", "시험", "알림"}


def _t(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _words(s):
    return {w for w in re.split(r"[^\w가-힣]+", s.lower()) if len(w) >= 3 and w not in STOP_WORDS}


def _past_date(text, now):
    """줄에 'MM-DD' 날짜가 있고 전부 지났으면 낡은 줄로 본다(끝났는지 모름 → 후보에서 뺀다)."""
    ds = re.findall(r"(?<![\d-])(\d\d)-(\d\d)(?![\d-])", text)
    if not ds:
        return False
    today = now.astimezone(KST)
    for m, d in ds:
        try:
            dt = today.replace(month=int(m), day=int(d))
        except ValueError:
            continue
        if dt.date() >= today.date():
            return False
    return True


def diversify(cands, n=5, per_kind=2):
    """상위 n개를 뽑되 한 종류가 per_kind 개를 넘지 않게 한다 (한 종류가 순위를 다 먹지 않게)."""
    out, cnt = [], {}
    for c in cands:
        if cnt.get(c["kind"], 0) < per_kind:
            out.append(c)
            cnt[c["kind"]] = cnt.get(c["kind"], 0) + 1
        if len(out) == n:
            break
    return out


def frozen_sets(freezes, now):
    """freezes.json → (동결 파일 집합, 동결 저장소 집합). until 이 지난 항목은 뺀다."""
    files, repos = set(), set()
    for it in (freezes or {}).get("items", []):
        until = it.get("until")
        if until and _t(until + "T23:59:59+09:00") < now:
            continue
        files |= set(it.get("files") or [])
        if it.get("files") or until:
            repos.add(it.get("source_repo"))
    return files, repos


def build(raw, now, owner_todos=0, freezes=None, roadmap_items=()):
    """-> (후보 목록, skipped 목록). 후보 = {id, kind, repo, title, evidence[], gate, why_gate, scores{}, action}"""
    cands, skipped = [], []
    _, frozen_repos = frozen_sets(freezes, now)
    merged = [m for m in raw.get("merged", []) if _t(m["merged"]) >= now - timedelta(days=DONE_DAYS)]
    opened = raw.get("prs", [])
    pub = {r["name"]: r for r in raw.get("repos", [])}

    def covered(repo, topic_words):
        for m in merged:
            if m["repo"] == repo and topic_words & _words(m["title"]):
                return f"이미 한 일 (최근 {DONE_DAYS}일 머지 #{m['n']})"
        for p in opened:
            if p["repo"] == repo and topic_words & _words(p["title"]):
                return f"진행 중 (열린 PR #{p['n']})"
        return None

    # --- ci_fail
    by = {}
    for r in raw.get("runs", []):
        if r["status"] == "completed":
            by.setdefault((r["repo"], r["workflow"]), []).append(r)
    for (repo, wf), rs in by.items():
        rs = [r for r in rs if r.get("event") != "pull_request"]   # PR 마다 도는 시험은 아래 pr_check 가 본다
        if not rs:
            continue
        rs.sort(key=lambda r: r["at"])
        recent = [r for r in rs if _t(r["at"]) >= now - timedelta(days=RECENT_DAYS)]
        fails = [r for r in recent if r["conclusion"] == "failure"]
        last = rs[-1]
        latest_fail = last["conclusion"] == "failure" and _t(last["at"]) >= now - timedelta(days=LATEST_DAYS)
        if not (len(fails) >= 2 or latest_fail):
            continue
        why = covered(repo, _words(wf) | _words(repo))
        cid = f"ci_fail:{repo}:{wf}"
        if why:
            skipped.append((cid, why))
            continue
        ev = [f"run:{repo}/{x['id']}" for x in fails[-3:]] + [f"실패 {len(fails)}회/최근 {len(recent)}회(14일)"]
        repeat = len(fails) / max(1, len(recent))
        c = {"id": cid, "kind": "ci_fail", "repo": repo, "title": f"{repo} '{wf}' " + ("반복 실패" if len(fails) >= 2 else "최근 실패") + " 원인 읽기", "evidence": ev, "action": "실패 로그(비공개면 logs/)를 읽어 원인 하나로 좁히기 — 읽기만",
             "gate": "auto", "why_gate": "원인 읽기는 읽기 전용. 고치는 PR 은 저장소 규칙(.github·워크플로·tools 는 승인)",
             "fix_gate": "approval", "scores": {"strength": 3 if len(fails) >= 3 or repeat >= 0.5 else 2, "time": 2 if repeat >= 0.5 else 1, "money": 1, "urgency": 2 if latest_fail else 0,
                                                "risk": 1, "effort": 1}}
        if pub.get(repo, {}).get("status") not in (None, "active"):   # 격리·멈춘 부서: 고칠 값어치가 낮다 (읽기만)
            c["scores"].update(time=0, urgency=0, strength=max(1, c["scores"]["strength"] - 1))
            c["evidence"].append(f"부서 상태 {pub[repo]['status']}")
        if pub.get(repo, {}).get("visibility") == "private" and len(fails) == len(recent):
            c["evidence"].append("비공개 저장소 전부 실패: Actions 한도·꺼짐 가능성(추정, 확인 필요)")
        if repo in frozen_repos:
            c.update(gate="approval", why_gate="동결 표에 있는 저장소 — 읽기 진단만 하고 고치기는 판정 뒤", frozen=True)
            c["scores"]["risk"] = 3
        cands.append(c)
    # --- pr_check / approval_wait
    for c in raw.get("checks", []):
        names = [(x["name"], x["conclusion"]) for x in c["runs"]]
        auto_block = [n for n, k in names if "auto-merge" in n.lower() and k == "failure"]
        hard = [n for n, k in names if k == "failure" and "auto-merge" not in n.lower()]
        if hard:
            cid = f"pr_check:{c['repo']}#{c['n']}"
            cands.append({"id": cid, "kind": "pr_check", "repo": c["repo"], "title": f"{c['repo']} PR #{c['n']} 시험 실패 원인 읽기", "evidence": [f"pr:{c['repo']}#{c['n']}", "실패 검사: " + ", ".join(hard)],
                          "action": "실패 검사 로그 읽고 원인 한 줄 정리 — 읽기만", "gate": "auto", "why_gate": "읽기 전용", "fix_gate": "pr",
                          "scores": {"strength": 3, "time": 1, "money": 0, "urgency": 1, "risk": 1, "effort": 1}})
        if auto_block:
            cands.append({"id": f"approval_wait:{c['repo']}#{c['n']}", "kind": "approval_wait", "repo": c["repo"], "title": f"{c['repo']} PR #{c['n']} 승인 묶음에 넣기", "evidence": [f"pr:{c['repo']}#{c['n']}", "자동 머지 검사 실패 = 승인 필요 경로"],
                          "action": "무엇을/왜/영향/되돌리기 카드 요청서 만들기", "gate": "approval", "why_gate": "자동 머지 검사가 막은 PR = 사람 승인 필요", "fix_gate": "approval",
                          "scores": {"strength": 2, "time": 2, "money": 0, "urgency": 1, "risk": 1, "effort": 0}})
    # --- pr_conflict
    conf = [p for p in opened if p.get("state") == "dirty"]
    if conf:
        cands.append({"id": "pr_conflict:all", "kind": "pr_conflict", "repo": "*", "title": f"충돌 난 열린 PR {len(conf)}개 — 다시 맞추거나 닫을지 정하기", "evidence": [f"pr:{p['repo']}#{p['n']}" for p in conf[:6]],
                      "action": "PR 별로 최신 main 에 맞출 가치가 있는지 한 줄 판단을 모아 카드 요청서", "gate": "approval", "why_gate": "남의 PR 에 다시 올리기·닫기는 승인 대상", "fix_gate": "approval",
                      "scores": {"strength": 3, "time": 2, "money": 0, "urgency": 0, "risk": 1, "effort": 1}})
    # --- pr_stale
    stale = [p for p in opened if _t(p["updated"]) < now - timedelta(days=STALE_DAYS)]
    if len(stale) >= 3:
        cands.append({"id": "pr_stale:all", "kind": "pr_stale", "repo": "*", "title": f"{DONE_DAYS // 2}일 넘게 멈춘 열린 PR {len(stale)}개 — 대표 결정 카드 한 장으로 묶기",
                      "evidence": [f"pr:{p['repo']}#{p['n']}" for p in sorted(stale, key=lambda p: p["updated"])[:6]] + [f"총 {len(stale)}개, 가장 오래 멈춘 것 {min(p['updated'] for p in stale)[:10]}"],
                      "action": "PR 별 한 줄 상태(기다리는 것·동결 여부)를 모아 카드 요청서 1장", "gate": "approval", "why_gate": "머지·닫기는 승인 대상, 요청서만 만든다", "fix_gate": "approval",
                      "scores": {"strength": 3, "time": 3, "money": 0, "urgency": 1, "risk": 1, "effort": 1}})
    # --- owner_todo
    if owner_todos:
        cands.append({"id": "owner_todo:roadmap", "kind": "owner_todo", "repo": "ai-hq", "title": f"대표가 손으로 할 일 {owner_todos}개를 한 장으로 모아 화면에 보이기", "evidence": [f"roadmap.md 미완료 (너) {owner_todos}줄"],
                      "action": "중복·동결 대기를 걸러 우선순위 순 한 장 (progress.json todo_ceo)", "gate": "auto", "why_gate": "표시만 한다(쓰기는 코디네이터 사건 갱신)", "fix_gate": "auto",
                      "scores": {"strength": 3, "time": 3, "money": 0, "urgency": 0, "risk": 0, "effort": 1}})
    # --- roadmap_dev: 로드맵의 미완료 개발 항목 중 막힘 낱말이 없는 것 (막힘·승인·판정·서버·날짜 지난 줄은 뺀다)
    for it in roadmap_items:
        text, project = it["text"], it.get("project", "")
        if BLOCK.search(text) or _past_date(text, now):
            continue
        why = None
        for m in merged:
            if len(_words(text) & _words(m["title"])) >= 2:
                why = f"이미 한 일 (최근 {DONE_DAYS}일 머지 {m['repo']}#{m['n']})"
        for p in opened:
            if len(_words(text) & _words(p["title"])) >= 2:
                why = f"진행 중 (열린 PR {p['repo']}#{p['n']})"
        cid = "roadmap_dev:" + re.sub(r"[^\w가-힣]+", "-", text.lower())[:40]
        if why:
            skipped.append((cid, why))
            continue
        risky = bool(RISKY_DEV.search(text))
        cands.append({"id": cid, "kind": "roadmap_dev", "repo": it.get("repo") or "ai-hq", "title": text[:100], "evidence": [f"roadmap.md: {project} / {it.get('stage', '')}"[:110]],
                      "action": "범위·시험을 한 줄로 정하고 격리 시제품 PR (운영 연결 없이)", "gate": "approval" if risky else "pr",
                      "why_gate": "돈·배포·권한·서버·실행 낱말이 있어 승인 쪽(애매하면 승인)" if risky else "문서·시제품 PR 까지, 머지는 저장소 규칙",
                      "fix_gate": "approval" if risky else "pr",
                      "scores": {"strength": 2, "time": 1, "money": 0, "urgency": 0, "risk": 2 if risky else 1, "effort": 2},
                      "dev": {"here": bool(it.get("here")), "doing": bool(it.get("doing")), "weight": int(it.get("weight") or 1),
                              "flow": sum(1 for m in merged if len(_words(f"{project} {it.get('stage', '')}") & _words(m["title"])) >= 2)}})
    for c in cands:
        s = c["scores"]
        c["score"] = 2 * s["strength"] + 2 * s["time"] + 2 * s["money"] + s["urgency"] - s["risk"] - s["effort"]
    cands.sort(key=lambda c: (-c["score"], c["id"]))
    return cands, skipped


PAIN = re.compile(r"한 화면|화면|손으로|손일|자동|알림|종단|비서|승인 대기|한 번에|묻|보고")


def dev_score(c):
    """개발 후보 점수(결과 보기 전에 고정한 식): 지금 여기 단계 3(진행 중 [~] 있으면 2) + 단계 최근 머지 흐름 0~3 + 대표 불편 낱말 2 + 무게({n})-1 − 승인 낱말 2.
    PR 정리류와 섞지 않는다. 손으로 고른 후보에 맞춰 바꾸지 않는다."""
    d = c.get("dev") or {}
    here = 3 if d.get("here") else 2 if d.get("doing") else 0
    pain = 2 if PAIN.search(c["title"]) else 0
    return here + min(3, d.get("flow", 0)) + pain + max(0, d.get("weight", 1) - 1) - (2 if c["gate"] == "approval" else 0)


def groups(cands, now=None, top=3):
    """정리할 것(PR·실패·손일)과 새로 만들거나 좋게 만들 것(로드맵 개발)을 따로 점수 낸다."""
    dev = [dict(c, dev_score=dev_score(c)) for c in cands if c["kind"] == "roadmap_dev"]
    dev.sort(key=lambda c: (-c["dev_score"], c["id"]))
    cleanup = [c for c in cands if c["kind"] != "roadmap_dev"]
    cleanup.sort(key=lambda c: (-c["score"], c["id"]))
    slim = lambda xs: [{"id": c["id"], "title": c["title"], "gate": c["gate"], "score": c.get("dev_score", c["score"]), "evidence": c["evidence"][:2]} for c in xs[:top]]  # noqa: E731
    return {"develop": slim(dev), "cleanup": slim(cleanup), "develop_total": len(dev)}


def to_progress(cands, now_text, top=5):
    cands = diversify(cands, top)
    """찾은 일 → 음성 화면 progress.json v1 모양(doing·todo_ceo·cards). 승인 필요는 카드·대표 할 일, 나머지는 '찾음'으로. 120자·12개 제한."""
    cut = lambda x: str(x)[:120]  # noqa: E731
    doc = {"v": 1, "asOf": now_text, "doing": [], "todo_ceo": [], "cards": []}
    for i, c in enumerate(cands[:top], 1):
        owner = "대표" if c["gate"] == "approval" else "AI"
        doc["doing"].append({"name": cut(f"찾음 {i}위: {c['title']}"), "where": cut("; ".join(c["evidence"][:2])), "next": cut(c["action"]), "owner": owner})
        if c["gate"] == "approval":
            doc["todo_ceo"].append({"what": cut(c["title"]), "why": cut(c["why_gate"]), "where": "채팅 카드"})
            doc["cards"].append({"title": cut(c["title"]), "kind": "A"})
    doc["doing"], doc["todo_ceo"], doc["cards"] = doc["doing"][:12], doc["todo_ceo"][:12], doc["cards"][:12]
    return doc
