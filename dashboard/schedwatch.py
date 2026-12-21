"""예약 감시 (P0-A, 2026-12-09): 업무별 예정 회차·기한으로 예약 누락과 실행 상태를 판정한다. **읽기 전용** — 깨우기·재실행·알림 발송을 하지 않는다.

왜: heal.py 는 '새 문제' 창이 매시 회차 시절 값(65분)이라 6시간 간격 회차에선 대부분 못 보고, 늦음 문턱도 중앙 간격×2.5 라
대시보드가 하루 넘게 안 돌아도 경보가 없었다 (12-09 실측). 이 파일은 heal 정책을 바꾸지 않고 판정만 따로 한다.

상태 (한 회차·업무에 여러 개가 같이 붙을 수 있다):
  MISSED          예약 미실행 — 기한(deadline_min)까지 그 회차 창에 실행(예약·수동 깨우기 모두)이 하나도 없음
  LATE            지연 실행 — 일한 실행이 on_time_min 뒤에 시작
  FAILED          실행 실패 — 그 회차 창에 일한 실행 없이 실패만 있음
  SKIPPED         건너뜀 — 그 회차 창에 일한 실행 없이 '건너뜀'(성공이지만 작업 단계가 skipped)만 있음
  OUTPUT_MISSING  결과물 누락 — 일한 실행 뒤 within_min 안에 결과 저장소 커밋이 없음
  STALE           오래된 자료 — 마지막 정상 결과가 stale_h 보다 오래됨 (업무 단위)
  WATCHER_MISSING 감시 자체 미실행 — role watcher 업무의 MISSED·STALE
정상 회차는 상태가 비어 있다. 아직 기한 전이고 실행이 없거나 도는 중이면 판정하지 않는다(PENDING).

회차 창 = [예정 시각 − 2분, 다음 예정 시각). 그 창에 시작한 실행이 그 회차 것이다. 일한 실행 = 성공했고 건너뛴 작업(job)이 없는 실행.
같은 창의 두 번째 일한 실행(중복)은 여기서 판정하지 않는다 (엔진 게이트 회차 ID 결함은 위험 장부 R7 쪽에서 본다).

경보(채팅 올림)는 상태 파일 없이 중복을 줄인다: 판정 기준 시각이 최근 lookback_h(기본 6.5시간 = 예약 작업 회차 간격 + 여유) 안이고
오늘 아침 요약(KST 09시) 뒤인 것만 '새 것'. 지연(LATE)은 아침 요약에만 넣는다.
KST 09~11시 회차(하루 한 번)에는 지난 24시간 문제를 모두 요약한다 (밤사이·빠진 회차 경보 회수).
output.mode=latest: 결과 저장소를 강제 push 로 한 커밋만 남기는 경우(ai-hq-dashboard) 가장 최근 일한 실행만 결과물을 본다.
한계: 다음 회차 창까지 밀린 예약 실행은 다음 회차 것으로 센다 (GitHub 는 실행이 어느 예약 회차 것인지 알려 주지 않음) → 앞 회차는 미실행으로 보인다.

실행:
  python dashboard/schedwatch.py [--json] [--all]       # 판정 (GitHub API 읽기만). --all = 24시간 전부
  python dashboard/schedwatch.py watcher-check           # 공개 Actions(hq-watcher.yml)용: Claude 예약 작업이 연속 2회 미실행이면 종료 코드 1, 출력 없음
"""
import argparse
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
TABLE = HERE / "schedules.json"
OWNER = "lsyzxc123-tech"
KST = timezone(timedelta(hours=9))
FAILED = {"failure", "timed_out", "startup_failure"}
EARLY_MIN = 2
RETRY_GRACE_MIN = 30
LOOKBACK_H = 6.5
HORIZON_H = 30
SUMMARY_LOOKBACK_H = 24
SUMMARY_ONLY = {"LATE"}  # 지연은 흔하고(GitHub 예약 지연) 결과는 나왔으므로 아침 요약에만
SUMMARY_HOURS = (9, 10, 11)  # KST. precheck.ALERT_HOURS 와 같게: 09:13 회차가 늦어도 요약이 나옴 (회차 간격 6시간이라 하루 한 번)
LABEL = {"MISSED": "예약 미실행", "LATE": "지연 실행", "FAILED": "실행 실패", "SKIPPED": "건너뜀",
         "OUTPUT_MISSING": "결과물 누락", "STALE": "오래된 자료", "WATCHER_MISSING": "감시 자체 미실행"}
STATES = tuple(LABEL)


def load(path=TABLE):
    return json.loads(Path(path).read_text(encoding="utf-8"))["tasks"]


def _t(s):
    if not s:
        return None
    return datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)


def _field(spec, lo, hi):
    out = set()
    for part in spec.split(","):
        step = 1
        if "/" in part:
            part, s = part.split("/")
            step = int(s)
        if part == "*":
            a, b = lo, hi
        elif "-" in part:
            a, b = (int(x) for x in part.split("-"))
        else:
            a = b = int(part)
        if not (lo <= a <= b <= hi) or step < 1:
            raise ValueError(f"cron 값 범위 밖: {spec}")
        out.update(range(a, b + 1, step))
    return out


def parse_cron(expr):
    """'분 시 일 월 요일' (일·월은 * 만). → (분 집합, 시 집합, 요일 집합 0=일)."""
    f = expr.split()
    if len(f) != 5 or f[2] != "*" or f[3] != "*":
        raise ValueError(f"지원하지 않는 cron: {expr}")
    dow = _field(f[4], 0, 7)
    return _field(f[0], 0, 59), _field(f[1], 0, 23), {d % 7 for d in dow}


def slots(expr, start, end):
    """[start, end] 안의 예정 시각 (UTC, 오름차순)."""
    mins, hours, dows = parse_cron(expr)
    out = []
    day = start.replace(hour=0, minute=0, second=0, microsecond=0)
    while day <= end:
        if (day.weekday() + 1) % 7 in dows:
            for h in sorted(hours):
                for m in sorted(mins):
                    t = day.replace(hour=h, minute=m)
                    if start <= t <= end:
                        out.append(t)
        day += timedelta(days=1)
    return out


def _next_slot(expr, t):
    nxt = slots(expr, t + timedelta(minutes=1), t + timedelta(days=8))
    return nxt[0] if nxt else None


def shortfall(cron, runs, now, days=7, min_ratio=0.5, min_slots=6):
    """How much of a declared cron the runs really cover (읽기 전용 순수 함수, 아직 판정·경보에 연결 안 됨).
    covered = 예정 회차 중 그 회차 창 [회차-EARLY_MIN, 다음 회차-EARLY_MIN)에 실행(예약 또는 깨우기)이 하나라도 있는 수.
    한 회차에 여러 번 돌아도 한 번으로 세고(dup_slots 에 따로), 회차 수가 min_slots 미만이면 판정하지 않는다.
    flagged = 덮은 비율이 min_ratio 미만. 업무 표(schedules.json)에 없는 예약의 선언 대비 실제 횟수 부족을 보는 용도:
    GitHub 예약은 최선 노력이라 자주 도는 cron 일수록 밀리거나 빠진다 (예: 20분 예약이 하루 두세 번)."""
    start = now - timedelta(days=days)
    times = slots(cron, start, now)
    mine = [r for r in (runs or []) if _usable(r) and _t(r["created_at"]) and start <= _t(r["created_at"]) <= now]
    covered, dup_slots = 0, []
    for s in times:
        nxt = _next_slot(cron, s) or (now + timedelta(days=1))
        lo, hi = s - timedelta(minutes=EARLY_MIN), nxt - timedelta(minutes=EARLY_MIN)
        hit = [r for r in mine if lo <= _t(r["created_at"]) < hi]
        if hit:
            covered += 1
        if len(hit) > 1:
            dup_slots.append(s)
    ratio = covered / len(times) if times else None
    return {"expected": len(times), "covered": covered, "ratio": ratio, "dup_slots": dup_slots,
            "runs": len(mine), "flagged": bool(times) and len(times) >= min_slots and ratio < min_ratio}


def _usable(run):
    return run.get("event") in ("schedule", "workflow_dispatch") and run.get("head_branch") in (None, "main")


def classify_run(run, jobs):
    """→ 'work' | 'skipped' | 'failed' | 'running' | 'other'. jobs = 그 실행의 job 목록 또는 None(모름)."""
    if run.get("status") != "completed":
        return "running"
    c = run.get("conclusion")
    if c in FAILED:
        return "failed"
    if c == "success":
        if jobs and any(j.get("conclusion") == "skipped" for j in jobs):
            return "skipped"
        return "work"
    if c == "skipped":
        return "skipped"
    return "other"  # cancelled 등


def _commit_times(commits, prefix=None):
    out = []
    for c in commits or []:
        msg = ((c.get("commit") or {}).get("message") or "")
        if prefix and not msg.startswith(prefix):
            continue
        t = _t(((c.get("commit") or {}).get("committer") or {}).get("date"))
        if t:
            out.append(t)
    return sorted(out)


def evaluate(task, now, runs=None, jobs=None, commits=None, out_commits=None, horizon_h=HORIZON_H):
    """한 업무 판정 → [{task, name, slot, states, at, note}] (states 가 빈 정상 회차는 빼고, PENDING 도 뺌).
    runs = 워크플로 실행 목록(최신순 아무거나), jobs = {run_id: [job…]}, commits = kind commits 의 커밋 목록,
    out_commits = output 저장소 커밋 목록. 순수 함수 (API 호출 없음)."""
    jobs = jobs or {}
    tid, name = task["id"], task.get("name", task["id"])
    watcher = task.get("role") == "watcher"
    found = []
    kind = task["kind"]
    if kind == "fresh":
        rs = sorted([r for r in (runs or []) if _usable(r)], key=lambda r: r["created_at"], reverse=True)
        ok = [r for r in rs if classify_run(r, jobs.get(r.get("id"))) == "work"]
        last_ok = _t((ok[0].get("updated_at") or ok[0]["created_at"])) if ok else None
        done = [r for r in rs if r.get("status") == "completed"]
        if done and classify_run(done[0], jobs.get(done[0].get("id"))) == "failed":
            found.append({"task": tid, "name": name, "slot": None, "states": ["FAILED"], "at": _t(done[0].get("updated_at") or done[0]["created_at"]),
                          "note": "마지막 실행 실패"})
        st = _stale(task, last_ok, now)
        if st:
            if watcher:
                st["states"].append("WATCHER_MISSING")
            found.append(st)
        return found

    start = now - timedelta(hours=horizon_h)
    if task.get("active_from"):  # 예약이 생기기 전 회차는 판정하지 않음 (새 워크플로가 '미실행'으로 오탐되지 않게)
        start = max(start, _t(task["active_from"]))
    times = slots(task["cron"], start, now)
    if kind == "commits":
        ev = _commit_times(commits, task.get("commit_prefix"))
        last_good = ev[-1] if ev else None
    else:
        rs = [r for r in (runs or []) if _usable(r)]
        last_good = None
        works = [r for r in rs if classify_run(r, jobs.get(r.get("id"))) == "work"]
        latest_work = max(works, key=lambda r: r["created_at"])["id"] if works else None
    for s in times:
        nxt = _next_slot(task["cron"], s) or (now + timedelta(days=1))
        lo, hi = s - timedelta(minutes=EARLY_MIN), nxt - timedelta(minutes=EARLY_MIN)
        deadline = s + timedelta(minutes=task["deadline_min"])
        on_time = s + timedelta(minutes=task["on_time_min"])
        states, at, note, retry = [], deadline, "", False
        if kind == "commits":
            mine = [t for t in ev if lo <= t < hi]
            if not mine:
                if now >= deadline:
                    states.append("MISSED")
                    note = "회차 기록 커밋 없음"
                else:
                    continue
            elif mine[0] > on_time:
                states.append("LATE")
                at, note = mine[0], f"{int((mine[0] - s).total_seconds() // 60)}분 늦게 기록"
        else:
            mine = sorted([r for r in rs if lo <= _t(r["created_at"]) < hi], key=lambda r: r["created_at"])
            kinds = [(r, classify_run(r, jobs.get(r.get("id")))) for r in mine]
            work = [r for r, k in kinds if k == "work"]
            if not mine:
                if now >= deadline:
                    states.append("MISSED")
                    note = "그 회차 실행 없음 (예약·깨우기 모두)"
                else:
                    continue
            elif work:
                w = work[0]
                ws = _t(w["created_at"])
                latest_here = next((r for r in work if r["id"] == latest_work), None)
                if ws > on_time:
                    states.append("LATE")
                    at, note = ws, f"{int((ws - s).total_seconds() // 60)}분 늦게 시작"
                out = task.get("output")
                ow = latest_here if (out or {}).get("mode") == "latest" else w  # 강제 push 저장소: 가장 최근 일한 실행만 본다
                if out is not None and ow is not None:
                    os_ = _t(ow["created_at"])
                    end = _t(ow.get("updated_at") or ow["created_at"]) + timedelta(minutes=out.get("within_min", 15))
                    got = [t for t in _commit_times(out_commits) if os_ <= t <= end]
                    if not got and now >= end:
                        states.append("OUTPUT_MISSING")
                        at = end
                        note = (note + " · " if note else "") + f"{out['repo']} 결과 커밋 없음"
                if last_good is None or ws > last_good:
                    last_good = ws
            else:
                ks = {k for _, k in kinds}
                if "running" in ks:
                    if now < deadline:
                        continue
                    found.append({"task": tid, "name": name, "slot": s, "states": ["LATE"], "at": deadline,
                                  "note": "기한이 지났는데 아직 대기·실행 중"})
                    continue
                last = mine[-1]
                at = _t(last.get("updated_at") or last["created_at"])
                # 기한 뒤에 끝난 실패(늦게 뜬 예약 실행이 실패)는 끝난 시각이 판정 시각이다. 기한으로 당겨 적으면 이미 지나간
                # 회차·아침 요약 창 밖이라 실패 줄이 영영 안 나온다 (그 회차는 '미실행'·'지연'으로만 보였음, 12-20 격자 탐색).
                decided = at if at > deadline else min(deadline, at + timedelta(minutes=RETRY_GRACE_MIN))
                if now < decided:
                    continue  # 실패·건너뜀 직후: 재실행·다음 실행이 올 수 있어 기한(또는 30분)까지 판정 보류
                at = decided  # 경보 창은 판정이 난 시각으로 센다: 실패 시각으로 세면 보류 중에 지나간 회차(아침 요약) 뒤 창에서 빠져 영영 안 나옴
                if "failed" in ks:
                    states.append("FAILED")
                    note = "일한 실행 없이 실패"
                    lf = [r for r, k in kinds if k == "failed"][-1]
                    retry = (lf.get("run_attempt") or 1) == 1 and now - _t(lf.get("updated_at") or lf["created_at"]) <= timedelta(hours=6)
                if "skipped" in ks:
                    states.append("SKIPPED")
                    note = (note + " · " if note else "") + "일한 실행 없이 건너뜀"
                if not states:
                    states.append("FAILED")
                    note = "일한 실행 없음 (취소 등)"
        if states:
            if watcher and "MISSED" in states:
                states.append("WATCHER_MISSING")
            found.append({"task": tid, "name": name, "slot": s, "states": states, "at": at, "note": note, "retry": retry})
    if kind == "runs" and task.get("output") and out_commits is not None:
        oc = _commit_times(out_commits)
        last_good = oc[-1] if oc else last_good
    st = _stale(task, last_good, now)
    if st:
        if watcher:
            st["states"].append("WATCHER_MISSING")
        found.append(st)
    return found


def _stale(task, last, now):
    h = task.get("stale_h")
    if not h or (last is not None and now - last <= timedelta(hours=h)):
        return None
    at = (last + timedelta(hours=h)) if last else now
    when = last.astimezone(KST).strftime("%m-%d %H:%M") + " KST" if last else "기록 없음"
    return {"task": task["id"], "name": task.get("name", task["id"]), "slot": None, "states": ["STALE"], "at": at,
            "note": f"마지막 정상 {when} (기준 {h}시간)"}


def pick(findings, now, all_=False, lookback_h=LOOKBACK_H, summary=False, since=None):
    """경보로 올릴 것. summary = 아침 요약(지난 24시간 전부, 지연 포함). 아니면 최근 lookback_h 안 + 오늘 아침 요약 뒤 + 지연 빼고.
    since = 요약 시작을 이보다 앞으로 넓힘 (예약 작업이 연속으로 빠져 경보가 안 나간 구간 회수). all_ = 거르지 않고 전부 (수동 확인용)."""
    if all_:
        return list(findings)
    if summary:
        lo = now - timedelta(hours=SUMMARY_LOOKBACK_H)
        if since is not None:
            lo = min(lo, since)
        return [f for f in findings if f["at"] is not None and (lo < f["at"] <= now or "STALE" in f["states"])]  # 오래된 자료는 지금도 열린 문제
    lo = now - timedelta(hours=lookback_h)
    k = now.astimezone(KST)
    morning = k.replace(hour=SUMMARY_HOURS[0], minute=13, second=0, microsecond=0)  # 아침 회차 예정 시각: 그 전 것은 요약 몫
    if k >= morning:
        lo = max(lo, morning.astimezone(timezone.utc))
    return [f for f in findings if f["at"] is not None and lo < f["at"] <= now and not set(f["states"]) <= SUMMARY_ONLY]


def lines(findings):
    out = []
    for f in sorted(findings, key=lambda f: (f["task"], f["slot"] or f["at"])):
        when = f["slot"].astimezone(KST).strftime("%m-%d %H:%M") + " 회차" if f["slot"] else "업무 전체"
        st = "·".join(LABEL[s] for s in f["states"])
        out.append(f"- {f['name']} · {when} · {st}" + (f" ({f['note']})" if f["note"] else ""))
    return out


# --- GitHub 읽기 (판정 함수와 분리) ---
def _gh(path):
    p = subprocess.run(["gh", "api", "-X", "GET", path], capture_output=True, text=True, timeout=60)
    if p.returncode != 0:
        return None
    return json.loads(p.stdout)


def _since(now, h=HORIZON_H + 1):
    return (now - timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ")


COMMIT_PAGES = 10  # 100개×10쪽. 보관함은 bridge claim·seen 줄로 하루 100커밋을 넘김 (12-16 실측: 31시간 158개)


def _commits(gh, repo, since):
    """since 이후 커밋 전부(쪽 넘김). 못 읽거나 상한까지 꽉 차면 None (일부만 보고 '미실행' 오탐하지 않게, fail closed)."""
    out = []
    for page in range(1, COMMIT_PAGES + 1):
        c = gh(f"repos/{OWNER}/{repo}/commits?per_page=100&page={page}&since={since}")
        if not isinstance(c, list):
            return None
        out.extend(c)
        if len(c) < 100:
            return out
    return None


def fetch(task, now, gh=_gh):
    """→ (evaluate 인자 dict, 못 읽은 것 목록)."""
    lost, kw = [], {}
    if task["kind"] in ("runs", "fresh"):
        d = gh(f"repos/{OWNER}/{task['repo']}/actions/workflows/{task['workflow']}/runs?per_page=60&created=%3E%3D{_since(now)}")
        if d is None:
            return None, [task["repo"]]
        runs = d.get("workflow_runs") or []
        jobs = {}
        for r in runs if task["kind"] == "runs" else []:  # fresh 는 건너뜀 판정이 없어 job 을 안 읽음 (호출 수 줄이기)
            if r.get("status") == "completed" and r.get("conclusion") == "success" and _usable(r):
                j = gh(f"repos/{OWNER}/{task['repo']}/actions/runs/{r['id']}/jobs?per_page=50")
                jobs[r["id"]] = (j or {}).get("jobs") if j else None
        kw.update(runs=runs, jobs=jobs)
        out = task.get("output")
        if out:
            c = _commits(gh, out["repo"], _since(now))
            if c is None:
                lost.append(out["repo"])
            kw["out_commits"] = c
    elif task["kind"] == "commits":
        c = _commits(gh, task["repo"], _since(now))
        if c is None:
            return None, [task["repo"]]
        kw["commits"] = c
    return kw, lost


def run_all(now=None, tasks=None, gh=_gh):
    """→ (판정 목록, 못 읽은 저장소). 못 읽은 업무는 판정하지 않고 lost 에 남긴다 (조용한 실패 방지)."""
    now = now or datetime.now(timezone.utc)
    found, lost = [], []
    for t in tasks if tasks is not None else load():
        kw, miss = fetch(t, now, gh)
        lost += miss
        if kw is None:
            continue
        if t.get("output") and kw.get("out_commits") is None:
            kw.pop("out_commits", None)
            t = {**t, "output": None}
        found += evaluate(t, now, **kw)
    return found, sorted(set(lost))


def round_lines(now=None, gh=_gh, force_all=False):
    """예약 작업 회차용 경보 줄 (없으면 빈 목록). 이 함수는 그 예약 작업(hq-routine) 안의 gate 에서만 불린다.
    - KST 09~11시 회차, 또는 오늘 아침(09:13) 회차가 안 돈 날의 첫 회차 = 24시간 요약.
    - 자기 자신(hq-routine)의 지금 회차·오래된 자료는 빼고 본다 (돌고 있으니 살아 있음, 기록 커밋은 gate 뒤에 생김).
    - heal 이 방금 재실행을 맡은 실패(허용 목록·첫 시도·6시간 안)는 요약이 아니면 빼고 heal 알림에 맡긴다.
    - 못 읽은 저장소 줄은 요약 때만."""
    now = now or datetime.now(timezone.utc)
    found, lost = run_all(now, gh=gh)
    tb = {t["id"]: t for t in load()}
    rt = tb.get("hq-routine")
    if rt:
        cur = slots(rt["cron"], now - timedelta(hours=24), now + timedelta(minutes=EARLY_MIN))
        cur = cur[-1] if cur else None
        found = [f for f in found if not (f["task"] == "hq-routine" and (f["slot"] == cur or f["slot"] is None))]
    k = now.astimezone(KST)
    morning = k.replace(hour=SUMMARY_HOURS[0], minute=13, second=0, microsecond=0).astimezone(timezone.utc)
    missed_morning = any(f["task"] == "hq-routine" and f["slot"] == morning and "MISSED" in f["states"] for f in found)
    summary = force_all or k.hour in SUMMARY_HOURS or (now > morning and missed_morning)
    # 경보를 내는 이 예약 작업이 연속으로 빠졌으면, 마지막으로 돈 회차 뒤에 생긴 문제는 아무도 올리지 않았다 → 요약 시작을 그 회차로 넓힌다.
    since, gap_note = None, ""
    if rt:
        missed_rt = {f["slot"] for f in found if f["task"] == "hq-routine" and f["slot"] and "MISSED" in f["states"]}
        past = [x for x in slots(rt["cron"], now - timedelta(hours=HORIZON_H), now) if x != cur and x < now]
        ran = [x for x in past if x not in missed_rt]
        gap = [x for x in past if x in missed_rt and (not ran or x > ran[-1])]  # 마지막으로 돈 회차 뒤 연속으로 빠진 회차
        if gap:
            summary = True
            since = ran[-1] if ran else now - timedelta(hours=HORIZON_H)
            if not ran:  # 감시 범위 안에 돈 회차가 하나도 없음 → 그보다 앞의 문제는 이 판정으로 못 회수
                gap_note = (f"- 감시 공백: 지난 {HORIZON_H}시간 동안 예약 작업 회차 기록이 없음. "
                            f"그보다 앞 구간의 문제는 판정 못 함 — 수동 확인 필요")
    sel = pick(found, now, summary=summary, since=since)
    if not summary:
        try:
            import heal
            allow = heal.ALLOW
        except Exception:
            allow = set()
        sel = [f for f in sel if not (f.get("retry") and f["states"] == ["FAILED"]
                                      and (tb.get(f["task"], {}).get("repo"), tb.get(f["task"], {}).get("workflow")) in allow)]
    out = lines(sel)
    if gap_note:
        out.append(gap_note)
    if lost and summary:
        out.append(f"- 감시가 못 읽은 저장소: {', '.join(lost)} (그 업무는 이번에 판정 못 함)")
    if out:
        head = "감시 경보: 지난 24시간 예약·실행 이상" if summary else "감시 경보: 새 예약·실행 이상"
        return [f"{head} {len(sel)}건"] + out
    return []


def watcher_check(now=None, gh=_gh):
    """Claude 예약 작업(hq-routine)이 지난 회차 2번 연속 미실행이면 True. 못 읽으면 None."""
    now = now or datetime.now(timezone.utc)
    t = next(x for x in load() if x["id"] == "hq-routine")
    kw, _ = fetch(t, now, gh)
    if kw is None:
        return None
    miss = sorted([f for f in evaluate(t, now, **kw) if f["slot"] is not None], key=lambda f: f["slot"])
    past = [s for s in slots(t["cron"], now - timedelta(hours=HORIZON_H), now) if now >= s + timedelta(minutes=t["deadline_min"])]
    last2 = past[-2:]
    missed = {f["slot"] for f in miss if "MISSED" in f["states"]}
    if not (len(last2) == 2 and all(s in missed for s in last2)):
        return False
    ev = _commit_times(kw.get("commits"), t.get("commit_prefix"))
    return not any(x > last2[-1] for x in ev)  # 그 뒤 회차 기록이 생겼으면 되살아난 것


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", nargs="?", default="check", choices=["check", "watcher-check"])
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--all", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "watcher-check":
        r = watcher_check()
        sys.exit(1 if r is None or r else 0)
    now = datetime.now(timezone.utc)
    found, lost = run_all(now)
    sel = pick(found, now, all_=a.all)
    if a.json:
        print(json.dumps({"findings": [{**f, "slot": f["slot"].isoformat() if f["slot"] else None, "at": f["at"].isoformat()} for f in sel],
                          "unreadable": lost}, ensure_ascii=False, indent=1))
    else:
        for line in lines(sel):
            print(line)
        if lost:
            print(f"못 읽음: {', '.join(lost)}")


if __name__ == "__main__":
    main()
