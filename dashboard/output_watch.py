"""산출물 정지 감시 (작업 G, 2026-12-17 · 설계 야간 E). **읽기 전용 · 브리핑 표시 전용.**

실행이 '성공'이어도 산출물이 안 나올 수 있다 (12-11~12-16 PTA 업로드 정지, 12-08 차트 판정 미생성). 기존 예약 감시(schedwatch)는
실행 여부와 '결과 저장소에 아무 커밋'만 봐서 이것을 못 잡았다. 이 파일은 두 규칙을 더한다.
  R1 OUTPUT_STALE  산출물 나이: 사업별 산출물 경로를 건드린 마지막 커밋 시각 뒤로 기대 회차(미국 거래일·매일 달력, 휴장일 반영)가
                   miss_k 번 지났는데(기한 = 회차 + grace_h) 새 산출물 커밋이 없음. 회차 early_h 전 산출도 그 회차 것으로 인정(일찍 깨운 실행).
  R2 REPEAT_HOLD   같은 작업 id 가 연속 K(3)번 HOLD/FAIL (1시간 안 재시도는 1번으로 셈). 그 사업의 OK 가 사이에 있으면 끊김.
의도된 정지: 명부 status(paused·quarantined·retired), 표의 expect=none, 또는 schedules.json output_watch.pauses(since~until)에 있으면
            경보 대신 '의도된 정지'. until 이 지나면 자동으로 다시 본다.
자료: GitHub 커밋 시각(커밋 API path 필터)과 schedwatch 가 이미 읽는 워크플로 실행·job 목록만. 기존 읽기 권한 그대로, 비용 0.
못 읽으면 판정하지 않고 '모름' (0·정상으로 적지 않는다).

연결: brief.py 의 '산출물 정지' 칸(panels.stall)에만 쓴다. 채팅·텔레그램·이슈 경보(schedwatch.round_lines·heal·precheck)에는
연결하지 않았다 — 채팅 경보는 A2 판정(12-21) 뒤 별도 승인. 내용 채움 검사(R1c)는 이 파일 범위 밖.

실행:
  python dashboard/output_watch.py [--json]     # 사업별 판정 (GitHub API 읽기만)
"""
import argparse
import json
import re
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
TABLE = HERE / "schedules.json"
KST = timezone(timedelta(hours=9))
NON_OK = {"HOLD", "FAIL"}
PAUSE_STATUS = {"paused", "quarantined", "retired"}
RETRY_MERGE = timedelta(hours=1)
R2_K = 3
R2_LOOKBACK_H = 72  # 같은 회차를 다음날 다시 깨운 실행까지 보려고 schedwatch(31시간)보다 넓게
DETAIL_CAP = 20  # path_contains 업무: 커밋별 파일 목록을 최대 이만큼만 연다
VERDICT = {"ok": "정상", "stall": "정지 의심", "paused": "의도된 정지", "unknown": "모름"}
CAL_TEXT = {"us_trading": "미국 거래일", "weekday": "평일", "daily": "매일"}
_DATE = re.compile(r"\d{4}-\d\d-\d\d")


# --- NYSE 달력 (규칙 계산, 표 만료 없음. 단축 거래일은 거래일) ---
def _easter(y):
    a, b, c = y % 19, y // 100, y % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7  # noqa: E741
    m = (a + 11 * h + 22 * l) // 451
    return date(y, (h + l - 7 * m + 114) // 31, (h + l - 7 * m + 114) % 31 + 1)


def _nth(y, m, wd, n):
    d = date(y, m, 1)
    return d + timedelta(days=(wd - d.weekday()) % 7) + timedelta(weeks=n - 1)


def _last(y, m, wd):
    d = (date(y, m + 1, 1) if m < 12 else date(y + 1, 1, 1)) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - wd) % 7)


def _obs(d):
    return d - timedelta(days=1) if d.weekday() == 5 else d + timedelta(days=1) if d.weekday() == 6 else d


def holidays(y):
    h = set()
    ny = date(y, 1, 1)
    if ny.weekday() == 6:
        h.add(ny + timedelta(days=1))
    elif ny.weekday() < 5:
        h.add(ny)
    h |= {_nth(y, 1, 0, 3), _nth(y, 2, 0, 3), _easter(y) - timedelta(days=2), _last(y, 5, 0),
          _obs(date(y, 6, 19)), _obs(date(y, 7, 4)), _nth(y, 9, 0, 1), _nth(y, 11, 3, 4), _obs(date(y, 12, 25))}
    return h


def is_us_trading(d):
    return d.weekday() < 5 and d not in holidays(d.year)


def day_ok(cal, d):
    if cal == "us_trading":
        return is_us_trading(d)
    if cal == "weekday":
        return d.weekday() < 5
    if cal == "daily":
        return True
    raise ValueError(cal)


def expected_slots(task, start, end):
    """[start, end] 안의 기대 산출 회차 (UTC). slot_utc = 'HH:MM' (그 달력 날짜 D 의 UTC 시각)."""
    hh, mm = (int(x) for x in task["slot_utc"].split(":"))
    out, d = [], (start - timedelta(days=1)).date()
    while d <= end.date():
        if day_ok(task["calendar"], d):
            t = datetime.combine(d, time(hh, mm), tzinfo=timezone.utc)
            if start <= t <= end:
                out.append(t)
        d += timedelta(days=1)
    return out


# --- 판정 (순수 함수) ---
def paused(task, now, unit_status=None, pauses=()):
    """의도된 정지면 이유 문자열, 아니면 None. 기한 지난 정지는 무시(경보 재개)."""
    st = (unit_status or {}).get(task.get("unit"))
    if st in PAUSE_STATUS:
        return f"명부 status={st}"
    if task.get("expect") == "none":
        return task.get("why_none", "기대 산출물 없음")
    today = now.astimezone(KST).strftime("%Y-%m-%d")
    for p in pauses or ():
        if isinstance(p, dict) and task["id"] in p.get("tasks", ()) and p.get("since", "") <= today <= p.get("until", ""):
            return f"정지 표 {p.get('id')} (~{p['until']})" + (f" · {p['why']}" if p.get("why") else "")
    return None


def r1_output_age(task, out_times, now, unit_status=None, pauses=()):
    """R1. out_times = 산출물 경로를 건드린 커밋 시각 목록(UTC). → finding dict 또는 None(정상).
    at = miss_k 번째 빈 회차의 기한 (고정 → 중복 제거)."""
    why = paused(task, now, unit_status, pauses)
    if why:
        return {"task": task["id"], "name": task["name"], "slot": None, "states": ["PAUSED"], "at": None, "note": why}
    last = max(out_times) if out_times else None
    if last is None:
        return {"task": task["id"], "name": task["name"], "slot": None, "states": ["OUTPUT_STALE"], "at": now,
                "note": "산출물 커밋 기록 없음(읽은 범위 안) — 0 이나 정상으로 보이지 않게 정지 의심"}
    early = timedelta(hours=task.get("early_h", 12))
    grace = timedelta(hours=task["grace_h"])
    due = [s for s in expected_slots(task, last + early - timedelta(minutes=1), now) if last < s - early and s + grace <= now]
    k = task["miss_k"]
    if len(due) < k:
        return None
    return {"task": task["id"], "name": task["name"], "slot": None, "states": ["OUTPUT_STALE"], "at": due[k - 1] + grace,
            "note": f"마지막 산출물 {last.astimezone(KST):%m-%d %H:%M} KST, 그 뒤 기대 회차 {len(due)}번 빔 (기준 {k}번, {CAL_TEXT.get(task['calendar'], task['calendar'])})"}


def collapse_retries(events):
    """같은 작업 id 의 1시간 안 재시도는 하나로 (마지막 결과, 시각은 첫 번째)."""
    out = []
    for e in sorted(events, key=lambda e: e["t"]):
        if out and out[-1]["key"] == e["key"] and e["t"] - out[-1]["t"] <= RETRY_MERGE:
            out[-1] = {**e, "t": out[-1]["t"]}
        else:
            out.append(e)
    return out


def _sig(reason):
    return re.sub(r"\d+(\.\d+)?", "N", reason or "").strip()


def r2_repeat(task, events, now, k=R2_K):
    """R2. events = [{t, key, result: OK|HOLD|FAIL, reason}] (할 일 없음 NOOP 은 빼고 넘김).
    작업 id 마다 그 사업의 마지막 OK 뒤 HOLD/FAIL 이 k 번(재시도 묶은 뒤) 쌓이면 REPEAT_HOLD. at = k 번째 시각 (고정)."""
    evs = collapse_retries([e for e in events if e["t"] <= now])
    out = []
    last_ok_any = max((e["t"] for e in evs if e["result"] == "OK"), default=None)
    by = {}
    for e in evs:
        if e["result"] == "OK":
            by[e["key"]] = []
        elif e["result"] in NON_OK and e["key"]:
            by.setdefault(e["key"], []).append(e)
    for key, fails in by.items():
        fails = [f for f in fails if last_ok_any is None or f["t"] > last_ok_any]
        if len(fails) >= k:
            reasons = sorted({_sig(f.get("reason", "")) for f in fails if f.get("reason")})
            out.append({"task": task["id"], "name": task["name"], "slot": None, "states": ["REPEAT_HOLD"], "at": fails[k - 1]["t"],
                        "note": f"작업 {key} 연속 {len(fails)}번 HOLD/FAIL (기준 {k}번, 첫 {fails[0]['t'].astimezone(KST):%m-%d %H:%M} KST)"
                                + (f" · 이유 {'; '.join(reasons)[:120]}" if reasons else "")})
    return out


def merge(findings):
    """같은 업무에 OUTPUT_STALE 이 있으면 그 업무의 MISSED·OUTPUT_MISSING·SKIPPED 회차 줄을 한 줄 원인 요약으로 접는다
    (채팅 경보를 켤 때 쓸 것. 지금은 브리핑에 연결하지 않음)."""
    stale = {f["task"] for f in findings if "OUTPUT_STALE" in f["states"]}
    fold = {"MISSED", "OUTPUT_MISSING", "SKIPPED"}
    keep, cause = [], {}
    for f in findings:
        if f["task"] in stale and f.get("slot") is not None and set(f["states"]) <= fold:
            for s in f["states"]:
                cause.setdefault(f["task"], {}).setdefault(s, 0)
                cause[f["task"]][s] += 1
            continue
        keep.append(f)
    for f in keep:
        if f["task"] in cause and "OUTPUT_STALE" in f["states"]:
            f["note"] += " · 원인 회차: " + ", ".join(f"{k} {v}" for k, v in sorted(cause[f["task"]].items()))
    return keep


def engine_events(runs, jobs):
    """워크플로 실행 → R2 사건. 작업 id = job 이름 안의 회차 날짜(없으면 실행 날짜 UTC). 일함=OK, 실패=FAIL, 건너뜀·취소·도는 중=제외."""
    import schedwatch
    out = []
    for r in runs or []:
        if not schedwatch._usable(r) or r.get("status") != "completed":
            continue
        js = (jobs or {}).get(r.get("id"))
        k = schedwatch.classify_run(r, js)
        if k not in ("work", "failed"):
            continue
        m = _DATE.findall(" ".join(str(j.get("name", "")) for j in js or []))
        t = schedwatch._t(r["created_at"])
        out.append({"t": t, "key": m[0] if m else t.strftime("%Y-%m-%d"), "result": "OK" if k == "work" else "FAIL",
                    "reason": "" if k == "work" else str(r.get("conclusion") or "")})
    return out


def expect_text(task):
    if task.get("expect") == "none":
        return task.get("why_none", "기대 산출물 없음")
    hh, mm = (int(x) for x in task["slot_utc"].split(":"))
    k = (datetime(2026, 1, 1, hh, mm, tzinfo=timezone.utc).astimezone(KST)).strftime("%H:%M")
    return (f"{CAL_TEXT.get(task['calendar'], task['calendar'])} 1회 ({task['slot_utc']} UTC = KST {k} 회차, 기한 +{task['grace_h']}시간) · "
            f"{task['miss_k']}회차 넘게 비면 정지 의심")


def judge(task, now, out_times=None, out_ok=True, events=None, ev_ok=True, unit_status=None, pauses=(), bound=None):
    """사업 한 줄 판정 → {task, name, verdict(ok|stall|paused|unknown), label, last_output, expected, notes, findings}.
    out_ok/ev_ok = 그 자료를 읽었나. bound = 마지막 산출물이 이 시각보다 앞이라는 것만 앎(커밋을 다 열어 보지 못함):
    그 시각으로도 정지면 정지 의심, 아니면 모름."""
    row = {"task": task["id"], "name": task["name"], "unit": task.get("unit"), "verdict": "unknown", "last_output": None,
           "expected": expect_text(task), "notes": [], "findings": []}
    why = paused(task, now, unit_status, pauses)
    if why:
        row.update(verdict="paused", notes=[why])
        return _label(row)
    flagged, unknown = [], []
    if not out_ok:
        unknown.append("산출물 커밋을 못 읽음")
    elif bound is not None:
        f = r1_output_age(task, [bound], now)
        row["last_output"] = None
        if f and "OUTPUT_STALE" in f["states"]:
            f["note"] = f["note"].replace("마지막 산출물 ", "마지막 산출물 ≤ ", 1)
            flagged.append(f)
        else:
            unknown.append(f"마지막 산출물이 {bound.astimezone(KST):%m-%d %H:%M} KST 이전인 것만 앎 (커밋 {DETAIL_CAP}개까지만 열어 봄)")
    else:
        row["last_output"] = max(out_times) if out_times else None
        f = r1_output_age(task, out_times or [], now)
        if f:
            flagged.append(f)
    if task.get("r2"):
        if not ev_ok:
            unknown.append("실행 기록(R2)을 못 읽음")
        else:
            flagged += r2_repeat(task, events or [], now)
    row["findings"] = flagged
    if flagged:
        row["verdict"] = "stall"
        row["notes"] = [f["note"] for f in flagged] + unknown
    elif unknown:
        row["verdict"] = "unknown"
        row["notes"] = unknown
    else:
        row["verdict"] = "ok"
    return _label(row)


def _label(row):
    row["label"] = VERDICT[row["verdict"]]
    return row


# --- 표 ---
def load(path=TABLE):
    """→ (업무 목록, 정지 표). schedules.json 최상위 output_watch 칸."""
    d = json.loads(Path(path).read_text(encoding="utf-8"))["output_watch"]
    return d["tasks"], d.get("pauses", [])


# --- GitHub 읽기 (판정과 분리) ---
def fetch_outputs(task, gh):
    """→ (out_times, ok, bound). 커밋 API path 필터 1번. path_contains 가 있으면 커밋별 파일 목록을 DETAIL_CAP 개까지 열어 본다."""
    import schedwatch
    base = f"repos/{schedwatch.OWNER}/{task['repo']}/commits?sha={task.get('ref', 'main')}&path={task['path']}"
    want = task.get("path_contains")
    c = gh(base + f"&per_page={DETAIL_CAP if want else 1}")
    if not isinstance(c, list):
        return None, False, None
    times = []
    if not want:
        for x in c[:1]:
            t = schedwatch._t(((x.get("commit") or {}).get("committer") or {}).get("date"))
            if t is None:
                return None, False, None
            times.append(t)
        return times, True, None
    oldest = None
    for x in c[:DETAIL_CAP]:
        t = schedwatch._t(((x.get("commit") or {}).get("committer") or {}).get("date"))
        sha = x.get("sha")
        if t is None or not sha:
            return None, False, None
        d = gh(f"repos/{schedwatch.OWNER}/{task['repo']}/commits/{sha}")
        if not isinstance(d, dict) or not isinstance(d.get("files"), list):
            return None, False, None
        if any(want in str(f.get("filename", "")) for f in d["files"] if isinstance(f, dict)):
            return [t], True, None
        oldest = t if oldest is None or t < oldest else oldest
    if len(c) < DETAIL_CAP:  # 경로의 커밋을 다 봤는데 산출물이 없음 → 기록 없음
        return [], True, None
    return None, True, oldest


def fetch_events(task, now, gh):
    """R2 사건: 연결된 schedwatch 업무의 워크플로 실행·job (R2_LOOKBACK_H). → (events, ok)."""
    import schedwatch
    sw = {t["id"]: t for t in schedwatch.load()}.get(task["r2"]["schedwatch"])
    if not sw or sw.get("kind") != "runs":
        return None, False
    since = (now - timedelta(hours=R2_LOOKBACK_H)).strftime("%Y-%m-%dT%H:%M:%SZ")
    d = gh(f"repos/{schedwatch.OWNER}/{sw['repo']}/actions/workflows/{sw['workflow']}/runs?per_page=100&created=%3E%3D{since}")
    if not isinstance(d, dict):
        return None, False
    runs = d.get("workflow_runs") or []
    jobs = {}
    for r in runs:
        if r.get("status") == "completed" and schedwatch._usable(r) and r.get("conclusion") in ({"success"} | schedwatch.FAILED):
            j = gh(f"repos/{schedwatch.OWNER}/{sw['repo']}/actions/runs/{r['id']}/jobs?per_page=50")
            if not isinstance(j, dict):
                return None, False
            jobs[r["id"]] = j.get("jobs")
    return engine_events(runs, jobs), True


def run_all(now=None, unit_status=None, gh=None, tasks=None, pauses=None):
    """→ 사업별 판정 줄 목록. 못 읽은 자료는 그 줄을 '모름'으로 (조용한 실패 없음)."""
    import schedwatch
    now = now or datetime.now(timezone.utc)
    gh = gh or schedwatch._gh
    if tasks is None:
        tasks, tp = load()
        pauses = tp if pauses is None else pauses
    out = []
    for t in tasks:
        if paused(t, now, unit_status, pauses or ()):
            out.append(judge(t, now, unit_status=unit_status, pauses=pauses or ()))
            continue
        times, ok, bound = fetch_outputs(t, gh)
        evs, eok = (fetch_events(t, now, gh) if t.get("r2") else (None, True))
        out.append(judge(t, now, times, ok, evs, eok, unit_status, pauses or (), bound))
    return out


def unit_statuses(reg):
    import registry
    return {u["id"]: u.get("status") for u in registry.units(reg) if isinstance(u, dict) and u.get("id")}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    import registry
    try:
        us = unit_statuses(registry.load())
    except Exception:  # noqa: BLE001 — 명부를 못 읽어도 판정은 함 (의도된 정지는 표의 expect·pauses 만)
        us = {}
    now = datetime.now(timezone.utc)
    rows = run_all(now, us)
    if a.json:
        print(json.dumps([{**{k: v for k, v in r.items() if k != "findings"},
                           "last_output": r["last_output"].strftime("%Y-%m-%dT%H:%M:%SZ") if r["last_output"] else None} for r in rows],
                         ensure_ascii=False, indent=1))
        return
    for r in rows:
        last = r["last_output"].astimezone(KST).strftime("%m-%d %H:%M KST") if r["last_output"] else "모름"
        print(f"- {r['name']} · 마지막 산출물 {last} · {r['label']}" + (f" ({'; '.join(r['notes'])})" if r["notes"] else ""))


if __name__ == "__main__":
    main()
