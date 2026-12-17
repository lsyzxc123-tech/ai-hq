"""감시 장애 탐지 (Phase 8, Claude 2026-12-07): 감시가 멈추면 경고가 '없음' 으로 보이는 문제를 막는다.

alerts.py 는 자료에서 문제를 찾지만, 자료가 없거나 오래되면 아무 줄도 내지 않는다 (조용한 실패).
이 파일은 자료 자체가 살아 있는지 본다: built.json 이 없음·못 읽음·오래됨(기본 14시간, 하루 2번 갱신),
핵심 자료 파일이 없거나 못 읽음. alerts.py 는 A2 기준선 고정 파일이라 고치지 않고 따로 둔다.
실제 예약 연결·채팅 전달 확인은 관문 G-P8-ALERT (실제 수준).

실행: python dashboard/watchdog.py [--now-kst "YYYY-MM-DD HH:MM"] [--no-data] [--disk 경로]… [--min-free-mb N] [--db 큐DB경로]…
  --no-data = 대시보드 자료(built.json) 점검을 빼고 디스크·DB 만 본다 (A1 경보 예약 deploy/a1/hq-c3-disk.*)
  → 경고 줄만 출력 (없으면 출력 없음). --disk·--db 는 지정한 것만 본다 (예약·알림에 연결하는 것은 별도 승인)
"""
import json
import shutil
import sqlite3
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


MIN_FREE_MB = 1024     # tools/c2_host.py DEFAULTS min_free_mb 와 같은 값 (C2 사전 점검이 쓰는 여유 기준)


def disk_alerts(paths, min_free_mb=MIN_FREE_MB):
    """[(key, 줄)] — 여유 공간이 기준 밑이거나 경로를 못 읽으면 경고 (G-P2-MIGRATE 디스크 경보). 못 읽는 것도 경고: 모르면 정상이 아니다."""
    out = []
    for path in paths:
        key = f"watch:disk:{Path(path).name or path}"
        try:
            free = shutil.disk_usage(path).free // 2 ** 20
        except (OSError, ValueError):
            out.append((key, f"🚨 디스크 여유를 못 읽음: {Path(path).name or path} — 경고가 안 와도 정상이라는 뜻이 아님"))
            continue
        if free < min_free_mb:
            out.append((key, f"🚨 디스크 여유 {free}MB < 기준 {min_free_mb}MB: {Path(path).name or path} — 큐·원장 쓰기가 막힐 수 있음"))
    return out


def db_alerts(paths):
    """[(key, 줄)] — 큐 DB 무결성 점검(quick_check, 읽기 전용 열기). 없음·못 열음·이상이면 경고."""
    out = []
    for path in paths:
        name = Path(path).name
        key = f"watch:db:{name}"
        if not Path(path).is_file():
            out.append((key, f"🚨 큐 DB 없음: {name}"))
            continue
        try:
            db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
            try:
                got = db.execute("PRAGMA quick_check").fetchone()[0]
            finally:
                db.close()
        except sqlite3.Error:
            out.append((key, f"🚨 큐 DB 를 못 읽음: {name}"))
            continue
        if got != "ok":
            out.append((key, f"🚨 큐 DB 무결성 이상: {name}"))
    return out


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    now = None
    if "--now-kst" in argv:
        now = datetime.strptime(argv[argv.index("--now-kst") + 1], "%Y-%m-%d %H:%M").replace(tzinfo=KST)
    def values(flag):
        return [argv[i + 1] for i, a in enumerate(argv[:-1]) if a == flag]
    floor = int(values("--min-free-mb")[0]) if values("--min-free-mb") else MIN_FREE_MB
    found = ([] if "--no-data" in argv else check(now=now)) + disk_alerts(values("--disk"), floor) + db_alerts(values("--db"))
    for _, line in found:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
