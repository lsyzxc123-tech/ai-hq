#!/usr/bin/env python3 -I
"""hq-a1-watch 의 '외부 호출 확인' 단계. 외부 호출기(edge/a1-tick Worker)가 보낸 시각표(slot)와 서명(sig)을 확인한다.
서명 = HMAC-SHA256(HQ_A1_TICK_KEY, "a1-tick|" + slot) 16진. slot = UTC 15분 칸 'YYYYMMDDTHHMMZ'(분은 00·15·30·45).
통과 조건: 서명 일치 + 칸이 지금보다 -5분~+20분 이내(오래된 서명 재사용 방지). 어긋나면 종료 1 → 그 실행은 실패로 끝나고 정상 구간에 안 셈.
키·서명 값은 출력하지 않는다(이유 코드만)."""
import datetime
import hashlib
import hmac
import os
import re
import sys

SLOT = re.compile(r"\d{8}T\d{4}Z")
SIG = re.compile(r"[0-9a-f]{64}")      # 입력 길이·문자 제한(GPT 12-30): 서명은 소문자 16진 64자만


def expected(key, slot):
    return hmac.new(key.encode("utf-8"), ("a1-tick|" + slot).encode("utf-8"), hashlib.sha256).hexdigest()


def check(key, slot, sig, now=None):
    """-> '' 이면 통과, 아니면 이유 코드."""
    if not key:
        return "NO_KEY"
    if not isinstance(slot, str) or not SLOT.fullmatch(slot or ""):
        return "BAD_SLOT"
    try:
        t = datetime.datetime.strptime(slot, "%Y%m%dT%H%MZ").replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        return "BAD_SLOT"
    if t.minute % 15:
        return "BAD_SLOT"
    now = now or datetime.datetime.now(datetime.timezone.utc)
    d = (now - t).total_seconds() / 60
    if not -5 <= d <= 20:
        return "SLOT_OUT_OF_RANGE"
    if not isinstance(sig, str) or not SIG.fullmatch(sig):
        return "BAD_SIG"
    if not hmac.compare_digest(expected(key, slot), sig):
        return "BAD_SIG"
    return ""


def main():
    why = check(os.environ.get("TICK_KEY", ""), os.environ.get("TICK_SLOT", ""), os.environ.get("TICK_SIG", ""))
    if why:
        print("외부 호출 확인 실패: " + why)
        return 1
    print("외부 호출 확인 OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
