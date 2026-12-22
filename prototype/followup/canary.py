"""지시 경로 카나리아 (격리 시제품, 읽기 전용 · 운영 연결 0).

내용 없는 시험 지시가 지시 기록(orders.jsonl)에서 기한 안에 닫히는지 판정한다. 설계: docs/ORDER_CANARY_DESIGN.md.
이 파일은 **판정과 계획만** 한다. 시험 지시를 실제로 쓰는 일(예약 회차가 `orders.py add` 를 부르는 것)은 운영 연결이라 여기 없다.

- 카나리아 = id 가 `cnry` 로 끝나고 **첫 줄 글이 고정 문자열과 같은** 지시. 꼬리만 같고 글이 다르면 카나리아가 아니다(진짜 지시로 처리돼야 함) → impostors 로 따로 센다.
- 판정: PASS(기한 안에 완료) · LATE(기한 뒤 완료) · MISSING(기한 지나도 안 닫힘) · WRONG(완료가 아닌 상태로 끝남: 승인 필요·막힘·취소) · WAIT(기한 전, 열림).
- 기한 = 접수 뒤 LIMIT_HOURS. 예약 회차 최대 간격 12시간 + 여유 1시간으로, 결과를 보기 전에 고정한 값이다.
- plan(): 지금 새 시험 지시를 만들어도 되는지와 만들 줄 모양만 돌려준다(쓰지 않음). 하루(KST) 1건, 앞 시험이 열려 있으면 만들지 않는다.
- 덮는 구간은 '처리'(대기 → 끝 상태)뿐이다. 접수(사이트 → 보관함)·기록판 구간은 보지 않는다.
- 승인·실행의 근거가 아니다 (effect=none).

실행: python prototype/followup/canary.py [보관함 폴더]     (기본: 옆 폴더 ai-hq-inbox, JSON 출력)
"""
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
HQ = HERE.parent.parent
KST = timezone(timedelta(hours=9))
SUFFIX = "cnry"
TEXT = "[카나리아] 처리하지 말고 완료로만 닫기"
SOURCE = "카나리아"
ID_RE = re.compile(r"^o[0-9]{14}[a-z0-9]{4}$")
LIMIT_HOURS = 13
ALERT_AFTER = 2          # 연속 MISSING·WRONG 이 이만큼이면 알릴 대상 (1회는 회차 지연일 수 있음)
OPEN = ("대기", "처리 중")
ENDED = ("완료", "승인 필요", "막힘", "취소")
FMT = "%Y-%m-%dT%H:%M:%SZ"


def _ts(v):
    try:
        return datetime.strptime(str(v), FMT).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def make_id(now):
    return "o" + now.astimezone(timezone.utc).strftime("%Y%m%d%H%M%S") + SUFFIX


def read(path):
    rows = []
    for ln in Path(path).read_text(encoding="utf-8").splitlines():
        if not ln.strip():
            continue
        try:
            r = json.loads(ln)
        except (ValueError, RecursionError):
            continue
        if isinstance(r, dict):
            rows.append(r)
    return rows


def group(rows):
    """지시 줄 → (카나리아 {id: [줄…]}, 꼬리만 같은 가짜 id 목록). 첫 줄 글이 고정 문자열일 때만 카나리아."""
    by = {}
    for r in rows:
        oid = r.get("id")
        if isinstance(oid, str) and ID_RE.match(oid) and oid.endswith(SUFFIX) and r.get("status") in OPEN + ENDED:
            by.setdefault(oid, []).append(r)
    real = {k: v for k, v in by.items() if v[0].get("text") == TEXT and v[0].get("status") == "대기"}
    return real, sorted(set(by) - set(real))


def judge_one(lines, now, limit_hours=LIMIT_HOURS):
    """한 카나리아의 줄들 → (판정, 걸린 분 | None)."""
    start = _ts(lines[0].get("at"))
    if start is None:
        return "MISSING", None
    limit = timedelta(hours=limit_hours)
    end = next((r for r in lines[1:] if r.get("status") in ENDED), None)
    if end is None:
        return ("WAIT" if now - start <= limit else "MISSING"), None
    done = _ts(end.get("at"))
    took = None if done is None or done < start else round((done - start).total_seconds() / 60, 1)
    if end["status"] != "완료":
        return "WRONG", took
    if took is None:
        return "LATE", None
    return ("PASS" if done - start <= limit else "LATE"), took


def judge(rows, now, limit_hours=LIMIT_HOURS):
    real, fake = group(rows)
    out = []
    for oid in sorted(real):
        v, took = judge_one(real[oid], now, limit_hours)
        out.append({"id": oid, "at": real[oid][0].get("at"), "verdict": v, "minutes": took})
    streak = 0
    for r in reversed(out):
        if r["verdict"] in ("MISSING", "WRONG"):
            streak += 1
        elif r["verdict"] == "WAIT":
            continue
        else:
            break
    counts = {k: sum(1 for r in out if r["verdict"] == k) for k in ("PASS", "LATE", "MISSING", "WRONG", "WAIT")}
    return {"rows": out, "counts": counts, "bad_streak": streak, "alert": streak >= ALERT_AFTER, "impostors": fake,
            "last": out[-1]["verdict"] if out else None, "covers": "처리 구간만(대기 → 끝 상태)", "effect": "none"}


def plan(rows, now):
    """지금 새 시험 지시를 만들 차례인가 → {'emit': bool, 'why': …, 'row': 만들 줄 | None}. 아무것도 쓰지 않는다."""
    real, _ = group(rows)
    today = now.astimezone(KST).date()
    for oid, lines in real.items():
        if not any(r.get("status") in ENDED for r in lines[1:]):
            return {"emit": False, "why": "앞 시험이 아직 열려 있음", "row": None}
        start = _ts(lines[0].get("at"))
        if start is not None and start.astimezone(KST).date() == today:
            return {"emit": False, "why": "오늘 이미 1건", "row": None}
    oid = make_id(now)
    if any(r.get("id") == oid for r in rows):
        return {"emit": False, "why": "같은 id 가 이미 있음", "row": None}
    return {"emit": True, "why": "",
            "row": {"id": oid, "at": now.astimezone(timezone.utc).strftime(FMT), "status": "대기", "text": TEXT,
                    "answer": "", "source": SOURCE}}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    inbox = Path(argv[0]) if argv else HQ.parent / "ai-hq-inbox"
    f = inbox / "orders.jsonl"
    if not f.is_file():
        print(json.dumps({"rows": None, "why": "지시 기록 없음(미수집)", "effect": "none"}, ensure_ascii=False))
        return 2
    rows = read(f)
    now = datetime.now(timezone.utc)
    out = judge(rows, now)
    out["next"] = {k: v for k, v in plan(rows, now).items() if k != "row"}
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
