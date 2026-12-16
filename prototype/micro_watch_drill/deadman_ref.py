"""감시의 감시 (Micro 쪽, 시제품, 2026-12-11). A1 심장 박동 파일이 살아 있는지만 본다. AI·쓰기 없음.

입력: A1 이 낸 heartbeat.json 내용(운영에선 보관함에서 GitHub API 로 읽기만). 여기선 파일 경로.
판정: OK · STALE(마지막 박동이 interval×3 넘게 전) · BAD(못 읽음·모양 이상·미래 시각) · NOT_OK(박동은 있는데 상태가 OK/ALERT 아님)
출력: 판정이 OK 가 아니면 경보 줄 1개, 종료 코드 1. 파일이 없음도 OK 가 아니다(조용한 실패 금지).
사용: python3 deadman.py HEARTBEAT --interval-min 15 [--now ISO]
"""
import argparse
import json
import sys
from datetime import datetime, timedelta, timezone


def parse(s):
    t = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise ValueError("시간대 없음")
    return t.astimezone(timezone.utc)


def judge(text, now, interval_min):
    try:
        d = json.loads(text)
        at = parse(d["at"])
        status = d.get("status")
    except (ValueError, KeyError, TypeError, RecursionError):
        return "BAD", "A1 감시 심장 박동을 못 읽음 — A1 감시 상태 모름"
    if at > now + timedelta(minutes=5):
        return "BAD", f"A1 심장 박동 시각이 미래({at.isoformat()}) — 시계 이상 의심"
    age = (now - at).total_seconds() / 60
    if age > interval_min * 3:
        return "STALE", f"A1 감시 {age:.0f}분째 박동 없음 (기준 {interval_min * 3}분) — 멈춤·재부팅·디스크·네트워크 의심"
    if status not in ("OK", "ALERT"):
        return "NOT_OK", f"A1 감시 상태 {status} — 판정 안 하는 중(정지·시계·디스크·결과 모름)"
    return "OK", ""


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("heartbeat")
    ap.add_argument("--interval-min", type=int, default=15)
    ap.add_argument("--now")
    a = ap.parse_args(argv)
    now = parse(a.now) if a.now else datetime.now(timezone.utc)
    try:
        text = open(a.heartbeat, encoding="utf-8").read()
    except (OSError, ValueError):
        print("A1 감시 심장 박동 파일 없음·못 읽음 — A1 감시 상태 모름")
        return 1
    v, msg = judge(text, now, a.interval_min)
    if v != "OK":
        print(msg)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
