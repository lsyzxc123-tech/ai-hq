"""저장소별 GitHub Actions 실행 신호등 (읽기만, 비용 0).

저장소마다 최근 실행 목록을 읽어 상태를 정한다. 못 읽으면 '모름' — 지어내지 않는다.
- 빨강: 예약(schedule) 실행이 평소 간격보다 한참 안 옴 (평소 간격 = 최근 예약 실행 사이의 중앙값, 마지막 실행이 그 2.5배보다 오래됨)
  단 워크플로에 적힌 cron 으로 보면 다음 예정 회차가 아직 안 온 때(주말을 쉬는 예약의 주말, 하루 여러 번 몰린 예약의 밤 공백)는
  빨강 대신 노랑 '예약 쉬는 구간일 수 있음'으로 남기고 다음 예정 회차 시각을 적는다. 그 회차 뒤 평소 간격의 절반이 지나도 안 오면 빨강.
  → 알아채는 시각(노랑이든 빨강이든)은 전과 같고, 빨강은 '예정 회차를 실제로 놓쳤다'는 뜻만 남는다.
  cron 을 못 읽거나 전부 해석하지 못하면 중앙값 기준 그대로 빨강 — 모르면 느슨한 쪽으로 가지 않는다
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
CRON_KEY_RE = re.compile(r"""^(?!\s*#).*?(?<![\w-])["']?cron["']?\s*:""", re.M)
ESC_KEY_RE = re.compile(r"""^(?!\s*#)[^#\n]*"[^"\n]*\\[^"\n]*"\s*:""", re.M)   # 역슬래시로 풀어 쓴 키("cr\x6fn") = 못 읽은 것으로
TZ_KEY_RE = re.compile(r"""^(?!\s*#).*?(?<![\w-])["']?timezone["']?\s*:""", re.M)
_NUM = r"\d+(?:-\d+)?"
FIELD_RE = re.compile(rf"^(?:\*|\*/\d+|{_NUM}(?:,{_NUM})*)$")


def cron_lines(text):
    """워크플로 파일 글 → 적힌 cron 식 목록 (주석 처리된 줄은 뺌). 하나라도 확실히 못 읽으면 None:
    'cron' 키가 있는 줄 수와 읽어 낸 식 수가 다르거나(다른 YAML 모양이 섞임), 시간대 키·역슬래시로 풀어 쓴 키가 있거나, cron 이 없거나,
    뜻 그대로 해석할 수 없는 식(cron_ok 밖)이 하나라도 섞였을 때."""
    text = text or ""
    found = [m.group(2).strip() for m in CRON_RE.finditer(text)]
    if not found or len(found) != len(CRON_KEY_RE.findall(text)) or TZ_KEY_RE.search(text) or ESC_KEY_RE.search(text) \
            or not all(cron_ok(c) for c in found):
        return None
    return found


def cron_ok(expr):
    """schedwatch 가 뜻 그대로 해석하는 모양만 True: '분 시 * * 요일', 칸은 * · */n · 숫자·범위 목록."""
    f = str(expr).split()
    if len(f) != 5 or f[2] != "*" or f[3] != "*" or not all(FIELD_RE.fullmatch(x) for x in (f[0], f[1], f[4])):
        return False
    for x, hi in ((f[0], 59), (f[1], 23), (f[4], 6)):   # 요일은 0~6 만 (7 을 일요일로 읽는 것은 구현마다 달라 받지 않음)
        if x.startswith("*/"):
            if not 1 <= int(x[2:]) <= hi:
                return False
        elif x != "*" and any(int(n) > hi for n in re.findall(r"\d+", x)):
            return False
    return True


def next_slot(crons, last):
    """마지막 예약 실행(last) 뒤 첫 예정 회차 (UTC). 판단 못 하면 None (= 중앙값 기준 그대로)."""
    try:
        import schedwatch
        if not crons or not all(cron_ok(c) for c in crons):
            return None
        nxt = [t for c in crons for t in schedwatch.slots(c, last + timedelta(seconds=1), last + timedelta(days=15))]
        return min(nxt) if nxt else None
    except Exception:
        return None


def _rest_until(crons, run, last, med_h):
    """중앙값 기준으로는 늦었지만 적힌 cron 으로는 아직 '쉬는 구간'일 수 있으면 → (다음 예정 회차, 빨강이 되는 시각). 아니면 None.
    빨강이 되는 시각 = 다음 예정 회차 + 평소 간격의 절반. cron 을 못 얻으면(없음·오류) None = 빨강 유지."""
    if not crons:
        return None
    try:
        nxt = next_slot(crons(run), last)
        return (nxt, nxt + timedelta(hours=med_h / 2)) if nxt else None
    except Exception:
        return None


def judge(runs, now=None, private=False, intended=None, crons=None):
    """runs = workflow_runs 목록(최신순). → (상태, 한 줄 설명, 마지막 실행 시각 또는 None).
    intended(run) 이 True 면 '의도된 실패'(닫히거나 머지된 PR 의 auto-merge-ok 실패)라서 노랑에서 뺀다.
    crons(run) = 그 워크플로에 적힌 cron 식 목록(못 읽으면 None). 중앙값 기준으로 늦어 보일 때만 부른다.
    늦어 보이는데 적힌 cron 의 다음 예정 회차(+평소 간격의 절반)가 아직 안 지났으면 빨강이 아니라 노랑 '쉬는 구간일 수 있음'."""
    now = now or datetime.now(timezone.utc)
    runs = [r for r in runs if r.get("status") == "completed" or r.get("conclusion")]
    if not runs:
        return "—", "실행 기록 없음", None
    last = max(_t(r["created_at"]) for r in runs)
    notes, late, rest, failed, blocked = [], [], [], [], []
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
            if med > 0 and age > max(2.5 * med, 2):
                gap = _rest_until(crons, wf[0], sched[0], med)
                if gap and now <= gap[1]:
                    rest.append(f"{name}: {age:.0f}시간째 예약 실행 없음, 다음 예정 회차 {gap[0].astimezone(KST).strftime('%m-%d %H:%M')} KST")
                else:
                    late.append(f"{name}: 평소 {med:.0f}시간마다인데 {age:.0f}시간째 예약 실행 없음" if med >= 1 else f"{name}: 예약 실행 {age:.0f}시간째 없음")
    if late:
        return "빨강", "예약이 안 돔 — " + " · ".join(late[:2]), last
    rest_note = "예약 쉬는 구간일 수 있음 (적힌 cron 기준, 아직 놓친 회차 없음) — " + " · ".join(rest[:2]) if rest else ""
    if failed:
        return "노랑", "마지막 실행 실패 — " + ", ".join(failed[:3]) + (f" (한도 막힘 {len(blocked)}개 별도)" if blocked else "") \
            + (" · " + rest_note if rest else ""), last
    if rest:
        return "노랑", rest_note, last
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
            out = cron_lines(base64.b64decode(d["content"]).decode("utf-8"))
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
