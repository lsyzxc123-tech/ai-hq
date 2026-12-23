"""승인 목록 공통 읽기 모델 (읽기 전용, 아무것도 쓰지 않음). P0-A (GPT 12-15): 승인 목록이 PR 제목의 '승인' 글자로 판정돼 열린 PR 이 빠지던 문제.

원칙
- 제목·자유문은 권한이 아니다. 모든 열린 PR 은 목록에 들어가고(누락 0), 상태는 구조화된 근거로만 정한다:
  열린 PR 메타(초안·HEAD·충돌), '내가 할 일' 표(todos.md, 사람이 정리한 선행 조건·날짜), 승인 원장(ledger 승인 줄: 대상·HEAD·만료·결정),
  화면 결정 요청 카드(decisions_web, 효력 0).
- 승인이 필요한지 모르면 '분류 안 됨(UNKNOWN)' 으로 둔다. 0건·승인 가능으로 취급하지 않는다.
- 조회가 일부라도 실패하면 그 저장소 칸을 '조회 실패' 로 내고 complete=False (빈 목록을 '없음'으로 위장하지 않음).
- 이 목록의 어떤 칸도 승인·실행의 근거가 아니다 (effect=none). 승인 효력은 채팅 결정 카드·서명 경로뿐.

그룹 순서(group): decide(지금 대표 결정) → unclassified(분류 안 됨) → hold(선행 조건·동결 대기) → working(수정·검증 중)
  → approved(승인됨·실행 대기) → expired(승인 무효·재승인 필요: 만료·HEAD 변경·원장 검사 실패) → rejected(거절) → failed(조회 실패)
  (보류 결정은 hold. '승인됨' 은 실행 관문과 같은 원장 검사(ledger.check_rows)를 통과한 줄만 — 화면이 관문보다 느슨하지 않다)

실행: python dashboard/approval_queue.py        (gh 로 열린 PR 전부 읽어 JSON 출력)
"""
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

OWNER = "lsyzxc123-tech"
MAX_PAGES = 10
GROUPS = ("decide", "unclassified", "hold", "working", "approved", "expired", "rejected", "failed")
LABEL = {"decide": "지금 대표 결정 필요", "unclassified": "분류 안 됨 (승인 필요 여부 미정)", "hold": "선행 조건·동결 대기",
         "working": "수정·검증 중 (초안)", "approved": "승인됨·실행 대기", "expired": "승인 무효·재승인 필요",
         "rejected": "거절", "failed": "조회 실패"}
WAIT = {"ceo": "🔴 대표 결정 대기", "unknown": "❔ 분류 안 됨(대표 확인)", "gpt": "🟠 GPT 독립 검토 대기", "prior": "🔵 선행 작업·머지 대기",
        "auto": "🟣 자동 실행 대기", "external": "⚪ 외부 환경·접근 권한 대기", "none": "대기 아님(거절)"}
WAIT_ORDER = ("ceo", "unknown", "gpt", "prior", "auto", "external", "none")
TAGS = {"대표": "ceo", "GPT": "gpt", "선행": "prior", "자동": "auto", "외부": "external"}
TAG_RE = re.compile(r"\[대기:(대표|GPT|선행|자동|외부)\]")
EXT_WORD = re.compile(r"A1|OCI|토큰|DNS|Worker|접근|권한|PC 접속|계정|환경 변수|시크릿")
FMT = "%Y-%m-%dT%H:%M:%SZ"
REF_RE = re.compile(r"(?<![\w/.-])(?:([\w.-]+))?#(\d{1,5})\b")
URL_RE = re.compile(r"github\.com/%s/([\w.-]+)/pull/(\d+)" % OWNER)
HOLD_WORD = re.compile(r"뒤|이후|판정|전까지|동결|대기")
HOLD_TASK = re.compile(r"판정 뒤|뒤 승인|초기화 뒤")  # 날짜 칸이 비어도 할 일 글이 선행 조건을 말하면 대기
DATE_RE = re.compile(r"^(\d{4})-(\d\d)-(\d\d)$")


def _gh_pages(repo, state="open"):
    """저장소 열린 PR 전부(쪽 넘김). 못 읽거나 10쪽 넘으면 예외 → 호출 쪽이 '조회 실패'로 처리."""
    items = []
    for n in range(1, MAX_PAGES + 1):
        out = subprocess.run(["gh", "api", "-X", "GET", f"repos/{OWNER}/{repo}/pulls?state={state}&per_page=100&page={n}"],
                             capture_output=True, text=True, timeout=60)
        if out.returncode != 0:
            raise RuntimeError("gh 실패")
        got = json.loads(out.stdout)
        if not isinstance(got, list):
            raise RuntimeError("목록이 아님")
        items += got
        if len(got) < 100:
            return items
    raise RuntimeError("쪽 수 초과")


def collect(repos, fetch=_gh_pages):
    """→ (열린 PR 목록, 실패한 저장소 {이름: 이유}). 한 저장소 실패가 나머지를 막지 않는다."""
    prs, failed = [], {}
    for r in repos:
        try:
            for p in fetch(r):
                prs.append({"repo": r, "number": p["number"], "title": str(p.get("title") or ""), "url": p.get("html_url", ""),
                            "opened": str(p.get("created_at") or "")[:10], "draft": bool(p.get("draft")),
                            "head": str((p.get("head") or {}).get("sha") or ""), "mergeable_state": p.get("mergeable_state")})
        except Exception as e:  # noqa: BLE001 — 읽기 실패는 '조회 실패'로 남김
            failed[r] = type(e).__name__
    return prs, failed


def todo_refs(text, today):
    """todos.md 표 → {(저장소, 번호): {"when", "hold", "task"}}. 줄의 저장소 칸 기준 '#N' 과 PR 주소가 가리키는 PR.
    hold = 날짜가 아직 안 왔거나 '… 뒤' 같은 조건 글. '지금'·지난 날짜·'날짜 없음'은 hold 아님(대표가 볼 일)."""
    out = {}
    for ln in text.splitlines():
        if not ln.startswith("|") or ln.startswith("|---") or ln.startswith("| 날짜 |"):
            continue
        c = [x.strip() for x in ln.strip().strip("|").split("|")]
        if len(c) < 4:
            continue
        when, task, repo, ev = c[:4]
        refs = {(m.group(1), int(m.group(2))) for m in URL_RE.finditer(ev + " " + task)}
        if repo and re.fullmatch(r"[\w.-]+", repo):
            refs |= {(repo, int(m.group(2))) for m in REF_RE.finditer(task) if not m.group(1) or m.group(1) == repo}
        m = DATE_RE.match(when)
        if m:
            try:
                hold = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))).date() > today
            except ValueError:
                hold = False
        else:
            hold = (when not in ("지금", "날짜 없음") and bool(HOLD_WORD.search(when))) or bool(HOLD_TASK.search(task))
        tg = TAG_RE.search(task)
        tag = TAGS[tg.group(1)] if tg else ""
        for r in refs:
            prev = out.get(r)
            if prev is None or (prev["hold"] and not hold):  # 같은 PR 줄이 여럿이면 대표가 볼 일이 하나라도 있으면 우선
                out[r] = {"when": when, "hold": hold, "task": task[:80], "tag": tag}
    return out


def frozen_prs(freezes, today):
    """동결 명부(registry/freezes.json 의 items) 중 기간이 아직 안 끝났고 `prs: ["저장소#번호", …]` 로 대상을 구조화해 적은 것만 → {(저장소, 번호): 동결 이름}.
    대상을 글(scope)로만 적은 동결은 PR 에 붙이지 않는다(글 해석으로 권한·동결을 정하지 않음)."""
    out = {}
    for f in (freezes or {}).get("items", []) if isinstance(freezes, dict) else []:
        if not isinstance(f, dict) or not isinstance(f.get("prs"), list):
            continue
        until = f.get("until")
        if isinstance(until, str) and DATE_RE.match(until):
            y, m, d = (int(x) for x in until.split("-"))
            try:
                if datetime(y, m, d).date() < today:
                    continue
            except ValueError:
                continue
        for ref in f["prs"]:
            mm = re.fullmatch(r"([\w.-]+)#(\d{1,5})", str(ref))
            if mm:
                out[(mm.group(1), int(mm.group(2)))] = str(f.get("name") or f.get("id") or "")[:60]
    return out


def approvals(ledger_rows):
    """승인 원장 줄 → {(저장소, 번호): 마지막 승인 줄}. 대상은 'repo#N' 모양만 인정.
    사용자 승인으로 인정하는 줄 = actor 가 user 이고 provenance 가 chat_cited 인 줄뿐. AI 권고(actor=ai)·출처 모를 줄은 승인이 아니다(advice_only 로 따로)."""
    last = {}
    for r in ledger_rows or []:
        if not isinstance(r, dict) or r.get("kind") != "승인" or r.get("actor") != "user" or r.get("provenance") != "chat_cited":
            continue
        m = re.fullmatch(r"([\w.-]+)#(\d{1,5})", str(r.get("target") or ""))
        if not m:
            continue
        key = (m.group(1), int(m.group(2)))
        if key not in last or _order(r) >= _order(last[key]):
            last[key] = r
    return last


def _order(r):
    sq = r.get("seq")
    return (sq if type(sq) is int else -1, str(r.get("at", "")))


def gate_check(ledger_rows, a, head, now):
    """실행 관문과 같은 원장 검사(ledger.check_rows)를 비용 0 으로 돌려 → (통과, 이유). 화면의 '승인됨' 은 이걸 통과한 줄만.
    같은 원문 id 재사용·정정·복원 앞 승인·형식 불량·짧은 SHA·SHA 불일치·만료·AI 권고는 관문이 막으므로 화면도 승인으로 안 본다."""
    try:
        import ledger
        return ledger.check_rows(ledger_rows, str(a.get("task") or ""), str(a.get("target") or ""), str(head or ""), now, 0)
    except Exception as e:  # noqa: BLE001 — 못 읽으면 승인으로 안 봄
        return False, f"원장 검사 오류 ({type(e).__name__})"


def advice_only(ledger_rows):
    """승인으로 인정 안 되는 원장 '승인' 줄(AI 권고 등)이 가리키는 PR 집합 — 화면에 '승인 아님' 으로만 표시."""
    out = set()
    for r in ledger_rows or []:
        if isinstance(r, dict) and r.get("kind") == "승인" and not (r.get("actor") == "user" and r.get("provenance") == "chat_cited"):
            m = re.fullmatch(r"([\w.-]+)#(\d{1,5})", str(r.get("target") or ""))
            if m:
                out.add((m.group(1), int(m.group(2))))
    return out


def _assurance(a):
    try:
        import ledger
        return ledger.assurance_of(a)
    except Exception:  # noqa: BLE001
        return "UNKNOWN"


def _parse(s):
    try:
        return datetime.strptime(str(s), FMT).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def wait_kind(group, t, gpt_rev, gpt_pend, head):
    """행의 상세 상태(group) → 대기 5종 + 분류 안 됨. 원장 사실(승인됨·만료·거절)이 먼저, 그 다음 '내가 할 일' 줄의 [대기:…] 꼬리표,
    그 다음 구조화된 근거(GPT 회신·요청, 동결, 초안). 근거가 없으면 unknown — 추측으로 대표 결정에 넣지 않는다."""
    if group == "approved":
        return "auto", "승인됨 → 실행 관문이 처리"
    if group == "expired":
        return "ceo", "승인 무효 → 대표 재승인 필요"
    if group == "rejected":
        return "none", "거절됨"
    if group == "failed":
        return "external", "조회 실패(권한·환경 확인)"
    if t is not None and t.get("tag"):
        return t["tag"], "할 일 표 꼬리표 [대기:…]"
    if gpt_rev is not None and gpt_rev.get("verdict") in ("HOLD", "NO-GO") and _same(gpt_rev.get("sha"), head):
        return "prior", "GPT HOLD(이 HEAD) → 수정 뒤 재검토"
    if gpt_pend is not None:
        return "gpt", "GPT 검토 요청 회신 전" + ("" if _same(gpt_pend.get("sha"), head) else " (요청 SHA≠현재 HEAD, 재요청 필요)")
    if group == "decide":
        return "ceo", "대표 결정 필요"
    if group == "hold":
        return ("external", "외부 환경·권한 조건") if t is not None and EXT_WORD.search(t.get("task", "") + t.get("when", "")) else ("prior", "동결·선행 조건")
    if group == "working":
        return "prior", "초안·수정 중"
    return "unknown", "대표 결정인지 근거가 없음"


def _same(a, b):
    a, b = str(a or "").lower(), str(b or "").lower()
    return bool(a) and bool(b) and len(a) >= 7 and (a == b or (len(a) < 40 and b.startswith(a)))


def build(prs, failed, todos_text="", ledger_rows=None, cards=None, now=None, freezes=None, gpt=None):
    """→ {rows, summary, complete, at}. rows 는 열린 PR 마다 1줄 + 조회 실패 저장소마다 1줄."""
    now = now or datetime.now(timezone.utc)
    todos = todo_refs(todos_text, now.astimezone(timezone(timedelta(hours=9))).date())
    appr = approvals(ledger_rows)
    advice = advice_only(ledger_rows)
    held = frozen_prs(freezes, now.astimezone(timezone(timedelta(hours=9))).date())
    req = {}
    for c in cards or []:
        if isinstance(c, dict) and c.get("state") == "REQUEST_ONLY":
            req[(c.get("repo"), c.get("number"))] = c
    rows = []
    for p in sorted(prs, key=lambda x: (x["repo"], x["number"])):
        key = (p["repo"], p["number"])
        t, a, c = todos.get(key), appr.get(key), req.get(key)
        flags = []
        if p.get("mergeable_state") == "dirty":
            flags.append("충돌")
        if "승인" in p["title"]:
            flags.append("제목에 승인(참고만)")
        if key in advice:
            flags.append("원장에 AI 권고 줄 있음(승인 아님)")
        sources = []
        if a is not None:
            sources.append("승인 원장")
            if a.get("decision") == "거절":
                group, why = "rejected", "원장: 거절"
            elif a.get("decision") == "보류":
                group, why = "hold", "원장: 보류(사용자 결정)"
            elif a.get("decision") == "승인":
                ok, gwhy = gate_check(ledger_rows, a, p["head"], now)
                if ok:
                    group, why = "approved", "원장 검사 통과(실행 관문과 같은 검사) — 실행은 별도 관문"
                    if _assurance(a) != "VERIFIED":
                        flags.append("서명 없음(채팅 인용만)")
                elif "실행 중" in gwhy or "이미 완료" in gwhy:
                    group, why = "approved", "승인됨 · " + gwhy
                    flags.append("실행 중·완료 기록")
                else:
                    group, why = "expired", "승인 무효·재승인 필요: " + gwhy
            else:
                group, why = "unclassified", "원장 결정 값을 못 읽음"
        elif key in held:
            group, why = "hold", f"동결: {held[key]}"
            sources.append("동결 명부")
        elif t is not None and t["hold"]:
            group, why = "hold", f"할 일 표: {t['when']}"
            sources.append("내 할 일")
        elif p["draft"]:
            group, why = "working", "초안 PR"
            sources.append("PR 메타")
        elif t is not None or c is not None:
            group = "decide"
            why = ("할 일 표: " + t["when"]) if t else "화면 결정 요청 접수(효력 0, 채팅 결정 대기)"
            sources += (["내 할 일"] if t else []) + (["요청 카드"] if c else [])
        else:
            group, why = "unclassified", "승인 필요 여부를 정하는 근거 없음 → 대표 확인"
            sources.append("PR 메타")
        if c is not None and "요청 카드" not in sources:
            sources.append("요청 카드")
        gk = f"{p['repo']}#{p['number']}"
        wk, wwhy = wait_kind(group, t, ((gpt or {}).get("rows") or {}).get(gk), ((gpt or {}).get("pending") or {}).get(gk), p["head"])
        rows.append({"repo": p["repo"], "number": p["number"], "title": p["title"][:100], "url": p["url"], "opened": p["opened"],
                     "head": p["head"], "group": group, "state": LABEL[group], "why": why, "flags": flags, "sources": sources,
                     "request": (c or {}).get("decision") or "", "wait": wk, "wait_label": WAIT[wk], "wait_why": wwhy})
    for r, why in sorted(failed.items()):
        rows.append({"repo": r, "number": 0, "title": "열린 PR 목록을 못 읽음", "url": "", "opened": "", "head": "", "group": "failed",
                     "state": LABEL["failed"], "why": why, "flags": [], "sources": [], "request": "",
                     "wait": "external", "wait_label": WAIT["external"], "wait_why": "조회 실패(권한·환경 확인)"})
    rows.sort(key=lambda x: (GROUPS.index(x["group"]), x["repo"], x["number"]))
    summary = {g: sum(1 for x in rows if x["group"] == g) for g in GROUPS}
    waits = {k: sum(1 for x in rows if x["wait"] == k) for k in WAIT_ORDER}
    return {"at": now.strftime(FMT), "complete": not failed, "failed": sorted(failed), "open_prs": len(prs), "rows": rows,
            "summary": summary, "waits": waits, "effect": "none"}


def waiting(row):
    """기존 waiting_approval 칸에 넣을 값: 대표가 볼 일(지금 결정·분류 안 됨)이면 True."""
    return row.get("wait") in ("ceo", "unknown")  # 🔴 대표 결정 + 분류 안 됨만. GPT·선행·자동·외부 대기는 AI 내부 업무 대기


def merge_into_prs(prs_data, model):
    """build.py 가 만든 prs 자료에 공통 읽기 모델을 덮어 씀: 같은 PR 은 waiting_approval 을 모델 기준으로, 모델에만 있는 열린 PR 은 추가.
    모델이 불완전하면(조회 실패) 옛 칸은 그대로 두고 모델 쪽 실패 줄만 덧붙이지 않음(화면의 모델 카드가 실패를 보임)."""
    by = {(r["repo"], r["number"]): r for r in model["rows"] if r["number"]}
    out, seen = [], set()
    for p in prs_data or []:
        k = (p.get("repo"), p.get("number"))
        r = by.get(k)
        if r is None:
            if model["complete"]:
                continue  # 모델은 완전하고 열린 PR 에 없음 = 이미 닫힘·머지 → 옛 자료의 낡은 줄 제거
            out.append(p)
            continue
        seen.add(k)
        out.append({**p, "waiting_approval": waiting(r), "aq_group": r["group"], "aq_state": r["state"], "aq_why": r["why"], "aq_wait": r["wait"],
                    "head": r["head"] or p.get("head", ""), "draft": bool(p.get("draft")) or r["group"] == "working"})
    for k, r in by.items():
        if k not in seen:
            out.append({"repo": r["repo"], "number": r["number"], "title": r["title"], "url": r["url"], "opened": r["opened"], "head": r["head"],
                        "waiting_approval": waiting(r), "draft": r["group"] == "working", "note": "", "no_button": False, "due": "급하지 않음",
                        "aq_group": r["group"], "aq_state": r["state"], "aq_why": r["why"], "aq_wait": r["wait"]})
    return out


def split_scope_skipped(failed, live):
    """못 읽은 저장소(failed: 이름→이유) 중 명부에 read:false·비공개로 적힌 것만 '토큰 범위 밖' 목록으로 옮긴다.
    → (남은 failed, 정렬된 skipped 이름). 명부에 read:true 이거나 공개인 저장소의 실패는 그대로 failed (조용히 빠지지 않음)."""
    out = {n: why for n, why in failed.items()}
    skipped = sorted(n for n in out if any(r["name"] == n and r.get("read") is False and r.get("visibility") != "public" for r in live))
    for n in skipped:
        out.pop(n)
    return out, skipped


def model(now=None):
    """실제 자료로 모델을 만든다 (gh·보관함 읽기). 일부 못 읽어도 읽은 만큼 + 실패 표시. 요청 카드는 못 읽으면 requests_ok=False."""
    import registry
    reg = registry.load()
    live = [r for r in registry.repos(reg) if r.get("status") != "archived"]
    names = [r["name"] for r in live]
    prs, failed = collect(names)
    # 명부 read:false 비공개 저장소는 게시 토큰(HQ_READ_TOKEN) 범위 밖일 수 있음 → 못 읽으면 '조회 실패'(목록 불완전) 대신 '토큰 범위 밖'으로
    # 따로 적는다. 단 지우지 않는다: 이름은 scope_skipped 로 남고 화면 요약줄이 항상 '토큰 범위 밖 N개(이름)' 으로 보여 준다 (12-24 재설계,
    # 12-21 첫 패치는 화면 표시가 없어 그 저장소의 승인 대기 PR 이 조용히 빠질 수 있었음).
    failed, skipped = split_scope_skipped(failed, live)
    led, led_status = [], "UNREADABLE"
    try:
        import orders_view
        led, st = orders_view.ledger_snapshot(orders_view.ledger.PATH)
        led_status = st["status"]
    except Exception:  # noqa: BLE001
        led, led_status = [], "UNREADABLE"
    cards, req_ok = [], True
    try:
        import decisions_web
        cards = decisions_web.cards(decisions_web.fetch_issues(), repos={r["name"] for r in registry.repos(reg)})
    except BaseException:  # noqa: BLE001 — fetch_issues 는 SystemExit 로 실패를 알림
        cards, req_ok = [], False
    todos = (HERE / "todos.md").read_text(encoding="utf-8") if (HERE / "todos.md").exists() else ""
    try:
        freezes = json.loads((HERE.parent / "registry" / "freezes.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        freezes = None
    try:
        import gpt_reviews
        gpt = gpt_reviews.load()
    except Exception:  # noqa: BLE001 — 못 읽으면 GPT 대기 판정만 빠짐(대표 결정으로 올리지 않고 근거 없음 = unknown 쪽으로)
        gpt = None
    m = build(prs, failed, todos, led, cards, now=now, freezes=freezes, gpt=gpt)
    m["requests_ok"] = req_ok
    m["ledger"] = led_status
    m["scope_repos"] = len(names)
    m["scope_skipped"] = skipped  # 화면은 '토큰 범위 밖 N개' 로만 (page.html 은 이 칸이 없으면 무시)
    return m


def main():
    print(json.dumps(model(), ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
