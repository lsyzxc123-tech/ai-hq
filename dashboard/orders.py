"""대시보드 '본사에 지시' 큐 (비공개 보관함 ai-hq-inbox 의 orders.jsonl, 한 줄씩 덧붙임 — 지시마다 마지막 줄이 현재 상태).

ai-hq 는 공개 저장소라 지시·답 글을 여기에 두지 않는다. 보관함 위치 = 환경 변수 HQ_INBOX (없으면 ai-hq 옆 폴더 ai-hq-inbox).

줄 모양: {"id", "at", "status", "text", "answer", "source"}
- 사이트 '보내기' → hq-order.yml → `add`   (status 대기)
- 사이트 '취소'   → hq-order.yml → `cancel` (대기일 때만)
- 도메인 사이트(hq.<자체 도메인>) '보내기' → 비공개 보관함 GitHub 이슈 새 글 화면 → 사용자가 직접 등록 → 예약 작업이 `import-issues` (status 대기)
  (사이트는 아무것도 보내지 않고 토큰도 없다. 권한 근거 = GitHub 로그인한 계정 주인이 쓴 이슈. Cloudflare Access 로그인은 근거 아님)
- 예약 작업(Claude) → `start` (처리 중) → `done` / `need` (승인 필요) / `block` (막힘)
처리 순서·금지 작업은 dashboard/지시처리.md.

실행:
  python dashboard/orders.py add <id> --text-env ORDER_TEXT
  python dashboard/orders.py cancel <id>
  python dashboard/orders.py pending          # 대기 지시 수 (0 이면 예약 작업이 바로 끝냄)
  python dashboard/orders.py show             # 현재 상태 전부 (JSON)
  python dashboard/orders.py import-claude < docs.json   # claude.ai 쪽 지시 목록([{id,at,text,status,answer}])을 보관함으로 합침 (없는 것 추가, 취소 반영)
  gh api "repos/<주인>/ai-hq-inbox/issues?state=all&per_page=100" | python dashboard/orders.py import-issues   # 도메인 지시(이슈)를 보관함으로 합침
  python dashboard/issue_reply.py import | reply   # 위 두 단계를 셸 없이 쪽 넘김까지 (이슈 받아 합치기 / 끝난 지시 회신 댓글·닫기)
  python dashboard/orders.py reap             # 처리 중이 30분 넘은 지시를 대기로 되돌림 (2번 되돌린 뒤에도 멈추면 막힘). 회차 맨 처음에 돌림
  python dashboard/orders.py start <id>
  python dashboard/orders.py done|need|block <id> --reply "답(1~3줄)" --rec "추천(1줄)" --change "변한 것(1~2줄)" [--link https://...]
"""
import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hiddenscan  # noqa: E402

INBOX = Path(os.environ.get("HQ_INBOX") or Path(__file__).resolve().parent.parent.parent / "ai-hq-inbox")
PATH = INBOX / "orders.jsonl"
ID_RE = re.compile(r"^o[0-9]{14}[a-z0-9]{4}$")  # o + YYYYMMDDHHMMSS(UTC) + 임의 4자
MAX_TEXT = 2000
MAX_ANSWER = 4000
# 지시 답은 세 칸으로 고정 (화면에 그대로 세 줄로 보임): 답 1~3줄 · 추천 1줄 · 변한 것 1~2줄 + 링크 하나(선택). 긴 근거는 쓰지 않고 PR·문서 링크로
LIMITS = {"reply": (3, 240), "rec": (1, 120), "change": (2, 200)}  # (최대 줄 수, 최대 글자 수)
LABELS = {"reply": "답", "rec": "추천", "change": "변화", "link": "링크"}
STATES = {"대기", "처리 중", "완료", "승인 필요", "막힘", "취소"}
OPEN = {"대기", "처리 중"}
# 도메인 지시 = 보관함 GitHub 이슈. 계정 주인이 쓴 것 + (라벨 hq-order 또는 제목 '[지시]' 로 시작) 만 받는다
OWNER = os.environ.get("HQ_OWNER", "lsyzxc123-tech")
ISSUE_LABEL = "hq-order"
ISSUE_PREFIX = "[지시]"
ISSUE_SOURCE = "도메인(GitHub 이슈)"
MAX_ISSUE = 36 ** 3 - 1  # id 끝 4자 = 'g' + 이슈 번호 36진수 3자리
CMD_STATE = {"start": "처리 중", "done": "완료", "need": "승인 필요", "block": "막힘"}


class OrderError(ValueError):
    pass


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def clean(text, limit):
    """줄바꿈·탭만 남기고 제어 문자 제거, 길이 제한."""
    if hiddenscan.invisible_only(text):
        raise OrderError("보이지 않는 글자(제로폭·방향 제어·태그 문자)가 들어 있음")
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", str(text or "")).replace("\r\n", "\n").strip()
    if len(text) > limit:
        raise OrderError(f"글자 수 {len(text)} > {limit}")
    return text


def read(path=PATH):
    rows = []
    if path.exists():
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except (json.JSONDecodeError, RecursionError):  # 깊게 중첩된 줄(RecursionError)도 그 줄만 건너뜀
                print(f"orders.jsonl {n}번째 줄을 읽지 못해 건너뜀", file=sys.stderr)
                continue
            if isinstance(row, dict):
                rows.append(row)
            else:
                print(f"orders.jsonl {n}번째 줄이 객체가 아니라 건너뜀", file=sys.stderr)  # [] 나 숫자 한 줄이 회차 전체를 죽이지 않게
    return rows


def current(path=PATH):
    """지시마다 마지막 줄. 처음 보낸 글(text)·보낸 시각(at)은 첫 줄에서, 나머지는 마지막 줄에서."""
    first, last = {}, {}
    for r in read(path):
        oid = r.get("id")
        if not isinstance(oid, str) or not ID_RE.match(oid) or not isinstance(r.get("status"), str) or r["status"] not in STATES:
            continue
        first.setdefault(oid, r)
        last[oid] = r
    out = []
    for oid, r in last.items():
        f = first[oid]
        out.append({"id": oid, "at": f.get("at", ""), "text": f.get("text", ""), "status": r["status"],
                    "answer": r.get("answer", "") if r is not f else "", "updated": r.get("at", ""),
                    "source": r.get("source", ""), **({"issue": f["issue"]} if isinstance(f.get("issue"), int) else {})})
    return sorted(out, key=lambda o: o["at"], reverse=True)


KEEP_HOURS = 24  # 끝난 지시(완료·승인 필요·막힘·취소)는 마지막 갱신 뒤 이만큼만 화면에 둔다. 대기·처리 중은 계속 보임


def visible(rows, now=None, hours=KEEP_HOURS):
    """화면에 보일 지시만. 지워지는 게 아니라 안 보일 뿐 — 보관함 orders.jsonl 에는 그대로 남는다."""
    now = now or datetime.now(timezone.utc)
    out = []
    for o in rows:
        if o["status"] in OPEN:
            out.append(o)
            continue
        try:
            t = datetime.strptime(o.get("updated") or o["at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if (now - t).total_seconds() <= hours * 3600:
            out.append(o)
    return out


def format_answer(reply, rec, change, link=""):
    """세 칸 답 → 저장용 글 ("답: …\n추천: …\n변화: …\n링크: …"). 칸마다 줄·글자 제한을 넘으면 거부 (줄여서 다시)."""
    out = []
    for key, val in (("reply", reply), ("rec", rec), ("change", change)):
        val = clean(val, 10_000).strip()
        lines = [l for l in val.split("\n") if l.strip()]
        max_lines, max_chars = LIMITS[key]
        if not lines:
            raise OrderError(f"{LABELS[key]} 칸이 비었음")
        if len(lines) > max_lines or len(val) > max_chars:
            raise OrderError(f"{LABELS[key]} 칸은 {max_lines}줄·{max_chars}자 이내 (지금 {len(lines)}줄·{len(val)}자)")
        if any(re.match(r"^(답|추천|변화|링크):", l.strip()) for l in lines):
            raise OrderError("칸 안 줄이 라벨(답:·추천:·변화:·링크:)로 시작하면 안 됨")
        out.append(f"{LABELS[key]}: " + "\n".join(l.strip() for l in lines))
    link = (link or "").strip()
    if link:
        if not re.fullmatch(r"https://[^\s<>\"']{4,200}", link):
            raise OrderError("링크는 https:// 주소 하나, 200자 이내")
        out.append(f"{LABELS['link']}: {link}")
    return "\n".join(out)


def _append(row, path=PATH):
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def add(oid, text, path=PATH, source="사이트"):
    if not ID_RE.match(oid or ""):
        raise OrderError("지시 id 모양이 이상함")
    text = clean(text, MAX_TEXT)
    if not text:
        raise OrderError("지시 내용이 비었음")
    if any(o["id"] == oid for o in current(path)):
        raise OrderError("이미 있는 지시 id")  # 같은 버튼이 두 번 눌려도 한 번만
    _append({"id": oid, "at": now(), "status": "대기", "text": text, "answer": "", "source": source}, path)


def set_state(oid, status, answer="", path=PATH, source="Claude"):
    if status not in STATES:
        raise OrderError("상태 값이 이상함")
    cur = {o["id"]: o for o in current(path)}.get(oid)
    if not cur:
        raise OrderError("없는 지시 id")
    if cur["status"] not in OPEN:
        raise OrderError(f"이미 끝난 지시 ({cur['status']})")
    if status == "취소" and cur["status"] != "대기":
        raise OrderError("처리가 시작된 지시는 취소할 수 없음")
    _append({"id": oid, "at": now(), "status": status, "text": "", "answer": clean(answer, MAX_ANSWER), "source": source}, path)


def import_claude(docs, path=PATH):
    """claude.ai 대시보드 저장 칸의 지시를 보관함(원본)으로 합친다. 없는 id 는 처음 보낸 시각 그대로 추가,
    claude.ai 에서 취소한 것(보관함엔 대기)은 취소로 덧붙임. 그 밖의 상태는 보관함이 원본이라 건드리지 않는다. → (추가 수, 취소 수)"""
    added = cancelled = 0
    for d in docs if isinstance(docs, list) else []:  # 목록이 아니거나 객체가 아닌 항목·상태가 문자열이 아닌 항목은 그 항목만 건너뜀 (한 줄이 가져오기 전체를 죽이지 않게)
        if not isinstance(d, dict):
            continue
        oid, text, status = d.get("id"), d.get("text", ""), d.get("status")
        if not isinstance(oid, str) or not ID_RE.match(oid) or not isinstance(status, str) or status not in STATES:
            continue
        cur = {o["id"]: o for o in current(path)}.get(oid)
        if cur is None:
            text = clean(text, MAX_TEXT)
            at = str(d.get("at", ""))[:19] + "Z"
            if not text or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", at):
                continue
            _append({"id": oid, "at": at, "status": "대기", "text": text, "answer": "", "source": "claude.ai"}, path)
            added += 1
            cur = {"status": "대기"}
        if status == "취소" and cur["status"] == "대기":
            _append({"id": oid, "at": now(), "status": "취소", "text": "", "answer": "사용자가 취소", "source": "claude.ai"}, path)
            cancelled += 1
    return added, cancelled


def _b36(n, width):
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    out = ""
    while n:
        n, r = divmod(n, 36)
        out = digits[r] + out
    return out.rjust(width, "0")


def issue_order_id(issue):
    """이슈 → 지시 id (기존 모양 o+14자리+4자 그대로, 끝 4자 = 'g'+번호 36진수). 같은 이슈는 늘 같은 id → 두 번 들어오지 않음."""
    n, at = issue.get("number"), str(issue.get("created_at", ""))
    if not isinstance(n, int) or not 0 < n <= MAX_ISSUE or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", at):
        return None
    return "o" + re.sub(r"\D", "", at) + "g" + _b36(n, 3)


def is_owner_order(issue, owner=OWNER):
    """받을 이슈인지. PR 이 아니고, 쓴 사람이 계정 주인(login 일치 + author_association OWNER), 라벨 hq-order 또는 제목 '[지시]'."""
    if not isinstance(issue, dict) or "pull_request" in issue:
        return False
    user = issue.get("user") if isinstance(issue.get("user"), dict) else {}
    if user.get("login") != owner or user.get("type", "User") != "User" or issue.get("author_association") != "OWNER":
        return False
    labels = {l.get("name") for l in issue.get("labels") or [] if isinstance(l, dict)}
    return ISSUE_LABEL in labels or str(issue.get("title", "")).startswith(ISSUE_PREFIX)


def issue_text(issue):
    title = str(issue.get("title", "")).strip()
    if title.startswith(ISSUE_PREFIX):
        title = title[len(ISSUE_PREFIX):].strip()
    body = re.sub(r"\n*요청 id: o[0-9]{14}[a-z0-9]{4}\s*$", "", str(issue.get("body") or "").replace("\r\n", "\n")).strip()  # Worker 가 붙인 중복 방지 줄
    if body and title and body.replace("\r\n", "\n").split("\n", 1)[0].strip().startswith(title.rstrip("…")):
        return body  # 사이트가 만든 이슈: 제목 = 본문 첫 줄 앞부분 → 본문만
    return "\n".join(x for x in (title, body) if x)


def import_issues(issues, path=PATH, owner=OWNER):
    """보관함 GitHub 이슈(도메인 지시) → orders.jsonl. 계정 주인 것만, 없는 id 는 이슈 쓴 시각으로 '대기' 추가,
    대기인데 이슈가 닫혔으면 취소. 글이 규칙(길이·숨은 글자)에 걸리면 내용 없이 '막힘' 으로 넣어 회신·닫기로 끝낸다.
    그 밖의 상태는 보관함이 원본이라 건드리지 않는다. 주인 아닌 이슈는 읽지도 답하지도 않는다. → (추가 수, 취소 수, 막힘 수)"""
    added = cancelled = blocked = 0
    for it in issues:
        if not is_owner_order(it, owner):
            continue
        oid = issue_order_id(it)
        if not oid:
            continue
        cur = {o["id"]: o for o in current(path)}.get(oid)
        if cur is None:
            if it.get("state") != "open":
                continue  # 처리 전에 닫은 이슈는 들이지 않는다
            try:
                text, why = clean(issue_text(it), MAX_TEXT), ""
                if not text:
                    why = "지시 내용이 비었음"
            except OrderError as e:
                text, why = "", str(e)
            row = {"id": oid, "at": it["created_at"], "status": "대기", "text": text or "(지시 글 거부)", "answer": "",
                   "source": ISSUE_SOURCE, "issue": it["number"]}
            _append(row, path)
            if why:
                _append({"id": oid, "at": now(), "status": "막힘", "text": "",
                         "answer": f"답: 지시 글을 받지 않음 ({why[:120]})\n추천: 글을 고쳐 새 이슈로 다시 보내기\n변화: 없음",
                         "source": ISSUE_SOURCE}, path)
                blocked += 1
            else:
                added += 1
        elif it.get("state") == "closed" and cur["status"] == "대기":
            _append({"id": oid, "at": now(), "status": "취소", "text": "", "answer": "사용자가 이슈를 닫아 취소",
                     "source": ISSUE_SOURCE}, path)
            cancelled += 1
    return added, cancelled, blocked


def issue_replies(open_issues, path=PATH, owner=OWNER):
    """열린 도메인 지시 이슈 중 지시가 이미 끝난 것 → [{issue, body}] (예약 작업이 `gh api` 로 댓글을 달고 이슈를 닫는다).
    닫힌 이슈는 안 나오므로 몇 번 돌려도 같은 이슈에 두 번 답하지 않는다 (댓글 뒤 닫기 실패면 다음 회차에 한 번 더 나올 수 있음)."""
    done = {o["issue"]: o for o in current(path) if isinstance(o.get("issue"), int) and o["status"] not in OPEN}
    out = []
    for it in open_issues:
        if not is_owner_order(it, owner) or it.get("state") != "open":
            continue
        o = done.get(it.get("number"))
        if not o or issue_order_id(it) != o["id"]:
            continue
        body = f"**{o['status']}** · `{o['id']}`\n\n" + (o.get("answer") or "(답 없음)") + "\n\n— 본사 예약 회차 자동 회신"
        out.append({"issue": o["issue"], "id": o["id"], "status": o["status"], "body": body})
    return out


def already_replied(comments, oid, owner=OWNER):
    """이슈 댓글 목록에 이 지시의 회신이 이미 있는지. 계정 주인이 쓴 댓글이고 첫 줄이 '**<상태>** · `<id>`' 모양일 때만 인정
    (다른 사람이 id 만 적은 댓글로 회신을 막지 못하게). 댓글 뒤 닫기가 실패한 경우 두 번 달지 않으려고."""
    pat = re.compile(r"^\*\*(" + "|".join(map(re.escape, STATES - OPEN)) + r")\*\* · `" + re.escape(oid) + r"`\n")
    for c in comments or []:
        if not isinstance(c, dict) or not isinstance(c.get("user"), dict) or c["user"].get("login") != owner:
            continue
        if pat.match(str(c.get("body", ""))):
            return True
    return False


def open_issue_orders(issues, owner=OWNER):
    """precheck gate 용: 열린 도메인 지시 이슈 수 (계정 주인 것만). 처리 전·처리 중·회신 전 모두 포함."""
    return sum(1 for it in issues if is_owner_order(it, owner) and it.get("state") == "open")


# 흐름 보고(flow/v1, hq_flow.pipeline.Flow.report) → 지시 상태. 순수 매핑 + set_state 한 줄. 승인·실행 권한을 만들지 않는다.
# 우선순위: 거절 > 실패·막힘·보류 > 승인 대기 > 전부 완료. 진행 중(엔진 상태 대문자 그 밖)이면 None (지시는 처리 중 그대로).
FLOW_FAIL = ("FAILED", "REVIEW_FAILED", "BLOCKED", "NOT_SUBMITTED", "CANCELLED", "HOLD_UNCERTAIN", "HOLD_BUDGET", "HOLD_DEPENDENCY")
FLOW_KNOWN = ("DONE", "APPROVAL_REQUIRED", "REJECTED") + FLOW_FAIL


def flow_outcome(report):
    """→ (상태, 답, 추천, 변화) 또는 None(아직 진행 중). 모양이 틀리면 OrderError (모르는 값은 완료로 치지 않음)."""
    if not isinstance(report, dict) or report.get("schema") != "flow/v1" or not isinstance(report.get("tasks"), list):
        raise OrderError("흐름 보고 모양이 아님 (flow/v1)")
    rows = [t for t in report["tasks"] if isinstance(t, dict) and isinstance(t.get("state"), str)]
    if len(rows) != len(report["tasks"]):
        raise OrderError("흐름 보고 업무 줄 모양이 틀림")
    if not rows:
        return "막힘", "분해 결과 업무가 0건", "지시를 목표·항목 모양으로 다시 보내기", "없음"
    if any(t["state"] not in FLOW_KNOWN for t in rows):
        return None
    n = len(rows)
    by = {}
    for t in rows:
        by.setdefault(t["state"], []).append(t)
    done = len(by.get("DONE", []))
    part = f" (일부 성공 {done}/{n})" if 0 < done < n else ""
    first = lambda states: next((t for s in states for t in by.get(s, [])), None)  # noqa: E731
    t = first(("REJECTED",))
    if t:
        return "막힘", f"승인 거절로 멈춤: {t['task']}{part}"[:240], "거절 사유 확인 뒤 범위를 줄여 다시 지시", f"완료 업무 {done}/{n}"
    t = first(FLOW_FAIL)
    if t:
        why = " ".join(str(t.get("reason") or t["state"]).split())[:120]
        wait = len(by.get("APPROVAL_REQUIRED", []))
        return ("막힘", f"{t['state']} {t['task']}: {why}{part}"[:240],
                "실패 업무만 고쳐 다시 지시" + (f" · 승인 대기 {wait}건은 결정 카드" if wait else ""), f"완료 업무 {done}/{n}")
    if by.get("APPROVAL_REQUIRED"):
        ids = ", ".join(t["task"] for t in by["APPROVAL_REQUIRED"])
        return "승인 필요", f"승인 필요 업무: {ids}{part}"[:240], "채팅 결정 카드에서 승인 또는 거절", f"완료 업무 {done}/{n}"
    return "완료", f"업무 {n}건 모두 완료", "다음 지시 대기", f"완료 업무 {n}/{n}"


def apply_flow_report(oid, report, path=PATH):
    """흐름 보고를 그 지시에 반영. 보고의 order_id 가 이 지시가 아니면 거부(다른 지시 결과로 완료 방지).
    → 반영한 상태 또는 None(진행 중이라 그대로)."""
    if not isinstance(report, dict) or report.get("order_id") != oid:
        raise OrderError("흐름 보고의 order_id 가 이 지시와 다름")
    out = flow_outcome(report)
    if out is None:
        return None
    status, reply, rec, change = out
    set_state(oid, status, format_answer(reply, rec, change), path=path, source="flow")
    return status


def reply_gaps(all_issues, comments_by_issue=None, path=PATH, owner=OWNER):
    """끝난 도메인 지시 중 회신이 안 가는 것 → [{id, issue, why}] (issue_replies 가 조용히 건너뛰는 경우를 드러냄, 쓰기 없음).
    why: 'issue_mismatch'(지시 줄 issue 칸 ≠ id 끝 번호) · 'issue_closed'(이슈가 닫혔는데 이 지시의 회신 댓글이 없음).
    닫힌 이슈는 comments_by_issue[번호] 가 있을 때만 판정한다 (댓글을 못 읽었으면 모름 → 목록에 넣지 않음)."""
    comments_by_issue = comments_by_issue or {}
    by_num = {it.get("number"): it for it in all_issues if isinstance(it, dict)}
    out = []
    for o in current(path):
        if o["status"] in OPEN or not isinstance(o.get("issue"), int):
            continue
        it = by_num.get(o["issue"])
        if it is None or not is_owner_order(it, owner):
            continue
        if issue_order_id(it) != o["id"]:
            out.append({"id": o["id"], "issue": o["issue"], "why": "issue_mismatch"})
        elif it.get("state") != "open" and o["status"] != "취소" and o["issue"] in comments_by_issue \
                and not already_replied(comments_by_issue[o["issue"]], o["id"], owner):
            out.append({"id": o["id"], "issue": o["issue"], "why": "issue_closed"})
    return out


STALE_MIN = 30   # 처리 중이 이만큼 넘으면 죽은 회차로 본다
MAX_REAP = 2     # 되돌리는 건 두 번까지, 그 뒤에도 멈추면 막힘


def reap(path=PATH, now_dt=None, minutes=STALE_MIN):
    """멈춘 '처리 중' 지시 정리. 마지막 줄 시각이 minutes 분 넘었으면 → 대기로 되돌림(다음 회차가 다시 집음).
    이미 MAX_REAP 번 되돌렸으면 막힘으로 끝냄. 되돌림 줄은 answer 가 '[되돌림 n] …'. → (되돌림 수, 막힘 수)"""
    now_dt = now_dt or datetime.now(timezone.utc)
    counts = {}
    for r in read(path):
        if r.get("source") == "reap" and isinstance(r.get("id"), str):
            counts[r["id"]] = counts.get(r["id"], 0) + 1
    back = blocked = 0
    for o in current(path):
        if o["status"] != "처리 중":
            continue
        try:
            t = datetime.strptime(o["updated"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if (now_dt - t).total_seconds() <= minutes * 60:
            continue
        n = counts.get(o["id"], 0)
        if n >= MAX_REAP:
            _append({"id": o["id"], "at": now(), "status": "막힘", "text": "",
                     "answer": f"답: 처리가 {MAX_REAP + 1}번 멈춰 끝내지 못함\n추천: 지시를 더 잘게 나눠 다시 보내기\n변화: 없음", "source": "reap"}, path)
            blocked += 1
        else:
            _append({"id": o["id"], "at": now(), "status": "대기", "text": "",
                     "answer": f"[되돌림 {n + 1}] 처리 중이 {minutes}분 넘게 멈춰 다시 대기로 돌림", "source": "reap"}, path)
            back += 1
    return back, blocked


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["add", "cancel", "pending", "show", "import-claude", "import-issues", "issue-replies", "reap", *CMD_STATE])
    ap.add_argument("id", nargs="?")
    ap.add_argument("--text-env", default="ORDER_TEXT", help="지시 내용을 읽을 환경 변수 (셸에 글을 넣지 않으려고)")
    ap.add_argument("--answer", default="", help="(옛 방식, 시작·취소 같은 짧은 글만) 끝낼 때는 --reply --rec --change")
    ap.add_argument("--reply", default="")
    ap.add_argument("--rec", default="")
    ap.add_argument("--change", default="")
    ap.add_argument("--link", default="")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "add":
            add(a.id, os.environ.get(a.text_env, ""))
        elif a.cmd == "cancel":
            set_state(a.id, "취소", "사용자가 취소", source="사이트")
        elif a.cmd == "pending":
            print(sum(o["status"] in OPEN for o in current()))
        elif a.cmd == "import-claude":
            try:
                docs = json.load(sys.stdin)
            except json.JSONDecodeError:
                raise OrderError("입력이 JSON 이 아님")
            if not isinstance(docs, list):
                raise OrderError("입력이 목록이 아님")
            added, cancelled = import_claude([d for d in docs if isinstance(d, dict)])
            print(f"추가 {added} · 취소 반영 {cancelled}")
        elif a.cmd in ("import-issues", "issue-replies"):
            try:
                issues = json.load(sys.stdin)
            except json.JSONDecodeError:
                raise OrderError("입력이 JSON 이 아님")
            if not isinstance(issues, list):
                raise OrderError("입력이 목록이 아님")
            if len(issues) >= 100:
                print("주의: 이슈 100개 이상 → 다음 쪽(page=2…)도 받아 다시 돌릴 것 (놓친 지시 방지)", file=sys.stderr)
            if a.cmd == "import-issues":
                added, cancelled, blocked = import_issues(issues)
                print(f"추가 {added} · 취소 반영 {cancelled} · 글 거부(막힘) {blocked}")
            else:
                print(json.dumps(issue_replies(issues), ensure_ascii=False))
        elif a.cmd == "reap":
            back, blocked = reap()
            print(f"되돌림 {back} · 막힘 {blocked}")
        elif a.cmd == "show":
            print(json.dumps(current(), ensure_ascii=False, indent=1))
        elif a.cmd == "start":
            set_state(a.id, "처리 중", a.answer)
        else:
            set_state(a.id, CMD_STATE[a.cmd], format_answer(a.reply, a.rec, a.change, a.link))
    except OrderError as e:
        sys.exit(f"지시 처리 거부: {e}")


if __name__ == "__main__":
    main()
