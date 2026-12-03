"""대시보드 '본사에 지시' 큐 (비공개 보관함 ai-hq-inbox 의 orders.jsonl, 한 줄씩 덧붙임 — 지시마다 마지막 줄이 현재 상태).

ai-hq 는 공개 저장소라 지시·답 글을 여기에 두지 않는다. 보관함 위치 = 환경 변수 HQ_INBOX (없으면 ai-hq 옆 폴더 ai-hq-inbox).

줄 모양: {"id", "at", "status", "text", "answer", "source"}
- 사이트 '보내기' → hq-order.yml → `add`   (status 대기)
- 사이트 '취소'   → hq-order.yml → `cancel` (대기일 때만)
- 예약 작업(Claude) → `start` (처리 중) → `done` / `need` (승인 필요) / `block` (막힘)
처리 순서·금지 작업은 dashboard/지시처리.md.

실행:
  python dashboard/orders.py add <id> --text-env ORDER_TEXT
  python dashboard/orders.py cancel <id>
  python dashboard/orders.py pending          # 대기 지시 수 (0 이면 예약 작업이 바로 끝냄)
  python dashboard/orders.py show             # 현재 상태 전부 (JSON)
  python dashboard/orders.py import-claude < docs.json   # claude.ai 쪽 지시 목록([{id,at,text,status,answer}])을 보관함으로 합침 (없는 것 추가, 취소 반영)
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
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                print(f"orders.jsonl {n}번째 줄을 읽지 못해 건너뜀", file=sys.stderr)
    return rows


def current(path=PATH):
    """지시마다 마지막 줄. 처음 보낸 글(text)·보낸 시각(at)은 첫 줄에서, 나머지는 마지막 줄에서."""
    first, last = {}, {}
    for r in read(path):
        oid = r.get("id")
        if not isinstance(oid, str) or not ID_RE.match(oid) or r.get("status") not in STATES:
            continue
        first.setdefault(oid, r)
        last[oid] = r
    out = []
    for oid, r in last.items():
        f = first[oid]
        out.append({"id": oid, "at": f.get("at", ""), "text": f.get("text", ""), "status": r["status"],
                    "answer": r.get("answer", "") if r is not f else "", "updated": r.get("at", ""),
                    "source": r.get("source", "")})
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
    for d in docs:
        oid, text, status = d.get("id"), d.get("text", ""), d.get("status")
        if not isinstance(oid, str) or not ID_RE.match(oid) or status not in STATES:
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
    ap.add_argument("cmd", choices=["add", "cancel", "pending", "show", "import-claude", "reap", *CMD_STATE])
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
