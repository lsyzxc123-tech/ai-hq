"""감시 장애 탐지 (Phase 8, Claude 2026-12-07): 감시가 멈추면 경고가 '없음' 으로 보이는 문제를 막는다.

alerts.py 는 자료에서 문제를 찾지만, 자료가 없거나 오래되면 아무 줄도 내지 않는다 (조용한 실패).
이 파일은 자료 자체가 살아 있는지 본다: built.json 이 없음·못 읽음·오래됨(기본 14시간, 하루 2번 갱신),
핵심 자료 파일이 없거나 못 읽음. alerts.py 는 A2 기준선 고정 파일이라 고치지 않고 따로 둔다.
실제 예약 연결·채팅 전달 확인은 관문 G-P8-ALERT (실제 수준).

실행: python dashboard/watchdog.py [--now-kst "YYYY-MM-DD HH:MM"]  → 경고 줄만 출력 (없으면 출력 없음)
"""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data"
KST = timezone(timedelta(hours=9))
MAX_AGE_H = 14
CRITICAL = ("prs", "units", "runs", "tokens")


def _read(path):
    try:
        return json.loads(path.read_text(encoding="utf-8")), None
    except FileNotFoundError:
        return None, "없음"
    except (OSError, ValueError, RecursionError):
        return None, "못 읽음"


def check(data_dir=DATA, now=None, max_age_h=MAX_AGE_H):
    """[(key, 줄)] — 감시 자료가 살아 있지 않은 이유. 빈 목록 = 정상."""
    now = now or datetime.now(KST)
    data_dir = Path(data_dir)
    out = []
    built, err = _read(data_dir / "built.json")
    when = None
    if err is None:
        try:
            when = datetime.strptime(built[0]["built_kst"], "%Y-%m-%d %H:%M").replace(tzinfo=KST)
        except (TypeError, KeyError, IndexError, ValueError):
            err = "못 읽음"
    if err:
        out.append(("watch:built", f"🚨 감시 자료 갱신 기록 {err} — 경고가 안 와도 정상이라는 뜻이 아님"))
    elif now - when > timedelta(hours=max_age_h):
        hours = int((now - when).total_seconds() // 3600)
        out.append(("watch:stale", f"🚨 감시 자료가 {hours}시간 동안 갱신 안 됨 (기준 {max_age_h}시간) — 자동 갱신 멈춤 의심"))
    elif when - now > timedelta(minutes=10):
        out.append(("watch:future", "🚨 감시 자료 시각이 미래 — 시계 이상 의심"))
    for name in CRITICAL:
        _, e = _read(data_dir / f"{name}.json")
        if e:
            out.append((f"watch:data:{name}", f"🚨 감시 자료 {name}.json {e}"))
    return out


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    now = None
    if "--now-kst" in argv:
        now = datetime.strptime(argv[argv.index("--now-kst") + 1], "%Y-%m-%d %H:%M").replace(tzinfo=KST)
    for _, line in check(now=now):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
