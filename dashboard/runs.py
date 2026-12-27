"""저장소별 GitHub Actions 실행 신호등 (읽기만, 비용 0).

저장소마다 최근 실행 목록을 읽어 상태를 정한다. 못 읽으면 '모름' — 지어내지 않는다.
- 빨강: 예약(schedule) 실행이 평소 간격보다 한참 안 옴 (평소 간격 = 최근 예약 실행 사이의 중앙값, 마지막 실행이 그 2.5배보다 오래됨)
  단 워크플로에 적힌 cron 으로 보면 아직 늦지 않은 때(주말을 쉬는 예약의 월요일, 하루 여러 번 몰린 예약의 밤 공백)는 빨강이 아니다:
  마지막 예약 실행 뒤 '예정 회차 2개 + 평소 간격의 절반'이 지나야 늦은 것으로 본다(일정한 예약에서는 위 2.5배와 같은 시점).
  cron 을 못 읽거나 해석 못 하면 위 중앙값 기준 그대로(빨강) — 모르면 느슨한 쪽으로 가지 않는다
- 막힘: 비공개 저장소의 실행이 몇 초 만에 죽음 = 무료 Actions 한도 초과로 시작 못 함 (코드 오류 아님. 한도는 매달 1일 풀림). 실행 시작~끝이 6초 이하인 실패로 판정(안내 문구는 목록 API 에 없음)
- 노랑: 워크플로의 가장 최근 실행이 실패 (7일 안 것만, 이름을 적음. 한도에 막힌 것은 뺌)
- 초록: 위 둘 다 아님
- 실행 기록 없음: '—' (예약·실행이 없는 저장소)
실행: build.py 가 부른다.
"""
import base64
import json
import re
import statistics
import subprocess
from datetime import datetime, timezone, timedelta

import schedwatch

OWNER = "lsyzxc123-tech"
KST = timezone(timedelta(hours=9))
FAILED = {"failure", "timed_out", "startup_failure"}


def _api(path):
    try:
        out = subprocess.run(["gh", "api", "-X", "GET", path], capture_output=True, text=True, timeout=60)
        return json.loads(out.stdout) if out.returncode == 0 else None
    except Exception:
        return None


def _t(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


BLOCKED_SECS = 6


def _blocked(r):
    try:
        return r.get("conclusion") == "failure" and (_t(r["updated_at"]) - _t(r["run_started_at"])).total_seconds() <= BLOCKED_SECS
    except Exception:
        return False


CRON_RE = re.compile(r"""^\s*-\s*cron:\s*(['"]?)([^'"#\n]+?)\1\s*(?:#.*)?$""", re.M)


def cron_lines(text):
    """워크플로 파일 글 → 적힌 cron 식 목록 (주석 처리된 줄은 뺌)."""
    return [m.group(2).strip() for m in CRON_RE.finditer(text or "")]


def not_due_yet(crons, last, now, med_h):
    """적힌 cron 으로 볼 때 아직 늦지 않았으면 True. 판단 못 하면 False (= 중앙값 기준을 그대로 따름).
    늦음 = 마지막 예약 실행(last) 뒤 예정 회차가 2개 지나고, 평소 간격(med_h 시간)의 절반이 더 지남
    (그 여유는 다음 예정 회차까지 간격의 절반을 넘지 않는다).
    일정한 간격 예약에서는 '평소 간격의 2.5배'와 같은 시점이고, 쉬는 날·밤 공백이 낀 때에만 달라진다."""
    try:
        if not crons:
            return False
        nxt = sorted({t for c in crons for t in schedwatch.slots(c, last + timedelta(minutes=1), last + timedelta(days=22))})
        if len(nxt) < 3:
            return False
        return now <= nxt[1] + min((nxt[2] - nxt[1]) / 2, timedelta(hours=med_h / 2))
    except Exception:
        return False


def _excused(crons, run, last, now, med_h):
    """중앙값 기준으로는 늦었지만 적힌 cron 으로는 아직 늦지 않았는가. cron 을 못 얻으면(없음·오류) False = 빨강 유지."""
    if not crons:
        return False
    try:
        return not_due_yet(crons(run), last, now, med_h)
    except Exception:
        return False


def judge(runs, now=None, private=False, intended=None, crons=None):
    """runs = workflow_runs 목록(최신순). → (상태, 한 줄 설명, 마지막 실행 시각 또는 None).
    intended(run) 이 True 면 '의도된 실패'(닫히거나 머지된 PR 의 auto-merge-ok 실패)라서 노랑에서 뺀다.
    crons(run) = 그 워크플로에 적힌 cron 식 목록(못 읽으면 None). 중앙값 기준으로 늦어 보일 때만 부른다."""
    now = now or datetime.now(timezone.utc)
    runs = [r for r in runs if r.get("status") == "completed" or r.get("conclusion")]
    if not runs:
        return "—", "실행 기록 없음", None
    last = max(_t(r["created_at"]) for r in runs)
    notes, late, failed, blocked = [], [], [], []
    by = {}
    for r in runs:
        by.setdefault(r.get("workflow_id"), []).append(r)
    for wf in by.values():
        wf.sort(key=lambda r: r["created_at"], reverse=True)
        name = wf[0].get("name") or "?"
        if wf[0].get("conclusion") in FAILED and (now - _t(wf[0]["created_at"])).days < 7 and not (intended and intended(wf[0])):
            (blocked if private and _blocked(wf[0]) else failed).append(name)
        sched = [_t(r["created_at"]) for r in wf if r.get("event") == "schedule"][:7]
        if len(sched) >= 3 and not private:  # 비공개는 Actions 를 일부러 끔 → 예약 없음은 경보 아님
            gaps = [(a - b).total_seconds() / 3600 for a, b in zip(sched, sched[1:])]
            med = statistics.median(gaps)
            age = (now - sched[0]).total_seconds() / 3600
            if med > 0 and age > max(2.5 * med, 2) and not _excused(crons, wf[0], sched[0], now, med):
                late.append(f"{name}: 평소 {med:.0f}시간마다인데 {age:.0f}시간째 예약 실행 없음" if med >= 1 else f"{name}: 예약 실행 {age:.0f}시간째 없음")
    if late:
        return "빨강", "예약이 안 돔 — " + " · ".join(late[:2]), last
    if failed:
        return "노랑", "마지막 실행 실패 — " + ", ".join(failed[:3]) + (f" (한도 막힘 {len(blocked)}개 별도)" if blocked else ""), last
    if blocked:
        return "막힘", "무료 Actions 한도 초과로 시작 못 함 (코드 오류 아님, 매달 1일 풀림) — " + ", ".join(blocked[:3]), last
    return "초록", "최근 실행 정상", last


def intended_failure(repo, run, api=None):
    """4단계 PR 은 자동 머지를 막으려고 PR 시험의 auto-merge-ok 가 일부러 실패한다. 그 PR 이 이미 닫히거나 머지됐으면 의도된 실패.
    좁게만 본다: pull_request 실행 + 같은 저장소 브랜치 + 그 브랜치의 PR 이 전부 닫힘 + 실패한 작업이 auto-merge-ok 뿐.
    열린 PR·main·다른 작업 실패·확인 못 한 경우는 전부 False (노랑 유지)."""
    api = api or _api
    try:
        if run.get("event") != "pull_request" or not run.get("head_branch"):
            return False
        if (run.get("head_repository") or {}).get("full_name") != f"{OWNER}/{repo}":
            return False
        prs = api(f"repos/{OWNER}/{repo}/pulls?state=all&per_page=100&head={OWNER}:{run['head_branch']}")
        if not prs or any(p.get("state") != "closed" for p in prs):
            return False
        jobs = api(f"repos/{OWNER}/{repo}/actions/runs/{run['id']}/jobs?per_page=100")
        failed = [j.get("name") for j in (jobs or {}).get("jobs", []) if j.get("conclusion") in FAILED]
        return bool(failed) and set(failed) == {"auto-merge-ok"}
    except Exception:
        return False


def workflow_crons(repo, run, api=None, cache=None):
    """실행이 속한 워크플로 파일(기본 가지)에서 cron 식을 읽는다. 못 읽으면 None."""
    api = api or _api
    path = run.get("path")
    if not path:
        return None
    path = path.split("@")[0]
    key = (repo, path)
    if cache is not None and key in cache:
        return cache[key]
    out = None
    try:
        d = api(f"repos/{OWNER}/{repo}/contents/{path}")
        if isinstance(d, dict) and d.get("encoding") == "base64":
            out = cron_lines(base64.b64decode(d["content"]).decode("utf-8")) or None
    except Exception:
        out = None
    if cache is not None:
        cache[key] = out
    return out


def collect(repo_names, private=frozenset()):
    now = datetime.now(timezone.utc)
    rows = []
    cache = {}
    for name in repo_names:
        d = _api(f"repos/{OWNER}/{name}/actions/runs?per_page=40")
        if d is None:
            rows.append({"repo": name, "state": "모름", "note": "읽지 못함 (토큰 범위 밖이거나 오류)", "last_kst": "", "hours_ago": None})
            continue
        state, note, last = judge(d.get("workflow_runs") or [], now, name in private, lambda r, n=name: intended_failure(n, r),
                                  crons=lambda r, n=name: workflow_crons(n, r, cache=cache))
        rows.append({"repo": name, "state": state, "note": note,
                     "last_kst": last.astimezone(KST).strftime("%m-%d %H:%M") if last else "",
                     "hours_ago": round((now - last).total_seconds() / 3600, 1) if last else None})
    return rows
