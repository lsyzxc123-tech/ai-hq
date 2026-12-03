"""신호등 빨강·노랑 자동 복구 (매시 예약 회차에서 gate 가 부름, 비용 0).

저장소 실행 목록(읽기)을 보고 문제를 찾아, 안전한 것만 스스로 고치고 못 고친 것만 알린다.
- 빨강(예약이 안 돔) · 노랑(워크플로 마지막 실행 실패) 둘 다 본다. 한도에 막힌 비공개 실패(막힘)는 여기서 안 다룸.
- 자동 복구 = 공개 저장소의 허용 목록(ALLOW) 워크플로만: 실패한 실행의 실패 작업 재실행(1회, run_attempt 가 1일 때만) ·
  빠진 예약 실행 깨우기(workflow_dispatch). 비공개 저장소는 Actions 를 돌리지 않는다(무료 분) → 알림만.
- 허용 목록에 없으면 기본 거부 = 알림만. 일부러 뺀 것: ai-securities-engine(자체 건강검진이 복구), price-tag-atlas-pipeline(영상 게시 = 승인),
  매매·삭제·비밀값이 닿는 워크플로 전부. 코드 수정 PR 은 자동으로 안 만든다(원인이 코드면 알림에 원인 줄만).
- 기본 가지(main)가 아닌 가지·PR 실행의 실패는 복구도 알림도 안 함 (시험 중인 브랜치).
- 알림은 상태 파일 없이 중복을 막는다: 문제가 '이번 회차 창(65분) 안에 새로 생긴 것'일 때만 한 번 알림. 오래된 문제는
  하루 한 번 아침 요약(precheck.lamps)이 맡는다. 재실행해서 풀리면 알림 없음 (재실행도 실패하면 그때 알림).
출력: 줄 단위. '복구:' 로 시작 = 로그용(채팅 안 올림), '복구 알림:' 아래 줄 = 프로젝트 채팅에 올림.
"""
import statistics
from datetime import datetime, timedelta, timezone

OWNER = "lsyzxc123-tech"
FAILED = {"failure", "timed_out", "startup_failure"}
WINDOW_MIN = 65  # 회차 간격(60분) + 여유. 한 문제는 이 창 안에서 딱 한 회차에만 '새로' 보인다
RERUN_MAX_AGE_H = 6  # 이보다 오래 전에 실패한 실행은 다시 돌리지 않음 (다음 예약이 대신함)
# (저장소, 워크플로 파일) — 공개 저장소 · 멱등(같은 날 중복은 워크플로 자체 gate 가 막음) · 매매·삭제·게시·비밀값 쓰기 없음
ALLOW = {
    ("swing-lab-engine", "screener.yml"),
    ("chart-ai-engine", "chart-ai.yml"),
    ("earnings-ai-engine", "daily.yml"),
    ("ai-hq", "hq-precheck.yml"),
    ("ai-hq", "hq-dashboard.yml"),
}
# precheck.kick 이 이미 깨우는 것 (같은 걸 두 번 부르지 않음)
KICKED = {("swing-lab-engine", "screener.yml"), ("chart-ai-engine", "chart-ai.yml"),
          ("earnings-ai-engine", "daily.yml"), ("ai-hq", "hq-precheck.yml")}


def _t(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _file(r):
    return (r.get("path") or "").rsplit("/", 1)[-1]


def problems(repo, runs, now, private=False, default_branch="main"):
    """runs = workflow_runs(최신순). → [{repo, wf, file, kind, run_id, attempt, event, new, age_h, thr_h}] 순수 함수."""
    runs = [r for r in runs if r.get("status") == "completed" or r.get("conclusion")]
    by = {}
    for r in runs:
        by.setdefault(r.get("workflow_id"), []).append(r)
    out = []
    for wf in by.values():
        wf.sort(key=lambda r: r["created_at"], reverse=True)
        last = wf[0]
        name = last.get("name") or "?"
        base = {"repo": repo, "wf": name, "file": _file(last), "private": private}
        main = [r for r in wf if r.get("head_branch") == default_branch and r.get("event") != "pull_request"]
        if main and main[0].get("conclusion") in FAILED:
            r = main[0]
            if (now - _t(r["created_at"])).days < 7 and not (private and _quick_fail(r)):
                age = (now - _t(r.get("updated_at") or r["created_at"])).total_seconds() / 60
                out.append({**base, "kind": "failed", "run_id": r["id"], "attempt": r.get("run_attempt") or 1,
                            "event": r.get("event"), "age_min": age, "new": age <= WINDOW_MIN})
        sched = [_t(r["created_at"]) for r in wf if r.get("event") == "schedule"][:7]
        if len(sched) >= 3 and not private:  # 비공개는 무료 한도 때문에 예약을 일부러 끔 → 예약 없음은 경보 아님
            med = statistics.median([(a - b).total_seconds() / 3600 for a, b in zip(sched, sched[1:])])
            age_h = (now - sched[0]).total_seconds() / 3600
            thr = max(2.5 * med, 2)
            if med > 0 and age_h > thr:
                out.append({**base, "kind": "late", "run_id": None, "attempt": 0, "event": "schedule",
                            "age_h": age_h, "thr_h": thr, "med_h": med, "new": age_h - thr <= WINDOW_MIN / 60})
    return out


def _quick_fail(r):
    try:  # 비공개 저장소에서 6초 안에 죽은 실패 = 무료 한도 막힘 (runs.py 와 같은 기준)
        return (_t(r["updated_at"]) - _t(r["run_started_at"])).total_seconds() <= 6
    except Exception:
        return False


def decide(p, now=None):
    """→ 'rerun' | 'dispatch' | 'alert' | 'quiet'. 허용 목록 밖·비공개는 알림만."""
    allowed = not p["private"] and (p["repo"], p["file"]) in ALLOW
    if p["kind"] == "failed":
        if allowed and p["attempt"] == 1 and p["event"] in ("schedule", "workflow_dispatch") and p["age_min"] <= RERUN_MAX_AGE_H * 60:
            return "rerun"
        return "alert" if p["new"] else "quiet"
    if allowed and (p["repo"], p["file"]) not in KICKED and p["new"]:
        return "dispatch"
    return "alert" if p["new"] else "quiet"


def why(p):
    if p["kind"] == "late":
        return f"예약이 안 돔 — 평소 {p['med_h']:.0f}시간마다인데 {p['age_h']:.0f}시간째 예약 실행 없음"
    if p["private"]:
        return "마지막 실행 실패 (비공개 저장소 — 무료 분 때문에 자동 재실행 안 함)"
    if (p["repo"], p["file"]) not in ALLOW:
        return "마지막 실행 실패 (자동 복구 허용 목록 밖 — 사람이 원인 확인)"
    if p["attempt"] > 1:
        return "마지막 실행 실패 (자동 재실행도 실패 — 원인이 코드·설정일 수 있음)"
    return "마지막 실행 실패"


def run_round(repos, private, get, post, now=None):
    """repos = 읽을 저장소 이름들. get(path)→dict|None, post(path)→bool. → (로그 줄들, 알림 줄들)."""
    now = now or datetime.now(timezone.utc)
    log, alerts = [], []
    for repo in repos:
        d = get(f"repos/{OWNER}/{repo}/actions/runs?per_page=40")
        if d is None:
            continue  # 못 읽음은 아침 요약이 '모름' 으로 따로 알림
        for p in problems(repo, d.get("workflow_runs") or [], now, repo in private):
            act = decide(p, now)
            tag = f"{repo} · {p['wf']}"
            if act == "rerun":
                ok = post(f"repos/{OWNER}/{repo}/actions/runs/{p['run_id']}/rerun-failed-jobs")
                log.append(f"복구: 실패 작업 재실행 {'요청함' if ok else '요청 실패'} — {tag}")
                if not ok:
                    alerts.append(f"- 빨강/노랑 · {tag} · 실패했고 자동 재실행 요청도 거절됨 (권한 확인)")
            elif act == "dispatch":
                ok = post(f"repos/{OWNER}/{repo}/actions/workflows/{p['file']}/dispatches?ref=main")
                log.append(f"복구: 빠진 예약 실행 깨움 {'호출함' if ok else '호출 실패'} — {tag}")
                if not ok:
                    alerts.append(f"- 빨강 · {tag} · {why(p)} · 깨우기 호출도 실패")
            elif act == "alert":
                alerts.append(f"- {'빨강' if p['kind'] == 'late' else '노랑'} · {tag} · {why(p)}")
    return log, alerts[:6]  # 한 회차 최대 6줄 (폭주 방지)
