#!/usr/bin/env python3
"""A1 박동·경보 한 줄 보고 (제안 시제품 v2, 12-26 밤). 표준 라이브러리만. 토큰·네트워크 없이 가상 시험 가능.

  a1_beat.py --api BASE --issue N --comment-id ID --token-file F --unit hq-c3-runner.service
             --ledger /var/lib/hq-c3/ledger/ledger.jsonl --alerts-dir DIR --state DIR [--stall-s 2100]
             [--token-days 90] [--addr-file F --addr-max-days 90] [--dry-run]

상태 코드(경보 본문에는 코드·시각만, 경로·숫자·내용·비밀값 없음):
  A1-RUNNER-DOWN   실행기 유닛이 active 가 아님 (서버는 살아 있음 = E4 12-26 사례: 종료 코드 3 로 멈춤)
  A1-RUNNER-STALL  유닛은 active 인데 원장이 stall-s(=2×주기+여유) 넘게 안 늘어남
  A1-DISK / A1-LEDGER  경보 로그에 새 줄
  A1-TOKEN-EXPIRING  토큰이 만료 7일 전 안쪽 (토큰 파일 mtime 기준)
  A1-ADDR-STALE    허용 주소 목록 수동 갱신일이 addr-max-days 를 넘음
  A1-API-FAIL      (로컬 기록만) 보고 실패 연속 횟수 — 서버가 못 알리는 상태는 GitHub 쪽 박동 점검이 잡는다
알림은 상태 바뀔 때만(정상→이상 새 댓글, 이상 지속 6시간마다 한 번, 이상→정상 회복 댓글). 박동은 댓글 하나를 수정(메일 안 감).
종료 코드: 0 정상 보고, 2 API 보고 실패(만료·차단·네트워크) — 크래시 아님, 다음 타이머에서 다시 시도."""
import argparse, calendar, json, os, subprocess, sys, time, urllib.error, urllib.request

REMIND_S = 6 * 3600


def unit_state(unit):
    try:
        out = subprocess.run(["systemctl", "show", unit, "-p", "ActiveState", "--value"], capture_output=True, text=True, timeout=15)
        return out.stdout.strip() if out.returncode == 0 else "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def ledger_age(path, now):
    try:
        return now - os.stat(path).st_mtime
    except OSError:
        return None


def count_lines(path):
    try:
        with open(path, "rb") as f:
            return len(f.read().splitlines())
    except OSError:
        return 0


def conditions(a, now):
    """-> dict code -> bool (True = 이상). 순수: 파일·systemctl 만 읽는다."""
    bad = {}
    st = unit_state(a.unit)
    bad["A1-RUNNER-DOWN"] = st != "active"          # unknown(읽기 실패)도 이상으로 본다
    if a.ledger:
        age = ledger_age(a.ledger, now)
        bad["A1-RUNNER-STALL"] = (st == "active") and (age is None or age > a.stall_s)
    seen_path = os.path.join(a.state, "lines-seen")
    try:
        seen = int(open(seen_path).read() or 0)
    except (OSError, ValueError):
        seen = 0
    total = sum(count_lines(os.path.join(a.alerts_dir, n)) for n in ("disk.log", "ledger.log"))
    bad["A1-DISK"] = total != seen and (total > seen or total < seen)
    try:
        tok_age_d = (now - os.stat(a.token_file).st_mtime) / 86400
    except OSError:
        tok_age_d = None
    bad["A1-TOKEN-EXPIRING"] = tok_age_d is not None and tok_age_d >= a.token_days - 7
    if a.addr_file:
        try:
            addr_age_d = (now - os.stat(a.addr_file).st_mtime) / 86400
        except OSError:
            addr_age_d = None
        bad["A1-ADDR-STALE"] = addr_age_d is None or addr_age_d > a.addr_max_days
    return bad, total


def load_state(a):
    p = os.path.join(a.state, "state.json")
    try:
        st = json.load(open(p))
        return {k: v for k, v in st.items() if isinstance(v, dict) and isinstance(v.get("bad"), bool) and isinstance(v.get("sent"), (int, float))} if isinstance(st, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(a, st, total):
    os.makedirs(a.state, exist_ok=True)
    tmp = os.path.join(a.state, "state.json.tmp")
    open(tmp, "w").write(json.dumps(st, sort_keys=True))
    os.replace(tmp, os.path.join(a.state, "state.json"))
    open(os.path.join(a.state, "lines-seen"), "w").write(str(total))


MAINT_MAX_S = 2 * 3600


def maint_until(a, now):
    """점검 표시: 파일 첫 줄 = 만료 epoch. 만료됐거나 최대(2시간)보다 멀면 무시 -> 표시가 남아도 진짜 장애를 오래 못 가림."""
    try:
        t = int(open(os.path.join(a.state, "maint")).read().split()[0])
    except (OSError, ValueError, IndexError):
        return None
    return t if now < t <= now + MAINT_MAX_S else None


def plan(a, now):
    """-> (heartbeat_body, [alert bodies], new_state, total). Pure given the files. 상태 전이만 알린다."""
    stamp0 = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
    mu = maint_until(a, now)
    if mu:                                       # 점검 중: 경보·판정 보류, 박동에만 만료 시각을 적음(감시도 같은 상한을 지킴)
        return "박동 %s 점검 until %s" % (stamp0, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(mu))), [], load_state(a), None
    bad, total = conditions(a, now)
    prev = load_state(a)
    new, bodies = {}, []
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
    for code, is_bad in sorted(bad.items()):
        last = prev.get(code, {"bad": False, "sent": 0})
        if is_bad:
            send = code == "A1-DISK" or (not last["bad"]) or (now - last["sent"] >= REMIND_S)   # 로그 새 줄은 사건: 늘 한 번 전달
            new[code] = {"bad": True, "sent": now if send else last["sent"]}
            if send:
                bodies.append("경보 %s %s" % (code, stamp))
        else:
            new[code] = {"bad": False, "sent": 0}
            if last["bad"] and code != "A1-DISK":      # 로그 새 줄은 사건이지 상태가 아님: 회복 알림 없음
                bodies.append("회복 %s %s" % (code, stamp))
    n_bad = sum(1 for v in bad.values() if v)
    hb = "박동 %s 이상 %d건" % (stamp, n_bad)
    return hb, bodies, new, total


def call(api, method, path, body, token):
    req = urllib.request.Request(api + path, data=json.dumps({"body": body}).encode(), method=method,
                                 headers={"Authorization": "Bearer " + token, "Content-Type": "application/json",
                                          "Accept": "application/vnd.github+json"})
    return urllib.request.urlopen(req, timeout=20).status


def main(argv=None):
    ap = argparse.ArgumentParser()
    for k in ("--api", "--issue", "--comment-id", "--token-file", "--unit", "--alerts-dir", "--state"):
        ap.add_argument(k, required=True)
    ap.add_argument("--ledger")      # 없으면 정체(active 인데 멈춤) 점검 안 함: 폴더 통과 권한 없이 도는 기본 모드
    ap.add_argument("--stall-s", type=int, default=2100)
    ap.add_argument("--token-days", type=int, default=90)
    ap.add_argument("--addr-file")
    ap.add_argument("--addr-max-days", type=int, default=90)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--maint-minutes", type=int)   # 점검 시작: 지금부터 N분(최대 120) 점검 표시 후 박동 1회
    a = ap.parse_args(argv)
    now = time.time()
    if a.maint_minutes:
        os.makedirs(a.state, exist_ok=True); open(os.path.join(a.state, "maint"), "w").write(str(int(now + min(a.maint_minutes, 120) * 60)))
    hb, bodies, new, total = plan(a, now)
    reqs = [("POST", "/issues/%s/comments" % a.issue, b) for b in bodies] + [("PATCH", "/issues/comments/%s" % a.comment_id, hb)]
    if a.dry_run:
        for m, p, b in reqs:
            print(m, p, b)
        return 0
    try:
        token = open(a.token_file).read().strip()
        for m, p, b in reqs:
            call(a.api, m, p, b, token)
    except Exception as e:     # 401·403·404·연결 실패·토큰 파일 없음: 상태를 확정하지 않고 다음에 다시
        fails = os.path.join(a.state, "api-fail")
        os.makedirs(a.state, exist_ok=True)
        n = (int(open(fails).read() or 0) if os.path.exists(fails) else 0) + 1
        open(fails, "w").write(str(n))
        print("A1-API-FAIL 연속 %d회 (%s)" % (n, type(e).__name__), file=sys.stderr)
        return 2
    if total is not None:
        save_state(a, new, total)
    try:
        os.remove(os.path.join(a.state, "api-fail"))
    except OSError:
        pass
    return 0


def stale(updated_at_iso, now, limit_s=1800):
    """GitHub 쪽(hq-watcher) 판정: 박동 댓글 updated_at 이 limit_s 보다 오래됐거나 미래거나 읽지 못하면 True(=실패로 끝낸다).
    서버가 꺼졌거나 네트워크가 끊겨 박동도 못 올리는 경우는 이것만 잡는다."""
    try:
        t = calendar.timegm(time.strptime(updated_at_iso, "%Y-%m-%dT%H:%M:%SZ"))
    except (ValueError, TypeError):
        return True
    return not (0 <= now - t <= limit_s)


if __name__ == "__main__":
    sys.exit(main())
