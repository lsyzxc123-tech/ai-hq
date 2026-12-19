"""A1·Micro 동시 다운 외부 감시 (시제품, 합성 시험만). 읽기 전용 — 쓰기·깨우기·알림 발송 없음.

구멍: A1(tick)과 Micro(deadman)는 서로의 박동만 본다. 둘이 같이 멈추면(같은 리전 장애 등) 아무도 모른다 (야간 05 훈련 S5b).
해결 후보: 둘 밖에 있는 GitHub 공개 Actions(hq-watcher.yml, 이미 읽기 토큰 보유)가 박동 파일의 '마지막 커밋 시각'만 읽는다.

판정 (박동 파일마다):
  ALIVE   마지막 박동 커밋이 stale_min(기본 90분 = A1 15분 간격 6회·Micro 30분 간격 3회) 안
  STALE   그보다 오래됨
  ABSENT  파일이 보관함에 없음 → 아직 설치 전(NOT_ARMED). 판정에서 제외 (설치 전 오탐 방지)
  BAD     API 오류·응답 모양 이상·박동 시각이 미래(시계 이상) → 결과 모름 (OK 로 세지 않음)
회차 판정:
  NOT_ARMED   둘 다 ABSENT                                → 종료 0 (설치 전)
  OK          하나라도 ALIVE 이고 STALE 인 쪽이 one_stale_min(기본 6시간) 이내 → 종료 0
  ALERT_BOTH  둘 다 STALE                                  → 종료 1 ('동시 다운')
  ALERT_ONE   한쪽이 one_stale_min 넘게 STALE              → 종료 1 (서로 보는 경보 경로가 6시간 넘게 못 알렸다는 뜻)
  UNKNOWN     BAD 가 있고 위 경보가 확정되지 않음           → 종료 2 (실패로 끝내되 '모름'이라고 표시)
중복·쿨다운 (상태 파일 없이): 경보는 '침묵 시작 후 stale_min 이 지난 시점'부터 창(spacing_min×2) 안의 회차와
repeat_min(기본 24시간)마다 다시 열리는 창 안에서만 종료 1. 창 폭 = 회차 간격(spacing_min)×2. 나머지 회차는 ALERT_*_QUIET(종료 0).
 - 창이 repeat 이상(회차가 하루 1번이면 spacing 1440)이면 침묵 중 매 회차 종료 1. 간격을 실제보다 작게 주면 사건을 놓칠 수 있음(--spacing-min).
 - --no-cooldown 은 매 회차 종료 1.
"""
import argparse
import json
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

OWNER = "lsyzxc123-tech"
REPO = "ai-hq-inbox"
BRANCH = "heartbeat"   # 박동 전용 브랜치. main 커밋 수·bridge 100개 한도에 영향 없음
DEFAULT_FILES = {"A1": "status/a1_watch.json", "Micro": "status/micro_watch.json"}


def parse_t(s):
    t = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise ValueError("시간대 없음")
    return t.astimezone(timezone.utc)


def gh_api(path):
    """(상태, 값). 상태: 'ok' | 'absent'(404) | 'error'."""
    try:
        p = subprocess.run(["gh", "api", "-X", "GET", path], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return "error", None
    if p.returncode == 0:
        try:
            return "ok", json.loads(p.stdout)
        except ValueError:
            return "error", None
    if re.search(r"HTTP 404\b", p.stderr or ""):
        return "absent", None
    return "error", None


def repo_readable(gh, tries=3, sleep=time.sleep):
    """보관함 자체를 읽을 수 있나. 토큰 권한 빠짐은 404 로 오므로, 저장소가 404 면 '파일 없음'이 아니라 오류다."""
    for i in range(tries):
        st, v = gh(f"repos/{OWNER}/{REPO}")
        if st == "ok":
            return True
        if i < tries - 1:
            sleep(2 ** i)
    return False


def last_commit_time(gh, path, tries=3, sleep=time.sleep):
    """path 를 마지막으로 바꾼 커밋 시각. (상태, 시각). 오류는 tries 번 다시 읽고도 안 되면 error."""
    for i in range(tries):
        if i:
            sleep(2 ** (i - 1))
        st, v = gh(f"repos/{OWNER}/{REPO}/commits?sha={BRANCH}&per_page=1&path={path}")
        if st == "ok":
            if isinstance(v, list) and not v:
                return "absent", None          # 경로는 있는데 커밋이 없음 = 파일 없음
            try:
                return "ok", parse_t(v[0]["commit"]["committer"]["date"])
            except (KeyError, IndexError, TypeError, ValueError):
                return "error", None
        if st == "absent":
            return "absent", None
    return "error", None


def side_state(status, t, now, stale_min):
    if status == "absent":
        return "ABSENT", None
    if status != "ok":
        return "BAD", None
    if t > now + timedelta(minutes=5):
        return "BAD", None                       # 미래 시각 = 시계 이상, 살아 있다고 믿지 않음
    age = (now - t).total_seconds() / 60
    return ("ALIVE" if age <= stale_min else "STALE"), age


def judge(sides, stale_min=90, one_stale_min=360):
    """sides: {이름: (상태, 나이분)}. -> (판정, 침묵 나이 분 또는 None)."""
    armed = {k: v for k, v in sides.items() if v[0] != "ABSENT"}
    if not armed:
        return "NOT_ARMED", None
    states = [v[0] for v in armed.values()]
    stale = {k: v[1] for k, v in armed.items() if v[0] == "STALE"}
    if len(armed) == 2 and len(stale) == 2:
        return "ALERT_BOTH", min(stale.values())          # 둘 다 조용해진 시점 = 더 최근 박동 쪽
    long_one = [a for a in stale.values() if a > one_stale_min]
    if "BAD" in states:                        # 반대쪽을 모르면 쿨다운으로 가리지 않고 '모름'
        return "UNKNOWN", None
    if long_one:
        return "ALERT_ONE", max(long_one)
    return "OK", None


def in_window(silence_min, stale_min, spacing_min, repeat_min):
    """경보를 이번 회차에 낼 창인가 (상태 파일 없는 쿨다운).
    창 폭 = 회차 간격×2 (지터·위상 어긋남에도 어느 회차든 창 안에 들어옴). 창이 repeat 이상이면 매 회차 경보."""
    window = 2 * spacing_min
    if window >= repeat_min:
        return silence_min >= stale_min
    over = silence_min - stale_min
    return over >= 0 and (over % repeat_min) < window


def missed_since(now, prev_run, silence_min, threshold_min, repeat_min):
    """바로 앞 회차(prev_run)가 이번 주기의 '경보 낼 때'(침묵이 threshold 를 넘은 시점 + repeat 배수)보다 앞이면 True.
    = 앞 회차는 이번 주기 경보를 낼 수 없었다 → 이번 회차가 낸다. GitHub 예약이 회차를 건너뛰어도(12-15 실측 15%만 정시)
    창 밖 회차가 계속 QUIET 로 묻히지 않게 한다. prev_run 은 GitHub 실행 기록(상태 파일 아님)에서 온다."""
    if prev_run is None:
        return False
    over = silence_min - threshold_min
    if over < 0:
        return False
    due = now - timedelta(minutes=over % repeat_min)
    return prev_run < due


def run(gh, now, files=None, stale_min=90, one_stale_min=360, spacing_min=360, repeat_min=1440, cooldown=True,
        require_armed=False, sleep=time.sleep, prev_run=None):
    files = files or DEFAULT_FILES
    if not repo_readable(gh, sleep=sleep):
        return "UNKNOWN", 2, {"보관함": ("BAD", None)}, None
    sides = {}
    for name, path in files.items():
        st, t = last_commit_time(gh, path, sleep=sleep)
        if st == "absent" and require_armed:
            st = "error"                               # 설치 뒤에는 파일이 없으면 '모름'
        sides[name] = side_state(st, t, now, stale_min)
    verdict, silence = judge(sides, stale_min, one_stale_min)
    code = {"NOT_ARMED": 0, "OK": 0, "UNKNOWN": 2}.get(verdict)
    if code is None:
        threshold = stale_min if verdict == "ALERT_BOTH" else one_stale_min
        loud = ((not cooldown) or in_window(silence, threshold, spacing_min, repeat_min)
                or missed_since(now, prev_run, silence, threshold, repeat_min))
        code = 1 if loud else 0
        if not loud:
            verdict += "_QUIET"
    return verdict, code, sides, silence


def message(verdict, sides, silence):
    desc = ", ".join(f"{k}={v[0]}" + (f"({v[1]:.0f}분)" if v[1] is not None else "") for k, v in sides.items())
    head = {"ALERT_BOTH": "A1·Micro 박동 둘 다 끊김 — 동시 다운 의심",
            "ALERT_ONE": "한쪽 박동이 오래 끊김 — 서로 보는 경보 경로가 못 알렸음",
            "UNKNOWN": "박동 읽기 실패·시계 이상 — 결과 모름",
            "NOT_ARMED": "박동 파일 아직 없음 — 설치 전, 판정 안 함", "OK": "정상"}.get(verdict.removesuffix("_QUIET"), verdict)
    return f"{verdict}: {head} [{desc}]" + (f" 침묵 {silence:.0f}분" if silence is not None else "")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--stale-min", type=int, default=90)
    ap.add_argument("--one-stale-min", type=int, default=360)
    ap.add_argument("--spacing-min", type=int, default=360, help="이 감시가 도는 간격(분). 하루 1회면 1440")
    ap.add_argument("--require-armed", action="store_true", help="박동 파일이 생긴 뒤 켬: 파일 없음을 '모름'(종료 2)으로")
    ap.add_argument("--repeat-min", type=int, default=1440)
    ap.add_argument("--no-cooldown", action="store_true")
    ap.add_argument("--now")
    ap.add_argument("--prev-run", help="이 감시 워크플로의 바로 앞 실행 시각(ISO, GitHub 실행 기록). 주면 회차 누락에도 주기마다 한 번은 경보")
    a = ap.parse_args(argv)
    if min(a.stale_min, a.one_stale_min, a.spacing_min, a.repeat_min) <= 0 or a.one_stale_min < a.stale_min:
        print("인자 이상: 모두 양수, one-stale-min >= stale-min")
        return 2
    now = parse_t(a.now) if a.now else datetime.now(timezone.utc)
    v, code, sides, silence = run(gh_api, now, stale_min=a.stale_min, one_stale_min=a.one_stale_min,
                                  spacing_min=a.spacing_min, repeat_min=a.repeat_min, cooldown=not a.no_cooldown,
                                  require_armed=a.require_armed,
                                  prev_run=parse_t(a.prev_run) if a.prev_run else None)
    print(message(v, sides, silence))
    return code


if __name__ == "__main__":
    sys.exit(main())
