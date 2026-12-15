"""신호등 빨강·노랑 자동 복구 (매시 예약 회차에서 gate 가 부름, 비용 0).

저장소 실행 목록(읽기)을 보고 문제를 찾아, 안전한 것만 스스로 고치고 못 고친 것만 알린다.
- 빨강(예약이 안 돔) · 노랑(워크플로 마지막 실행 실패) 둘 다 본다. 한도에 막힌 비공개 실패(막힘)는 여기서 안 다룸.
- 실패한 실행은 **다시 돌리지 않고 알림만** 한다 (사용자 12-10 'HQ heal' 지시). 예전의 실패 작업 재실행(rerun-failed-jobs)은
  이미 성공한 gate 작업의 판정(go·회차)을 그대로 다시 써서 run 작업만 다시 돌렸다 → AUTORUN·거래일·회차 완료·저장 상태·
  비용을 다시 보지 않아 같은 회차가 두 번 처리되고(chart 는 AI 비용 중복) 결과 불명인 실행도 또 돌 수 있었다.
  빠진 엔진 회차는 precheck.kick 이 workflow_dispatch(via=external)로 새 실행을 만들어 엔진 gate 가 처음부터 다시 판정한다.
- 자동 깨우기(workflow_dispatch)는 DISPATCH_OK 만: 엔진이 아니고 AUTORUN·회차·비용·게시가 없는 본사 대시보드 갱신.
  엔진 정기 실행 깨우기는 precheck.kick 담당이라 여기서 하지 않는다. 비공개 저장소는 Actions 를 돌리지 않는다(무료 분) → 알림만.
- 목록 밖은 기본 거부 = 알림만. 코드 수정 PR 은 자동으로 안 만든다(원인이 코드면 알림에 원인 줄만).
- 기본 가지(main)가 아닌 가지·PR 실행의 실패는 복구도 알림도 안 함 (시험 중인 브랜치).
- 알림은 상태 파일 없이 중복을 막는다: 문제가 '이번 회차 창(65분) 안에 새로 생긴 것'이고, 실패는 그 앞 main 실행이 실패가
  아니었을 때(연속 실패의 첫 번)만 한 번 알림. 계속되는 문제는 하루 한 번 아침 요약(precheck.lamps)이 맡는다.
출력: 줄 단위. '복구:' 로 시작 = 로그용(채팅 안 올림), '복구 알림:' 아래 줄 = 프로젝트 채팅에 올림.
"""
import statistics
from datetime import datetime, timedelta, timezone

OWNER = "lsyzxc123-tech"
FAILED = {"failure", "timed_out", "startup_failure"}
WINDOW_MIN = 65  # 회차 간격(60분) + 여유. 한 문제는 이 창 안에서 딱 한 회차에만 '새로' 보인다
# 자동 깨우기 허용 — 엔진 아님 · AUTORUN·거래일·회차·비용·게시·비밀값 쓰기 없음 · 같은 걸 두 번 돌려도 결과가 같음
DISPATCH_OK = {
    ("ai-hq", "hq-dashboard.yml"),
}
# heal 이 실패를 알림으로 맡는 워크플로 (재실행은 안 함). schedwatch 는 summary 아닌 회차에 이 실패를 다시 알리지 않는다
ALLOW = {
    ("swing-lab-engine", "screener.yml"),
    ("chart-ai-engine", "chart-ai.yml"),
    ("earnings-ai-engine", "daily.yml"),
    ("ai-hq", "hq-precheck.yml"),
    ("ai-hq", "hq-dashboard.yml"),
}
# 엔진 정기 실행 = precheck.kick 이 회차를 보고 깨움 (엔진 gate 가 AUTORUN·거래일·회차 완료를 다시 판정)
ENGINES = {("swing-lab-engine", "screener.yml"), ("chart-ai-engine", "chart-ai.yml"),
           ("earnings-ai-engine", "daily.yml"), ("ai-securities-engine", "score.yml")}


def silence_threshold_h(gaps):
    """예약 실행이 이 시간보다 오래 없으면 '안 돔'. 중앙 간격×2.5 만 쓰면 주말(평일만 도는 엔진)·밤사이(낮에만 도는 PTA)
    처럼 정상으로 길게 비는 틈에 매번 오탐이 났다(12-15 실측: 실적 65시간·PTA 13시간). 최근 가장 긴 정상 틈의 1.1배도 하한으로 둔다.
    정확한 회차별 누락 판정은 schedwatch(cron 대조)가 맡는다."""
    med = statistics.median(gaps)
    return max(2.5 * med, 1.1 * max(gaps), 2)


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
                streak = len(main) > 1 and main[1].get("conclusion") in FAILED  # 앞 실행도 실패 = 이미 알린 연속 실패
                out.append({**base, "kind": "failed", "run_id": r["id"], "attempt": r.get("run_attempt") or 1,
                            "event": r.get("event"), "age_min": age, "new": age <= WINDOW_MIN and not streak})
        sched = [_t(r["created_at"]) for r in wf if r.get("event") == "schedule"][:7]
        if len(sched) >= 3 and not private:  # 비공개는 무료 한도 때문에 예약을 일부러 끔 → 예약 없음은 경보 아님
            gaps = [(a - b).total_seconds() / 3600 for a, b in zip(sched, sched[1:])]
            med = statistics.median(gaps)
            age_h = (now - sched[0]).total_seconds() / 3600
            thr = silence_threshold_h(gaps)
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
    """→ 'dispatch' | 'alert' | 'quiet'. 실패는 절대 다시 돌리지 않는다(알림만). 깨우기는 DISPATCH_OK 의 빠진 예약만."""
    if p["kind"] == "failed":
        return "alert" if p["new"] else "quiet"
    if not p["private"] and (p["repo"], p["file"]) in DISPATCH_OK and p["new"]:
        return "dispatch"
    return "alert" if p["new"] else "quiet"


def why(p):
    if p["kind"] == "late":
        return f"예약이 안 돔 — 평소 {p['med_h']:.0f}시간마다인데 {p['age_h']:.0f}시간째 예약 실행 없음"
    if p["private"]:
        return "마지막 실행 실패 (비공개 저장소 — 무료 분 때문에 자동 재실행 안 함)"
    if p["attempt"] > 1:
        return "마지막 실행 실패 (재실행도 실패 — 원인이 코드·설정일 수 있음)"
    if (p["repo"], p["file"]) in ENGINES:
        return ("마지막 실행 실패 (자동 재실행 안 함 — 같은 회차 중복·비용 위험. 회차가 비면 깨우기가 엔진 판정을 거쳐 새로 돌림, "
                "저장 여부는 비공개 logs/ 에서 확인)")
    return "마지막 실행 실패 (자동 재실행 안 함 — 사람이 원인 확인)"


SLOT_WINDOW_MIN = 30  # 외부 깨우기가 예정 시각 뒤 이 시간 안에 시작해야 '정시 깨우기'로 봄 (cron-job.org 는 보통 1~2분 안)


def _workflow_crons(get, repo, file):
    """워크플로 파일의 schedule cron 식들. 못 읽으면 []."""
    import base64
    import re
    try:
        d = get(f"repos/{OWNER}/{repo}/contents/.github/workflows/{file}")
        txt = base64.b64decode(d["content"]).decode("utf-8")
    except Exception:  # noqa: BLE001
        return []
    return re.findall(r"^\s*-\s*cron:\s*[\"']([^\"']+)[\"']", txt, re.M)


def _at_slot(crons, t):
    import schedwatch
    for expr in crons:
        try:
            for s in schedwatch.slots(expr, t - timedelta(minutes=SLOT_WINDOW_MIN), t):
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


SHADOW_EVENTS = ("schedule", "workflow_dispatch")
SHADOW_JOB_CHECKS = 3  # 업무 실행 확인에 읽는 최근 성공 실행 수 (API 호출 상한)


def late_shadow(p, runs, get, now, repo):
    """SHADOW (12-11, 로그만 — 알림·깨우기·임계값을 바꾸지 않음). 기존 'late' 판정은 event=schedule 만 세서, 외부 예약(workflow_dispatch)이
    정상 제작·분석을 돌려도 '예약이 안 돔'으로 뜬다(12-10 PTA 오탐). 업무 실행 상태와 예약 시스템 상태를 나눠 본다.
    업무 = main 에서 schedule·workflow_dispatch 로 시작해 성공했고 건너뛴 작업이 없는 가장 최근 실행(실패·취소·건너뜀 제외).
    같은 임계값(p['thr_h'])을 쓴다. 판정: OK(업무 최근 정상) | LATE(업무도 임계값 넘게 늦음) | NONE(정상 실행 없음) | UNKNOWN(조회 실패).
    한계: 실행 목록에는 입력값이 없어 수동 시험(test=yes)과 정상 dispatch 를 가를 수 없다 → 시험 실행이 업무로 셈해질 수 있음(SHADOW 비교에서 확인)."""
    cands = sorted([r for r in runs if _file(r) == p["file"] and r.get("event") in SHADOW_EVENTS and r.get("head_branch") == "main"
                    and r.get("status") == "completed" and r.get("conclusion") == "success"],
                   key=lambda r: r["created_at"], reverse=True)[:SHADOW_JOB_CHECKS]
    unknown = False
    crons = None  # 외부 깨우기 판별용 — 워크플로 파일의 cron 에서 예정 시각을 읽음 (처음 필요할 때만)
    for r in cands:
        if r.get("event") == "workflow_dispatch":
            # 12-15 GPT 조건: 수동 시험 실행이 업무로 셈해지면 안 됨. 손으로 돌린 실행과 외부 깨우기는 API 로 가를 수 없어서,
            # 외부 예약이 부르는 시각(워크플로 cron 예정 시각 뒤 SLOT_WINDOW_MIN 분 안)에 시작한 것만 센다. cron 을 못 읽으면 UNKNOWN.
            if crons is None:
                crons = _workflow_crons(get, repo, p["file"])
            if not crons:
                unknown = True
                continue
            if not _at_slot(crons, _t(r["created_at"])):
                continue
        d = get(f"repos/{OWNER}/{repo}/actions/runs/{r['id']}/jobs?per_page=100")
        js = d.get("jobs") if isinstance(d, dict) else None
        if not isinstance(js, list):
            unknown = True  # 건너뜀 여부를 못 봄 → 정상으로 세지 않음 (다음 후보는 계속 봄)
            continue
        if not js or any(j.get("conclusion") != "success" for j in js):
            continue  # 작업이 없거나(빈 실행), 건너뜀·실패·취소가 하나라도 있으면 업무로 안 셈
        age_h = (now - _t(r.get("updated_at") or r["created_at"])).total_seconds() / 3600
        return {"verdict": "OK" if age_h <= p["thr_h"] else "LATE", "work_age_h": age_h, "event": r.get("event"), "run_id": r["id"]}
    return {"verdict": "UNKNOWN" if unknown else "NONE", "work_age_h": None, "event": None, "run_id": None}


def shadow_line(repo, p, sh):
    old = "알림" if p["new"] else "이미 알린 상태"
    if sh["verdict"] in ("OK", "LATE"):
        new = f"업무 {sh['verdict']}(마지막 정상 {sh['event']} {sh['work_age_h']:.1f}시간 전, 실행 {sh['run_id']})"
    else:
        new = f"업무 {sh['verdict']}"
    diff = "일치" if sh["verdict"] == "LATE" else ("불일치(기존 오탐 가능)" if sh["verdict"] == "OK" else "확인 불가")
    return (f"복구: SHADOW 예약지연 — {repo} · {p['wf']} · 기존={old}(예약 실행 {p['age_h']:.1f}시간째 없음, 임계 {p['thr_h']:.1f}) · "
            f"신규={new} · 예약 시스템=예약 이벤트 {p['age_h']:.1f}시간 전이 마지막 · 비교={diff}")


def run_round(repos, private, get, post, now=None):
    """repos = 읽을 저장소 이름들. get(path)→dict|None, post(path)→bool. → (로그 줄들, 알림 줄들)."""
    now = now or datetime.now(timezone.utc)
    log, alerts = [], []
    for repo in repos:
        try:  # 저장소마다 따로: 조회 실패·시간 초과·깨진 응답은 그 저장소만 UNKNOWN, 나머지는 계속 (12-10 사용자 판정)
            d = get(f"repos/{OWNER}/{repo}/actions/runs?per_page=40")
            if d is None:
                continue  # 못 읽음은 아침 요약이 '모름' 으로 따로 알림
            runs = d.get("workflow_runs") if isinstance(d, dict) else None
            if runs is None and isinstance(d, dict):
                runs = []
            if not isinstance(runs, list) or not all(isinstance(r, dict) for r in runs):
                raise TypeError("실행 목록 모양이 다름")
            found = problems(repo, runs, now, repo in private)
        except Exception as e:  # noqa: BLE001
            log.append(f"복구: 확인 못 함(UNKNOWN) — {repo} ({type(e).__name__}), 이번 회차 이 저장소는 판정·쓰기 없음")
            continue
        for p in found:
            sh = None
            if p["kind"] == "late":
                try:
                    sh = late_shadow(p, runs, get, now, repo)
                    log.append(shadow_line(repo, p, sh))
                except Exception as e:  # noqa: BLE001
                    log.append(f"복구: SHADOW 예약지연 UNKNOWN — {repo} · {p['wf']} ({type(e).__name__})")
            act = decide(p, now)
            if sh and sh["verdict"] == "OK" and act in ("alert", "dispatch"):
                # 외부 예약이 업무 실행을 정상으로 돌림 → '예약이 안 돔' 오탐. 알림·깨우기 생략 (NONE·LATE·UNKNOWN 은 기존대로)
                log.append(f"복구: 예약지연 알림 생략 — {repo} · {p['wf']} (업무 실행 정상, 실행 {sh['run_id']})")
                continue
            tag = f"{repo} · {p['wf']}"
            if act == "dispatch":
                try:
                    ok = post(f"repos/{OWNER}/{repo}/actions/workflows/{p['file']}/dispatches?ref=main")
                except Exception as e:  # noqa: BLE001 — 호출 결과 불명: 다시 부르지 않음, 다음 회차가 실행 목록부터 대조
                    log.append(f"복구: 빠진 예약 실행 깨움 결과 불명 ({type(e).__name__}) — {tag}, 자동 재시도 안 함")
                    alerts.append(f"- 빨강 · {tag} · {why(p)} · 깨우기 결과 불명(재시도 안 함)")
                    continue
                log.append(f"복구: 빠진 예약 실행 깨움 {'호출함' if ok else '호출 실패'} — {tag}")
                if not ok:
                    alerts.append(f"- 빨강 · {tag} · {why(p)} · 깨우기 호출도 실패")
            elif act == "alert":
                alerts.append(f"- {'빨강' if p['kind'] == 'late' else '노랑'} · {tag} · {why(p)}")
    return log, alerts[:6]  # 한 회차 최대 6줄 (폭주 방지)
