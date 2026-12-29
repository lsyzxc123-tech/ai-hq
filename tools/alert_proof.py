"""G-P8-ALERT 증거 도구: 예약 연결·알림 전달을 GitHub Actions 공개 기록으로 확인한다 (Claude, 2026-12-26).

기계가 확인하는 것 (결과 파일 checks)
  schedule_recent  이 저장소·워크플로의 최근 예약 실행 N회가 전부 성공이고 간격이 기한 안
  schedule_fresh   도구가 찍은 관측 시각 기준 최신 예약 실행이 허용 지연 안 (미래 시각 거부)
  schedule_owner   그 예약 실행의 실행 계정(login·id)이 기준선(registry/alert_baseline.json) 소유자 — 입력값 아님
  drill_failed     수동 훈련 실행이 '일부러 실패' 로 끝났고 작업 목록이 그 실행의 것
결과에는 저장소·워크플로·기준선·원자료(runs·jobs) 해시와 선택한 실행(id·시각·head·계정)을 남긴다.
기계가 모르는 것 = 대표가 메일을 실제로 받았는가. 결과 파일은 이를 human_receipt 에 "attest_signature" 로만 적고,
받았다는 사실은 대표가 이 파일에 attest 서명할 때만 증거가 된다 (서명이 없으면 gates.py 가 인정하지 않음).
한계(limits)는 결과 파일에 항상 적는다: 이 경로는 GitHub 작업 실패만 다루고, A1 서버 경보는 다루지 않는다.
네트워크·비밀값 없음: 입력은 `gh api` 로 받아 둔 공개 JSON 파일 (실행 목록, 훈련 실행의 작업 목록).

온라인 대조(verify-online 단계가 collect 안에 들어 있음, 명령 한 줄): 받아 둔 원자료의 핵심 필드(저장소·워크플로·head·이벤트·결론·시각·계정)를
공개 GitHub API(로그인 없이 읽힘)에서 지금 다시 받은 값과 대조한다. 못 받으면 NOT_RUN(종료 3, 파일 안 만듦), 다르면 FAIL(종료 1). 결과·대조 영수증은 gates.py 가 다시 검증한다.
  python tools/alert_proof.py collect --runs R.json --jobs J.json --drill-run ID --commit SHA --out FILE
  python tools/alert_proof.py record --result ai-hq-inbox/<경로> --env-name NAME --gate G --covers V7
"""
import argparse
import datetime
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = "alert_proof"
VERSION = 1
WORKFLOW = ".github/workflows/hq-watcher.yml"
BASELINE = "registry/alert_baseline.json"
A1_BASELINE = "registry/alert_a1_baseline.json"     # kind alert_a1 (G-P8-ALERT-A1): the A1 server alert path, same machinery
A1_KEYS = ("ok_step", "drill_step", "quiet_lead", "fail_prefix", "quiet_prefix", "branch")
OK_STEP = "예약 작업 회차 기록 확인"
DRILL_STEP = "알림 전달 훈련"
LIMITS = ("이 경로는 GitHub 작업 실패 알림만 증명한다. A1 서버 경보는 이 증거에 포함되지 않는다 (별도 관문 G-P8-ALERT-A1).",
          "예약 실행 계정은 메일 수신 계정의 단서일 뿐이다.",
          "메일 수신은 기계가 모른다: 대표의 attest 서명만이 수신 확인이다.")


LIMITS_A1 = ("이 증거는 A1 서버 박동 → 감시 작업 실패 경로만 증명한다 (훈련: 박동을 일부러 멈춘 뒤 감시가 실패로 끝남).",
             "실행기가 켜져 있는데 멈춘 경우(원장 읽기 권한 없음)와 가짜 정상 박동은 잡지 못한다.",
             "메일 수신은 기계가 모른다: 대표의 attest 서명만이 수신 확인이다.")


def _t(s):
    return datetime.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)


def workflow_fingerprint(commit, path=WORKFLOW):
    return hashlib.sha256(_git(commit, path)).hexdigest()


def _git(commit, path):
    out = subprocess.run(["git", "-C", str(ROOT), "show", commit + ":" + path], capture_output=True, timeout=30)
    if out.returncode != 0:
        raise ValueError("file not found at commit: " + path)
    return out.stdout.replace(b"\r\n", b"\n")


def load_baseline(commit, path=BASELINE):
    """The versioned baseline at the tool's own commit (never a CLI value): owner, counts and limits are fixed there."""
    b = json.loads(_git(commit, path))
    ok = isinstance(b, dict) and all(k in b for k in ("repo", "workflow_path", "owner_login", "owner_id", "min_runs",
                                                        "max_gap_hours", "max_age_hours", "effective_at", "evidence_ttl_hours"))
    if not ok or not isinstance(b["owner_id"], int) or not isinstance(b["min_runs"], int) \
            or not isinstance(b["evidence_ttl_hours"], int) or isinstance(b["evidence_ttl_hours"], bool) or b["evidence_ttl_hours"] <= 0:
        raise ValueError("bad baseline")
    if path == A1_BASELINE and (b.get("mode") != "a1" or not all(k in b for k in A1_KEYS) or not isinstance(b["quiet_lead"], int)
                                or isinstance(b["quiet_lead"], bool) or b["quiet_lead"] < 1
                                or not all(isinstance(b[k], str) and b[k] for k in ("ok_step", "drill_step", "fail_prefix", "quiet_prefix"))):
        raise ValueError("bad a1 baseline")
    return b, hashlib.sha256(json.dumps(b, sort_keys=True).encode()).hexdigest()


def _own_run(r, base):
    return isinstance(r, dict) and r.get("path") == base["workflow_path"] \
        and (r.get("repository") or {}).get("full_name") == base["repo"]


def evaluate(runs, jobs, drill_run, base, observed_at):
    """-> (checks, selected). A bad shape is a FAIL, never an exception."""
    if isinstance(base, dict) and base.get("mode") == "a1":
        return evaluate_a1(runs, jobs, drill_run, base, observed_at)
    def chk(i, ok, note):
        return {"id": i, "result": "PASS" if ok else "FAIL", "note": note}
    items = runs.get("workflow_runs") if isinstance(runs, dict) else None
    items = [r for r in items if isinstance(r, dict)] if isinstance(items, list) else []
    seen_ids, mine = set(), []
    for r in items:                       # 같은 run id 가 두 번 들어와도 한 번만 센다
        if _own_run(r, base) and r.get("id") not in seen_ids:
            seen_ids.add(r.get("id"))
            mine.append(r)
    foreign = len(items) - len(mine)
    sched = sorted((r for r in mine if r.get("event") == "schedule"), key=lambda r: r.get("created_at", ""), reverse=True)[:base["min_runs"]]
    ok_sched, note = False, "예약 실행 %d회 (최소 %d), 다른 저장소·워크플로 %d건" % (len(sched), base["min_runs"], foreign)
    fresh, fnote = False, "최신 예약 실행 시각 확인 못 함"
    try:
        if len(sched) >= base["min_runs"] and all(r.get("conclusion") == "success" and r.get("status") == "completed" for r in sched):
            ts = sorted(_t(r["created_at"]) for r in sched)
            gaps = [(b - a).total_seconds() / 3600 for a, b in zip(ts, ts[1:])]
            ok_sched, note = max(gaps) <= base["max_gap_hours"], "최근 %d회 전부 성공, 가장 긴 간격 %.1f시간" % (len(sched), max(gaps))
        elif len(sched) >= base["min_runs"]:
            note = "실패·미완료 실행이 있음"
        if sched:
            age = (_t(observed_at) - max(_t(r["created_at"]) for r in sched)).total_seconds() / 3600
            fresh, fnote = 0 <= age <= base["max_age_hours"], "관측 시각 기준 최신 예약 실행이 %.1f시간 전 (허용 %s시간, 미래 시각은 거부)" % (age, base["max_age_hours"])
    except (KeyError, ValueError, TypeError):
        note = "시각을 읽지 못함"
    own = bool(sched) and all((r.get("actor") or {}).get("login") == base["owner_login"]
                               and (r.get("actor") or {}).get("id") == base["owner_id"] for r in sched)
    d = next((r for r in mine if r.get("id") == drill_run), None)
    jl = [j for j in (jobs.get("jobs", []) if isinstance(jobs, dict) else []) if isinstance(j, dict)]
    bound = bool(jl) and all(j.get("run_id") == drill_run for j in jl)
    steps = {}
    for j in jl:
        for s in (j.get("steps", []) if isinstance(j.get("steps"), list) else []):
            if isinstance(s, dict) and isinstance(s.get("name"), str):
                steps[s["name"]] = s.get("conclusion")
    okk = [c for n, c in steps.items() if n.startswith(OK_STEP)]
    drl = [c for n, c in steps.items() if n.startswith(DRILL_STEP)]
    drill = bool(d) and bound and d.get("event") == "workflow_dispatch" and d.get("conclusion") == "failure" \
        and okk == ["success"] and drl == ["failure"]
    sel = [{"id": r.get("id"), "created_at": r.get("created_at"), "head_sha": r.get("head_sha"), "event": r.get("event"),
            "actor_login": (r.get("actor") or {}).get("login"), "actor_id": (r.get("actor") or {}).get("id")}
           for r in sched + ([d] if d else [])]
    try:     # 기준선 고정 뒤 관측: 선택한 모든 실행(예약 N회+훈련)이 effective_at 이후에 만들어졌다
        since = _t(base["effective_at"])
        window = bool(sel) and all(_t(r["created_at"]) >= since for r in sel)
    except (KeyError, ValueError, TypeError):
        window = False
    return [chk("baseline_window", window, "선택한 실행이 모두 기준선 고정(effective_at) 뒤" if window else "기준선 고정 전 실행이 섞였거나 실행이 없음"),
            chk("schedule_recent", ok_sched, note), chk("schedule_fresh", fresh, fnote),
            chk("schedule_owner", own, "예약 실행 계정(login·id)이 기준선 소유자와 같음" if own else "기준선 소유자와 다르거나 확인 못 함"),
            chk("drill_failed", drill, "훈련 실행이 일부러 실패로 끝남(작업 목록이 이 실행의 것)" if drill else "훈련 실행 조건 불충분 또는 작업 목록이 이 실행의 것이 아님")], sel


def _is_tick(r, base):
    """외부 호출기(서명 붙은 dispatch)가 깨운 실행인지 — 실행 이름이 tick_title_prefix 로 시작. 기준선에 tick_step 이 없으면 쓰지 않는다(예약만)."""
    pre = base.get("tick_title_prefix")
    return bool(base.get("tick_step")) and isinstance(pre, str) and bool(pre) and r.get("event") == "workflow_dispatch" \
        and isinstance(r.get("display_title"), str) and r["display_title"].startswith(pre)


def _normal_candidate(r, base):
    return r.get("event") == "schedule" or _is_tick(r, base)


def evaluate_a1(runs, jobs, drill_run, base, observed_at):
    """kind alert_a1 (A1 server alert, detector workflow hq-a1-watch): the drill is a detector run that FAILED on purpose
    because the heartbeat was stopped. Normal runs = the min_runs scheduled green runs right before it, preceded by
    quiet_lead more green runs (a failure streak mutes later mails and those muted green runs must never count as normal:
    with no failure in that lead there is no streak before the drill). Only run-level data plus the drill's jobs are used."""
    def chk(i, ok, note):
        return {"id": i, "result": "PASS" if ok else "FAIL", "note": note}
    items = runs.get("workflow_runs") if isinstance(runs, dict) else None
    items = [r for r in items if isinstance(r, dict)] if isinstance(items, list) else []
    seen_ids, mine = set(), []
    for r in items:
        if _own_run(r, base) and r.get("id") not in seen_ids:
            seen_ids.add(r.get("id")); mine.append(r)
    foreign = len(items) - len(mine)
    d = next((r for r in mine if r.get("id") == drill_run), None)
    n, lead = base["min_runs"], base["quiet_lead"]
    sched, ok_sched, own, fresh, note, fnote = [], False, False, False, "훈련 실행을 못 찾음", "훈련 실행을 못 찾음"
    try:
        if d is not None and d.get("event") == "workflow_dispatch":
            dt = _t(d["created_at"])
            before = sorted((r for r in mine if _normal_candidate(r, base) and r is not d and _t(r["created_at"]) < dt),
                            key=lambda r: r["created_at"], reverse=True)
            sched = before[:n + lead]
            note = "훈련 직전 예약 실행 %d회 (최소 %d+앞 구간 %d), 다른 저장소·워크플로 %d건" % (len(sched), n, lead, foreign)
            titles = [r.get("display_title") for r in sched if _is_tick(r, base)]
            if len(titles) != len(set(titles)):      # 같은 15분 칸 서명을 다시 보내 실행 수만 늘린 경우(공개 실행 화면에 입력이 보일 수 있음) → 칸은 한 번만 셈
                note = "같은 칸(tick 이름)의 실행이 둘 이상 섞임 — 칸당 1회만 인정"
            elif len(sched) >= n + lead:
                if all(r.get("conclusion") == "success" and r.get("status") == "completed" for r in sched):
                    ts = sorted(_t(r["created_at"]) for r in sched) + [dt]
                    gaps = [(b - a).total_seconds() / 3600 for a, b in zip(ts, ts[1:])]
                    ok_sched = max(gaps) <= base["max_gap_hours"]
                    note = "직전 %d회 전부 성공(앞 구간에 실패 없음), 훈련까지 가장 긴 간격 %.1f시간" % (len(sched), max(gaps))
                else:
                    note = "직전 구간에 실패·미완료 실행이 있음(실패가 이어지면 메일이 줄어 정상으로 못 셈)"
            age = (_t(observed_at) - dt).total_seconds() / 3600
            fresh, fnote = 0 <= age <= base["max_age_hours"], "관측 시각 기준 훈련 실행이 %.1f시간 전 (허용 %s시간, 미래 시각은 거부)" % (age, base["max_age_hours"])
            own = bool(sched) and all((r.get("actor") or {}).get("login") == base["owner_login"]
                                       and (r.get("actor") or {}).get("id") == base["owner_id"] for r in sched)
    except (KeyError, ValueError, TypeError):
        note = "시각을 읽지 못함"
    jl = [j for j in (jobs.get("jobs", []) if isinstance(jobs, dict) else []) if isinstance(j, dict)]
    by_run = {}
    for j in jl:
        by_run.setdefault(j.get("run_id"), []).append(j)

    def steps_of(rid):
        out = []
        for j in by_run.get(rid, []):
            out += [(x.get("name"), x.get("conclusion")) for x in (j.get("steps") if isinstance(j.get("steps"), list) else [])
                    if isinstance(x, dict) and isinstance(x.get("name"), str)]
        return out
    # 선택한 모든 정상 실행의 작업 목록을 읽어 정확한 정상만 인정: 박동 확인 성공 1회, 실패·'장애 계속 중' 단계는 전부 건너뜀.
    # (억제되어 초록으로 끝난 실행은 '장애 계속 중' 단계가 success 라 여기서 걸러진다)
    tick_ids = {r.get("id") for r in sched if _is_tick(r, base)}
    tick_name = base.get("tick_step") or "\0"

    def normal_job(rid):
        st = steps_of(rid)
        if not st or [c for n, c in st if n.startswith(base["ok_step"])] != ["success"]:
            return False
        # 외부 호출 실행은 서명 확인 단계가 성공이어야 하고, 예약 실행은 그 단계가 건너뜀이어야 한다(이름만 tick 인 가짜·서명 틀린 실행 배제)
        if rid in tick_ids and [c for n, c in st if n.startswith(tick_name)] != ["success"]:
            return False
        if rid not in tick_ids and any(n.startswith(tick_name) and c != "skipped" for n, c in st):
            return False
        if any(n.startswith(base["quiet_prefix"]) and c != "skipped" for n, c in st):
            return False
        if any(n.startswith(base["fail_prefix"]) and c != "skipped" for n, c in st):
            return False
        # 허용 목록: 성공한 단계는 박동 확인과 GitHub 가 붙이는 준비·정리·체크아웃 단계뿐. 그 밖의 이름(원문 식으로 기록된 억제 단계 포함)이 성공이면 정상으로 안 센다
        return all(n.startswith(base["ok_step"]) or (rid in tick_ids and n.startswith(tick_name)) or n in ("Set up job", "Complete job")
                   or n.startswith("Run actions/checkout") or n.startswith("Post Run actions/checkout") for n, c in st if c != "skipped")
    def on_main_first(r):      # 기본 가지에서 첫 시도로 돈 실행만(다른 가지의 변조 워크플로·재실행으로 초록이 된 실행 배제)
        return r.get("head_branch") == base["branch"] and r.get("run_attempt") == 1
    jobs_ok = bool(sched) and all(normal_job(r.get("id")) and on_main_first(r) for r in sched)
    if ok_sched and not jobs_ok:
        ok_sched, note = False, "직전 실행 중 '정상'(기본 가지 첫 시도·박동 확인 성공·실패/장애 계속 중 단계 건너뜀·그 밖의 성공 단계 없음)이 아닌 것이 있음"
    elif ok_sched:
        note += ", 작업 목록으로 전부 정확한 정상 확인"
    dst = steps_of(drill_run)
    bound = bool(jl) and set(by_run) == {r.get("id") for r in sched} | {drill_run}
    okk = [c for n, c in dst if n.startswith(base["ok_step"])]
    drl = [c for n, c in dst if n.startswith(base["drill_step"])]
    drill = bool(d) and bound and on_main_first(d) and not _is_tick(d, base) and d.get("event") == "workflow_dispatch" and d.get("conclusion") == "failure" \
        and (d.get("actor") or {}).get("login") == base["owner_login"] and (d.get("actor") or {}).get("id") == base["owner_id"] \
        and okk == ["success"] and drl == ["failure"]
    sel = [{"id": r.get("id"), "created_at": r.get("created_at"), "head_sha": r.get("head_sha"), "event": r.get("event"),
            "actor_login": (r.get("actor") or {}).get("login"), "actor_id": (r.get("actor") or {}).get("id")}
           for r in sched + ([d] if d else [])]
    try:
        since = _t(base["effective_at"])
        window = bool(sel) and all(_t(r["created_at"]) >= since for r in sel)
    except (KeyError, ValueError, TypeError):
        window = False
    return [chk("baseline_window", window, "선택한 실행이 모두 기준선 고정(effective_at) 뒤" if window else "기준선 고정 전 실행이 섞였거나 실행이 없음"),
            chk("schedule_recent", ok_sched, note), chk("schedule_fresh", fresh, fnote),
            chk("schedule_owner", own, "직전 예약 실행 계정(login·id)이 기준선 소유자와 같음" if own else "기준선 소유자와 다르거나 확인 못 함"),
            chk("drill_failed", drill, "박동을 멈춘 뒤 대표가 직접 실행(수동)한 감시 작업이 일부러 실패로 끝남(작업 목록이 선택한 실행들의 것)" if drill else "훈련 실행 조건 불충분 또는 작업 목록이 이 실행의 것이 아님")], sel


RAW_RUNS, RAW_JOBS = ".runs.json", ".jobs.json"
ON_RECEIPT, ON_RUNS, ON_JOBS = ".online.json", ".online.runs.json", ".online.jobs.json"
SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,120}")
RUN_KEYS = ("id", "path", "head_sha", "event", "conclusion", "status", "created_at", "head_branch", "run_attempt", "display_title")      # 원자료는 결과 파일 옆에 <결과 이름>.runs.json / .jobs.json 으로 보존


class OnlineUnavailable(Exception):
    """Network/API problem while re-fetching: the check did not run (NOT_RUN), it is neither a pass nor a fail."""


def _http_fetch(url):
    import urllib.request
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "hq-alert-proof"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.read()
    except Exception as e:           # 네트워크·한도·서버 오류 전부 '못 했음'
        raise OnlineUnavailable(type(e).__name__)


FETCH = _http_fetch    # replaceable in tests


def _run_view(r):
    return {**{k: r.get(k) for k in RUN_KEYS}, "repo": (r.get("repository") or {}).get("full_name"),
            "actor_login": (r.get("actor") or {}).get("login"), "actor_id": (r.get("actor") or {}).get("id")}


def _job_view(j):
    return {"id": j.get("id"), "run_id": j.get("run_id"), "status": j.get("status"), "conclusion": j.get("conclusion"),
            "steps": [[x.get("name"), x.get("conclusion")] for x in (j.get("steps") or []) if isinstance(x, dict)]}


def compare_online(runs_raw, jobs_raw, f_runs_raw, f_jobs_raw, run_ids, drill_run, base):
    """Mismatch list between the preserved raw data and a fresh fetch, for the selected runs and the drill jobs. Empty = same."""
    bad = []
    try:
        a_items = [r for r in json.loads(runs_raw).get("workflow_runs", []) if isinstance(r, dict)]
        b_items = [r for r in json.loads(f_runs_raw).get("workflow_runs", []) if isinstance(r, dict)]
        for nm, its in (("보존", a_items), ("재조회", b_items)):
            ids_ = [r.get("id") for r in its]
            if len(ids_) != len(set(ids_)):
                bad.append("%s 자료에 같은 run id 가 두 번 이상 있음" % nm)
        mine = {r.get("id"): r for r in a_items}
        fresh = {r.get("id"): r for r in b_items}
        for rid in sorted(set(run_ids), key=str):
            if rid not in mine or rid not in fresh:
                bad.append("run %s 없음(보존 %s·재조회 %s)" % (rid, rid in mine, rid in fresh)); continue
            a, b = _run_view(mine[rid]), _run_view(fresh[rid])
            if a["repo"] != base["repo"] or b["repo"] != base["repo"] or a["path"] != base["workflow_path"]:
                bad.append("run %s 저장소·워크플로 불일치" % rid)
            bad += ["run %s 필드 %s 다름" % (rid, k) for k in a if a[k] != b[k]]
        sel_t = [mine[i].get("created_at") for i in run_ids if i in mine]      # 가장 오래된 선택 실행 이후의 이 워크플로 실행 전체가 양쪽에서 같아야 함(빠뜨린·끼워 넣은 실행 차단)
        if sel_t and all(isinstance(x, str) for x in sel_t):
            thr = min(sel_t)
            own = lambda r: _own_run(r, base) and isinstance(r.get("created_at"), str) and r["created_at"] >= thr
            ia, ib = {r.get("id") for r in a_items if own(r)}, {r.get("id") for r in b_items if own(r)}
            if ia != ib:
                bad.append("선택 구간의 실행 목록이 다름(보존에만 %s, 재조회에만 %s)" % (sorted(map(str, ia - ib)), sorted(map(str, ib - ia))))
            if len(b_items) >= 300 and min((r.get("created_at") or "~") for r in b_items) > thr:
                bad.append("재조회 범위(300건)가 선택 구간을 덮지 못함")
        ja = sorted((_job_view(j) for j in json.loads(jobs_raw).get("jobs", []) if isinstance(j, dict)), key=lambda x: str(x["id"]))
        jb = sorted((_job_view(j) for j in json.loads(f_jobs_raw).get("jobs", []) if isinstance(j, dict)), key=lambda x: str(x["id"]))
        if base.get("mode") == "a1":      # 선택한 모든 실행(정상 구간+훈련)의 작업 목록이 같고, 실행마다 작업이 있어야 함
            if not ja or ja != jb or {j["run_id"] for j in jb} != set(run_ids):
                bad.append("선택한 실행들의 작업 목록 다름")
        elif not ja or ja != jb or any(j["run_id"] != drill_run for j in jb):
            bad.append("훈련 실행 작업 목록 다름")
    except (ValueError, TypeError, AttributeError):
        bad.append("원자료를 읽지 못함")
    return bad


def verify_online(runs_raw, jobs_raw, drill_run, base, now=None, fetch=None):
    """-> (receipt dict, fetched runs bytes, fetched jobs bytes). Raises OnlineUnavailable when the API cannot be reached."""
    fetch = fetch or FETCH
    now = now or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    wf = base["workflow_path"].rsplit("/", 1)[-1]
    urls, items = [], []
    for page in (1, 2, 3):
        u = "https://api.github.com/repos/%s/actions/workflows/%s/runs?per_page=100&page=%d" % (base["repo"], wf, page)
        urls.append(u); part = json.loads(fetch(u)).get("workflow_runs", [])
        items += part
        if len(part) < 100: break
    f_runs = (json.dumps({"workflow_runs": items}, sort_keys=True) + "\n").encode()
    _, sel = evaluate(json.loads(runs_raw), json.loads(jobs_raw), drill_run, base, now)
    ids = [x["id"] for x in sel]
    if base.get("mode") == "a1":      # 선택한 실행마다 작업 목록을 새로 받아 합친다(정상 구간 전체가 정확한 '정상'인지 보려면 전부 필요)
        allj = []
        for rid in ids:
            ju = "https://api.github.com/repos/%s/actions/runs/%d/jobs?per_page=100" % (base["repo"], rid)
            urls.append(ju); allj += [j for j in json.loads(fetch(ju)).get("jobs", []) if isinstance(j, dict)]
        f_jobs = (json.dumps({"jobs": sorted(allj, key=lambda j: (str(j.get("run_id")), str(j.get("id"))))}, sort_keys=True) + "\n").encode()
    else:
        ju = "https://api.github.com/repos/%s/actions/runs/%d/jobs?per_page=100" % (base["repo"], drill_run)
        urls.append(ju); f_jobs = fetch(ju)
    bad = compare_online(runs_raw, jobs_raw, f_runs, f_jobs, ids, drill_run, base)
    return {"kind": "alert_online", "status": "PASS" if not bad and ids else "FAIL", "compared_at": now, "repo": base["repo"],
            "workflow_path": base["workflow_path"], "endpoints": urls, "checked_run_ids": ids, "mismatches": bad,
            "runs_sha256": hashlib.sha256(runs_raw).hexdigest(), "jobs_sha256": hashlib.sha256(jobs_raw).hexdigest(),
            "fetched_runs_sha256": hashlib.sha256(f_runs).hexdigest(), "fetched_jobs_sha256": hashlib.sha256(f_jobs).hexdigest()}, f_runs, f_jobs


def gather_a1(drill_run, base, fetch=None, now=None):
    """kind alert_a1 입력 수집(대표 PC): 공개 API 에서 실행 목록과, 선택된 실행(정상 구간+훈련) 전부의 작업 목록을 받아 원자료 2개를 만든다.
    -> (runs_raw, jobs_raw). 이 뒤 collect 가 같은 자료를 한 번 더 새로 받아 대조한다."""
    fetch = fetch or FETCH
    now = now or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    wf = base["workflow_path"].rsplit("/", 1)[-1]
    items = []
    for page in (1, 2, 3):
        part = json.loads(fetch("https://api.github.com/repos/%s/actions/workflows/%s/runs?per_page=100&page=%d" % (base["repo"], wf, page))).get("workflow_runs", [])
        items += part
        if len(part) < 100: break
    runs_raw = (json.dumps({"workflow_runs": items}, sort_keys=True) + "\n").encode()
    _, sel = evaluate(json.loads(runs_raw), {"jobs": []}, drill_run, base, now)
    allj = []
    for x in sel:
        allj += [j for j in json.loads(fetch("https://api.github.com/repos/%s/actions/runs/%d/jobs?per_page=100" % (base["repo"], x["id"]))).get("jobs", []) if isinstance(j, dict)]
    return runs_raw, (json.dumps({"jobs": allj}, sort_keys=True) + "\n").encode()


def collect(runs_raw, jobs_raw, drill_run, commit, observed_at=None, stem="alert", receipt_raw=None, kind="alert"):
    """Raw bytes of the two API files are kept by digest; observed_at is the tool's own clock (UTC), never a CLI value."""
    observed_at = observed_at or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    base, base_sha = load_baseline(commit) if kind == "alert" else load_baseline(commit, A1_BASELINE)
    checks, sel = evaluate(json.loads(runs_raw), json.loads(jobs_raw), drill_run, base, observed_at)
    prov_extra = {}
    if receipt_raw is not None:
        rc = json.loads(receipt_raw)
        if rc.get("status") != "PASS" or rc.get("runs_sha256") != hashlib.sha256(runs_raw).hexdigest() \
                or rc.get("jobs_sha256") != hashlib.sha256(jobs_raw).hexdigest():
            raise ValueError("online receipt does not match")
        prov_extra = {"online": {"file": stem + ON_RECEIPT, "sha256": hashlib.sha256(receipt_raw).hexdigest(), "compared_at": rc["compared_at"]}}
    return {"tool": TOOL, "version": VERSION, "kind": kind, "commit": commit, "env": "github-actions-hq",
            "fingerprint": workflow_fingerprint(commit) if kind == "alert" else workflow_fingerprint(commit, base["workflow_path"]), "drill_run": drill_run, "checks": checks,
            "result": "PASS" if all(c["result"] == "PASS" for c in checks) else "FAIL",
            "provenance": {"repo": base["repo"], "workflow_path": base["workflow_path"], "baseline_sha256": base_sha,
                           "runs_file": stem + RAW_RUNS, "jobs_file": stem + RAW_JOBS,
                           "runs_sha256": hashlib.sha256(runs_raw).hexdigest(), "jobs_sha256": hashlib.sha256(jobs_raw).hexdigest(),
                           "observed_at": observed_at, "selected_runs": sel, **prov_extra},
            "human_receipt": "attest_signature", "limits": list(LIMITS if kind == "alert" else LIMITS_A1), "tool_sha": tool_sha()}


def tool_sha():
    return hashlib.sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def record(result_path, env_name, gate, covers, register=None, inbox=None, verifier="user", replaces=None):
    inbox = Path(inbox or ROOT.parent / "ai-hq-inbox").resolve()
    p = Path(result_path).resolve()
    if inbox not in p.parents:
        raise ValueError("result file must be stored in ai-hq-inbox")
    raw = p.read_bytes()
    res = json.loads(raw)
    if not isinstance(res, dict) or res.get("tool") != TOOL or res.get("kind") not in ("alert", "alert_a1") \
            or res.get("result") not in ("PASS", "FAIL") or not re.fullmatch(r"[0-9a-f]{64}", str(res.get("fingerprint"))) \
            or not re.fullmatch(r"[0-9a-f]{40}", str(res.get("commit"))):
        raise ValueError("not an alert_proof result")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,40}", env_name):
        raise ValueError("environment name")
    reg = register if register is not None else json.loads((ROOT / "registry" / "stages.json").read_text(encoding="utf-8"))
    g = next((x for x in reg.get("gates", []) if x.get("id") == gate), None)
    kind = res["kind"]
    allowed = (g or {}).get("accepts", {}).get(kind)
    if not isinstance(allowed, list) or set(covers) - set(allowed):
        raise ValueError("gate %s does not accept an alert result for %s" % (gate, ",".join(covers) or "-"))
    return {"level": "real", "result": res["result"], "commit": res["commit"], "env": "%s@%s" % (env_name, res["fingerprint"]),
            "method": "tools/alert_proof.py", "basis": "ai-hq-inbox:%s#%s" % (p.relative_to(inbox).as_posix(), hashlib.sha256(raw).hexdigest()),
            "verifier": verifier, "recheck": [WORKFLOW, BASELINE, "tools/alert_proof.py"] if kind == "alert" else [".github/workflows/hq-a1-watch.yml", A1_BASELINE, "tools/alert_proof.py"], "covers": list(covers), "replaces": replaces}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="alert_proof")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect")
    for a in ("--runs", "--jobs", "--commit", "--out"):
        c.add_argument(a, required=True)
    c.add_argument("--drill-run", type=int, required=True)
    c.add_argument("--kind", choices=("alert", "alert_a1"), default="alert")
    gt = sub.add_parser("gather")      # alert_a1 전용: 원자료(실행 목록+선택 실행들의 작업 목록)를 공개 API 에서 받아 파일로
    gt.add_argument("--commit", required=True); gt.add_argument("--drill-run", type=int, required=True); gt.add_argument("--stem", required=True)
    r = sub.add_parser("record")
    r.add_argument("--result", required=True)
    r.add_argument("--env-name", required=True)
    r.add_argument("--gate", required=True)
    r.add_argument("--covers", nargs="*", default=[])
    a = ap.parse_args(argv)
    if a.cmd == "gather":
        if not SAFE_NAME.fullmatch(Path(a.stem).name) or Path(a.stem).with_name(Path(a.stem).name + RAW_RUNS).exists() or Path(a.stem).with_name(Path(a.stem).name + RAW_JOBS).exists():
            sys.exit("이름 형식 오류 또는 이미 있음")
        base, _ = load_baseline(a.commit, A1_BASELINE)
        try:
            rr, jr = gather_a1(a.drill_run, base)
        except OnlineUnavailable as e:
            print("NOT_RUN: 공개 API 를 못 읽음 (%s)" % e); return 3
        Path(a.stem + RAW_RUNS).write_bytes(rr); Path(a.stem + RAW_JOBS).write_bytes(jr)
        print("원자료 저장: %s%s·%s (이어서 collect --kind alert_a1 --runs … --jobs …)" % (a.stem, RAW_RUNS, RAW_JOBS)); return 0
    if a.cmd == "collect":
        out = Path(a.out)
        if out.exists():
            sys.exit("결과 파일은 새 파일로 (--out)")
        rr, jr = Path(a.runs).read_bytes(), Path(a.jobs).read_bytes()
        if not SAFE_NAME.fullmatch(out.stem):
            sys.exit("결과 이름은 영문·숫자·.-_ 만")
        sfxs = (RAW_RUNS, RAW_JOBS, ON_RECEIPT, ON_RUNS, ON_JOBS)
        if any(out.with_name(out.stem + x).exists() for x in sfxs):
            sys.exit("원자료·대조 사본이 이미 있음")
        base, _ = load_baseline(a.commit) if a.kind == "alert" else load_baseline(a.commit, A1_BASELINE)
        try:
            receipt, f_runs, f_jobs = verify_online(rr, jr, a.drill_run, base)
        except OnlineUnavailable as e:
            print("NOT_RUN: 온라인 대조 못 함 (%s) — 파일을 만들지 않음, 잠시 뒤 다시" % e)
            return 3
        receipt_raw = (json.dumps(receipt, ensure_ascii=False, indent=1, sort_keys=True) + "\n").encode()
        if receipt["status"] != "PASS":
            print("FAIL: 온라인 대조 불일치 — 파일을 만들지 않음:", "; ".join(receipt["mismatches"]) or "선택한 실행 없음")
            return 1
        obj = collect(rr, jr, a.drill_run, a.commit, stem=out.stem, receipt_raw=receipt_raw, kind=a.kind)
        raw = (json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True) + "\n").encode()
        files = [(out.with_name(out.stem + RAW_RUNS), rr), (out.with_name(out.stem + RAW_JOBS), jr), (out.with_name(out.stem + ON_RECEIPT), receipt_raw),
                 (out.with_name(out.stem + ON_RUNS), f_runs), (out.with_name(out.stem + ON_JOBS), f_jobs), (out, raw)]
        for path, data in files:          # 임시 파일에 모두 쓴 뒤 한꺼번에 확정(중간 실패 시 일부만 남지 않게, 결과 파일은 마지막)
            path.with_name(path.name + ".tmp").write_bytes(data)
        for path, _ in files:
            path.with_name(path.name + ".tmp").replace(path)
        print("alert %s sha256=%s (온라인 대조 PASS)" % (obj["result"], hashlib.sha256(raw).hexdigest()))
        return 0 if obj["result"] == "PASS" else 1
    print(json.dumps({"gate": a.gate, "record": record(a.result, a.env_name, a.gate, a.covers)}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
