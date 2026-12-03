"""GitHub Actions 이번 달 사용량 추정 (계정 무료 분 대비).

계정 결제 화면의 숫자는 저장소 토큰으로 못 읽는다. 그래서 `usage_config.json` 의 저장소마다
이번 달(UTC, GitHub 청구 달) 실행 목록을 읽어 작업(job)별 걸린 시간을 분으로 올림해 더한다 (GitHub 청구 방식과 같음).
공개 저장소는 무료라 세지 않는다. 읽기만 하고 비밀값은 쓰지 않는다 (gh 로그인만 사용).

- 못 읽은 저장소(토큰 범위 밖)는 지난번 값(`data/actions_usage.json`)을 그대로 쓰고 '지난 값'으로 표시한다.
- 상태: 한도의 warn_ratio(기본 80%) 미만 '정상' · 이상 '경고' · 한도 이상 '초과'.
- `moved_public_on`(UTC 날짜)이 있으면 실행을 공개 저장소로 옮긴 날이다. 그날부터 비공개 저장소가 쓴 분(`used_since`)을 따로 센다.
  옮긴 뒤에는 무료 분을 넘겨도 멈출 실행이 없으니 '할 일'에 올리지 않고, 비공개 저장소가 다시 돌기 시작했을 때만 올린다.
- 추정이다: 리눅스 기본 실행기(1배) 기준. 맥·윈도·큰 실행기는 더 비싸게 청구된다.

실행: python dashboard/usage.py   (build.py 가 알아서 부른다)
"""
import calendar
import json
import math
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG = HERE / "usage_config.json"
OUT = HERE / "data" / "actions_usage.json"
OWNER = "lsyzxc123-tech"
KST = timezone(timedelta(hours=9))
MAX_PAGES = 30


def api(path, *fields):
    """gh api GET → 파이썬 값. 실패하면 None."""
    cmd = ["gh", "api", "-X", "GET", path]
    for f in fields:
        cmd += ["-f", f]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        return json.loads(out.stdout) if out.returncode == 0 else None
    except Exception:
        return None


def secs(a, b):
    f = lambda s: datetime.fromisoformat(s.replace("Z", "+00:00"))
    return (f(b) - f(a)).total_seconds()


def job_minutes(jobs):
    """작업마다 분으로 올림. 시작 못 한 작업(단계 없음·건너뜀)은 0."""
    total = 0
    for j in jobs:
        if j.get("conclusion") == "skipped" or not j.get("started_at") or not j.get("completed_at"):
            continue
        if not j.get("steps"):  # 결제 문제 등으로 실행기에 올라가지 못한 작업
            continue
        s = secs(j["started_at"], j["completed_at"])
        if s > 0:
            total += math.ceil(s / 60)
    return total


def run_minutes(repo, run):
    """→ (run, 분)."""
    return run, _run_minutes(repo, run)


def _run_minutes(repo, run):
    jobs = api(f"repos/{OWNER}/{repo}/actions/runs/{run['id']}/jobs", "per_page=100", "filter=all")
    if jobs is None:  # 작업 목록을 못 읽으면 실행 전체 시간으로 대신
        if run.get("status") != "completed" or not run.get("run_started_at"):
            return 0
        s = secs(run["run_started_at"], run["updated_at"])
        return math.ceil(s / 60) if s >= 10 else 0
    return job_minutes(jobs.get("jobs", []))


def repo_usage(repo, first, since=None):
    """→ ('public'|'private'|'unreadable', 분, 실행 수, since 날짜부터 쓴 분)."""
    info = api(f"repos/{OWNER}/{repo}")
    if info is None:
        return "unreadable", 0, 0, 0, {}
    if not info.get("private"):
        return "public", 0, 0, 0, {}
    runs = []
    for page in range(1, MAX_PAGES + 1):
        got = api(f"repos/{OWNER}/{repo}/actions/runs", "per_page=100", f"page={page}", f"created=>={first}")
        if got is None:
            return "unreadable", 0, 0, 0, {}
        runs += got.get("workflow_runs", [])
        if len(got.get("workflow_runs", [])) < 100:
            break
    with ThreadPoolExecutor(8) as pool:
        got = list(pool.map(lambda r: run_minutes(repo, r), runs))
    mins = sum(m for _, m in got)
    after = sum(m for r, m in got if since and str(r.get("created_at", ""))[:10] >= since)
    daily = {}
    for r, m in got:  # 날마다 쓴 분 (UTC 날짜) — 선 그래프용
        d = str(r.get("created_at", ""))[:10]
        if d and m:
            daily[d] = daily.get(d, 0) + m
    return "private", mins, len(runs), after, daily


def _sum_daily(rows):
    out = {}
    for r in rows:
        for d, m in (r.get("daily") or {}).items():
            out[d] = out.get(d, 0) + m
    return out


def state_of(used, included, warn_ratio):
    return "초과" if used >= included else ("경고" if used >= included * warn_ratio else "정상")


def measure(now=None):
    now = now or datetime.now(timezone.utc)
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    month, first = now.strftime("%Y-%m"), now.strftime("%Y-%m-01")
    try:
        old = json.loads(OUT.read_text(encoding="utf-8"))[0]
    except Exception:
        old = {}
    old_repos = {r["repo"]: r for r in old.get("by_repo", [])} if old.get("month") == month else {}
    stamp = now.astimezone(KST).strftime("%Y-%m-%d %H:%M")
    rows, public, lost = [], [], []
    since = cfg.get("moved_public_on") or None
    if "repos" not in cfg:  # 세는 저장소 = 명부(registry/units.yaml)의 모든 저장소
        import registry
        cfg["repos"] = [r["name"] for r in registry.repos(registry.load())]
    for repo in cfg["repos"]:
        kind, mins, n, after, daily = repo_usage(repo, first, since)
        if kind == "public":
            public.append(repo)
        elif kind == "private":
            rows.append({"repo": repo, "minutes": mins, "minutes_since": after, "runs": n, "measured_kst": stamp, "stale": False, "daily": daily})
        elif repo in old_repos:  # 이번엔 못 읽음 → 지난 값
            rows.append({**old_repos[repo], "stale": True})
        else:  # 못 읽었고 지난 값도 없음 (공개 저장소는 어떤 토큰으로도 읽히므로 비공개일 가능성이 큼)
            lost.append(repo)
    rows.sort(key=lambda r: -r["minutes"])
    used = sum(r["minutes"] for r in rows)
    included, warn = int(cfg["included_minutes"]), float(cfg["warn_ratio"])
    days = calendar.monthrange(now.year, now.month)[1]
    elapsed = now.day - 1 + (now.hour * 60 + now.minute) / 1440
    state = state_of(used, included, warn)
    return [{
        "month": month, "used": used, "included": included, "warn_at": math.ceil(included * warn),
        "pct": round(used / included * 100) if included else 0,
        "state": state,
        "left": max(included - used, 0),
        # 이 속도면 월말에 몇 분 (하루가 지나야 계산, 이미 초과면 실행이 멈추므로 뜻 없음)
        "projected": round(used / elapsed * days) if elapsed >= 1 and state != "초과" else None,
        "resets": f"{now.year + (now.month == 12)}-{now.month % 12 + 1:02d}-01 09:00",  # 다음 달 1일 00:00 UTC = 09:00 KST
        "by_repo": rows, "public_skipped": public, "unreadable": lost,
        # 실행을 공개 저장소로 옮긴 날(UTC)과 그 뒤 비공개 저장소가 쓴 분 — 0 이어야 정상
        "moved_public_on": since, "used_since": sum(r.get("minutes_since", 0) for r in rows) if since else None,
        "stale": any(r["stale"] for r in rows),
        "measured_kst": stamp,
        # 날마다 쓴 분 합계 (읽은 저장소만, 지난 값은 날짜별 값이 없으면 빠짐)
        "daily": [{"date": d, "minutes": m} for d, m in sorted(_sum_daily(rows).items())],
    }]


def todo(u):
    """경고·초과면 '내가 할 일' 한 줄, 아니면 None."""
    if not u:
        return None
    if u.get("moved_public_on"):  # 실행은 공개 저장소(무료)에서 돎 → 비공개가 다시 돌 때만 알림
        again = [r for r in u["by_repo"] if r.get("minutes_since", 0) > 0]
        if not again:
            return None
        top = " · ".join(f"{r['repo']} {r['minutes_since']:,}분" for r in again[:3])
        return {"when": "지금", "rank": "0",
                "task": f"비공개 저장소에서 Actions 가 다시 돎 ({u['moved_public_on']} 부터): {top}. 실행은 공개 실행 저장소에서만 돌린다 "
                        f"(본사 rules/repos.md) — 그 저장소 Settings → Actions → Disable actions 확인",
                "repo": "ai-hq", "link": "https://github.com/settings/billing/usage", "ref": ""}
    if u["state"] == "정상":
        return None
    top = " · ".join(f"{r['repo']} {r['minutes']:,}분" for r in u["by_repo"][:3] if r["minutes"])
    head = (f"GitHub Actions 무료 분 다 씀 — 약 {u['used']:,}분 / {u['included']:,}분" if u["state"] == "초과"
            else f"GitHub Actions 무료 분 {u['pct']}% 씀 — 약 {u['used']:,}분 / {u['included']:,}분 (남은 {u['left']:,}분)")
    tail = ("비공개 저장소 Actions 는 그때까지 멈춤 (지출 한도를 올리면 유료로 계속 돎)" if u["state"] == "초과"
            else "그 전까지 비공개 저장소의 수동 실행·시험 줄이기")
    return {"when": "지금", "rank": "0",
            "task": f"{head}. 많이 쓴 곳: {top}. {u['resets']} KST 에 0으로 돌아감. {tail}",
            "repo": "ai-hq", "link": "https://github.com/settings/billing/usage", "ref": ""}


def main():
    rows = measure()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(rows, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    u = rows[0]
    print(f"Actions {u['month']}: 약 {u['used']:,}분 / {u['included']:,}분 ({u['pct']}%, {u['state']})"
          + (" · 일부는 지난 값" if u["stale"] else "")
          + (f" · {u['moved_public_on']} 부터 비공개 {u['used_since']:,}분" if u.get("moved_public_on") else ""))
    for r in u["by_repo"]:
        print(f"  {r['repo']}: {r['minutes']:,}분 (실행 {r['runs']}건{', 지난 값 ' + r['measured_kst'] if r['stale'] else ''})")
    if u["unreadable"]:
        print("  못 읽음: " + ", ".join(u["unreadable"]))
    return rows


if __name__ == "__main__":
    main()
