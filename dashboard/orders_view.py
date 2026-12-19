"""지시 진행·결과 통합 목록 (읽기 모델). 읽기만 하고 아무것도 쓰지 않는다.

orders.jsonl(지시 큐) + ledger.jsonl(작업 기록판)을 지시 id(o…) 하나로 묶어 화면 한 목록으로 만든다.
- 이슈 번호는 지시 id 끝 4자('g'+36진수 3자리)에서 되살린다 → 이슈 번호·o… id·원장 ref 가 한 id 로 맞물림(G4).
- 답은 '답/추천/변화' 세 칸으로 풀고, 승인 필요 지시는 구조화된 approval 칸으로 내린다(G5).
- approval.effect 는 항상 "none": 이 목록의 어떤 칸도 승인·실행의 근거가 아니다(승인 효력은 채팅 결정 카드·서명 경로뿐).
- 원장 마지막 상태와 지시 큐 상태가 다르면 drift 로 표시한다(지어내지 않고 어긋남을 그대로 보임).

실행:
  python dashboard/orders_view.py            # 최근 지시 목록 (JSON, 보관함은 HQ_INBOX 또는 옆 폴더 ai-hq-inbox)
  python dashboard/orders_view.py --all      # 끝난 지시 숨김(24시간) 해제
"""
import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ledger  # noqa: E402
import orders  # noqa: E402

ANSWER_RE = re.compile(r"^(답|추천|변화|링크)\s*:\s*(.*)$")  # orders.format_answer 가 쓰는 네 칸과 같게
FIELD = {"답": "reply", "추천": "rec", "변화": "change", "링크": "link"}
TITLE_MAX = 60
# 같은 초에 찍힌 줄은 원장이 키 해시순으로 덧붙여 순서가 뒤집힐 수 있음(실측 3건) → 같은 시각이면 진행 순서로 정렬
CHAT_KINDS = ("지시", "승인", "실행")
RANK = {"RECEIVED": 0, "QUEUED": 1, "RUNNING": 2, "AWAITING_APPROVAL": 3, "BLOCKED": 3, "COMPLETED": 3, "CANCELLED": 3}


def issue_of(oid):
    """지시 id 끝 4자가 'g'+36진수 3자리면 이슈 번호, 아니면 None."""
    if not isinstance(oid, str) or not orders.ID_RE.match(oid) or oid[-4] != "g":
        return None
    try:
        n = int(oid[-3:], 36)
    except ValueError:
        return None
    return n if n > 0 else None


def parse_answer(answer):
    """'답: …\\n추천: …\\n변화: …' → {reply, rec, change, link}. 칸 머리말이 없으면 전체를 reply 로."""
    out = {"reply": "", "rec": "", "change": "", "link": ""}
    cur = None
    for line in str(answer or "").splitlines():
        m = ANSWER_RE.match(line.strip())
        if m:
            cur = FIELD[m.group(1)]
            out[cur] = m.group(2).strip()
        elif cur and line.strip():
            out[cur] = (out[cur] + " " + line.strip()).strip()
    if not any(out[k] for k in ("reply", "rec", "change")) and str(answer or "").strip() and not out["link"]:
        out["reply"] = str(answer).strip()
    if out["link"]:  # 명시한 링크 칸이 우선. 모양이 https 주소 하나가 아니면 본문 첫 주소로
        m = ledger.URL_RE.fullmatch(out["link"])
        out["link"] = m.group(0) if m else ""
    if not out["link"]:
        m = ledger.URL_RE.search(str(answer or ""))
        if m:
            out["link"] = m.group(0)
    return out


def _approval(order, ans):
    """승인 필요 지시만. 효력 0: 요청을 보여 줄 뿐 승인하지 않는다."""
    if order["status"] != "승인 필요":
        return None
    return {"required": True, "effect": "none", "where": "채팅 결정 카드", "what": ans["reply"], "recommend": ans["rec"],
            "impact": ans["change"], "link": ans["link"]}


def build(order_rows, ledger_rows):
    """order_rows = orders.current(), ledger_rows = ledger.read() 중 정상 줄. → 최신순 목록"""
    by_ref, chat_ref = {}, {}
    for r in ledger_rows:
        if not isinstance(r.get("ref"), str):
            continue
        if r.get("kind") == "지시":
            by_ref.setdefault(r["ref"], []).append(r)
        if r.get("kind") in CHAT_KINDS:  # 채팅 지시의 승인·실행 줄도 같은 ref 로 이어져야 끝난 지시가 '접수'에 멈춰 보이지 않음
            chat_ref.setdefault(r["ref"], []).append(r)
    items = []
    same = {}  # 같은 글(공백 무시)로 들어온 지시 id 들 — 막지 않고 '중복 의심' 표시만 (다른 이슈로 같은 지시를 두 번 낸 경우)
    for o in order_rows:
        key = " ".join(str(o.get("text") or "").split())
        if key:
            same.setdefault(key, []).append(o["id"])
    for o in order_rows:
        oid = o["id"]
        tl = sorted(by_ref.get(oid, []), key=lambda r: (r.get("at", ""), RANK.get(r.get("state"), 9), r.get("seq", 0)))
        ans = parse_answer(o.get("answer"))
        want = ledger.ORDER_STATE.get(o["status"])
        last = tl[-1]["state"] if tl else None
        n_issue = issue_of(oid)
        flags = []
        if last is not None and last != want:
            flags.append("drift")  # 원장 마지막 상태 ≠ 지시 큐 상태 (원장 동기화 전일 수 있음)
        if not tl:
            flags.append("no_ledger")
        if n_issue is not None and isinstance(o.get("issue"), int) and o["issue"] != n_issue:
            flags.append("issue_mismatch")
        if len(same.get(" ".join(str(o.get("text") or "").split()), [])) > 1:
            flags.append("dup_suspect")
        title = " ".join(str(o.get("text") or "").split())[:TITLE_MAX]
        items.append({"id": oid, "issue": o.get("issue", n_issue), "title": title, "status": o["status"], "state": want,
                      "at": o.get("at", ""), "updated": o.get("updated", ""), "source": o.get("source", ""),
                      "timeline": [{"at": r.get("at", ""), "state": r.get("state", ""), "seq": r.get("seq")} for r in tl],
                      "answer": ans, "approval": _approval(o, ans), "flags": flags})
    known = {o["id"] for o in order_rows}
    for ref in by_ref:  # 채팅으로 낸 지시는 지시 큐에 없고 원장에만 있음 → 같은 목록에 '채팅(원장)'으로 보임
        if ref in known:
            continue
        tl = sorted(chat_ref[ref], key=lambda r: (r.get("at", ""), RANK.get(r.get("state"), 9), r.get("seq", 0)))
        last = tl[-1]
        items.append({"id": ref, "issue": None, "title": str(sorted(by_ref[ref], key=lambda r: r.get("seq", 0))[0].get("note", ""))[:TITLE_MAX], "status": last.get("label", ""),
                      "state": last.get("state", ""), "at": tl[0].get("at", ""), "updated": last.get("at", ""),
                      "source": "채팅(원장)", "timeline": [{"at": r.get("at", ""), "state": r.get("state", ""), "seq": r.get("seq")} for r in tl],
                      "answer": parse_answer(last.get("note")) if last.get("state") != "RECEIVED" and last.get("kind") == "지시" else parse_answer(""),
                      "approval": None, "flags": []})
    items.sort(key=lambda i: i["at"], reverse=True)
    return items


LIVE_STATES = {"RECEIVED", "QUEUED", "RUNNING"}


def _visible(items, now):
    """표시 필터는 전체 목록을 만든 '뒤' 마지막에 건다 (먼저 걸면 숨긴 지시가 원장 줄 때문에 '채팅(원장)'으로 되살아남).
    진행 중(대기·처리 중·원장 RECEIVED/QUEUED/RUNNING)은 계속 보이고 끝난 것은 orders.KEEP_HOURS 뒤 숨김."""
    live = [i for i in items if i["status"] in orders.OPEN or i["state"] in LIVE_STATES]
    ended = [i for i in items if i not in live]
    return sorted(live + orders.visible(ended, now=now), key=lambda i: i["at"], reverse=True)


def ledger_snapshot(lp):
    """원장을 한 번 읽어 같은 줄들로 사슬을 검증한다. → (정상 줄들, {"status": OK|EMPTY|MISSING|BROKEN|UNREADABLE, "broken_at": 줄 번호})
    정상(OK·EMPTY)이 아니면 정상 줄들은 빈 목록: 손상된 원장의 줄을 정상처럼 보이지 않게 한다. 원장은 읽기만(재정렬·수정 0)."""
    if not Path(lp).exists():
        return [], {"status": "MISSING", "broken_at": 0}
    try:
        rows = ledger.read(lp)
    except OSError:
        return [], {"status": "UNREADABLE", "broken_at": 0}
    if not rows:
        return [], {"status": "EMPTY", "broken_at": 0}
    ok, _, _, bad = ledger._verify_rows(rows)
    if not ok:
        return [], {"status": "BROKEN", "broken_at": bad}
    return rows, {"status": "OK", "broken_at": 0}


def load(show_all=False, orders_path=None, ledger_path=None, now=None):
    op, lp = orders_path or orders.PATH, ledger_path or ledger.PATH
    lrows, lstat = ledger_snapshot(lp)
    items = build(orders.current(op), lrows)
    if lstat["status"] not in ("OK", "EMPTY"):  # 원장 미검증: 지시 큐 데이터는 출처와 함께 보이되 원장 기반 상태·완료 확정은 안 함
        for i in items:
            i["flags"] = i["flags"] + ["ledger_unverified"]
    if not show_all:
        items = _visible(items, now)
    return {"at": (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ"), "items": items, "ledger": lstat,
            "note": "읽기 전용 목록. 승인·실행의 근거가 아님"}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true")
    a = ap.parse_args(argv)
    print(json.dumps(load(a.all), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
