"""비서실장 읽기 전용 브리핑 (PAR-C, 2026-12-09): 지금 중요한 것 한 장 → 보관함 brief.json.

**읽기·권고 전용.** 기록판·예약 감시·A2 고정 정보를 읽기만 하고, 승인·실행·재실행·알림 발송·원장 쓰기를 하지 않는다. LLM 호출 없음(결정적 집계, 비용 $0).
예약·채팅 게시에 연결하지 않았다 — 연결은 P0 실운영 검증(12-10)과 A2 판정(12-21) 뒤 별도 승인. 고정 파일(discover.DET_FILES)은 읽기만 한다.

항목 4종 (섞지 않는다):
  fact            사실 — 방금 읽은 입력에서 그대로 나온 값. 근거(evidence: 입력 이름·시각)가 반드시 있다.
  estimate        추정 — 사실에서 이어 생각한 것. 근거 항목(basis)을 가리킨다. 틀릴 수 있다.
  unverified      미검증 — 입력이 없거나 못 읽었거나 낡아서 '모름'. 0 이나 정상으로 적지 않는다.
  recommendation  AI 권고 — 규칙이 만든 제안(사람이 결정). 근거 항목(basis)을 가리키고, 스스로 실행하지 않는다 (action 은 항상 "none").
검사 `check_brief` 가 이 약속을 지키는지 본다 (쓰기 전에 실패하면 쓰지 않는다).

실행:
  python dashboard/brief.py            # 브리핑 JSON 을 화면에만 (파일 안 씀)
  python dashboard/brief.py write      # 보관함 brief.json 에 씀 (--out 으로 다른 곳)
  python dashboard/brief.py --no-net   # 예약 감시·산출물 정지 감시·Actions 사용량 실시간 측정(GitHub 읽기)을 건너뜀 → 예약·산출물 칸은 '미검증'/UNKNOWN, 사용량은 스냅샷 파일

산출물 정지 칸(panels.stall, 12-17): output_watch.py 의 R1(산출물 나이)·R2(같은 작업 연속 HOLD/FAIL) 판정을 사업별 한 줄로
(사업·마지막 산출물 시각·기대·판정 정상/정지 의심/의도된 정지/모름). 화면 표시 전용 — 채팅 경보 연결은 A2 판정(12-21) 뒤 별도 승인.
"""
import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
HQ = HERE.parent
sys.path.insert(0, str(HERE))

VERSION = 1
KST = timezone(timedelta(hours=9))
KINDS = ("fact", "estimate", "unverified", "recommendation")
LABEL = {"fact": "사실", "estimate": "추정", "unverified": "미검증", "recommendation": "AI 권고"}
LEDGER_STALE_H = 72  # 승인 유효 기간(72h)과 같게: 이보다 오래 새 줄이 없으면 채팅 승인이 안 들어오는지 의심
RECONCILE_STALE_H = 13  # 정상 회차 간격 최대 12시간(09:13→15:13→21:13→다음 09:13) + 여유 1시간
FREEZE_SOON_D = 7
USAGE_STALE_H = 48  # Actions 사용량 측정이 이보다 오래되면 값은 '모름' (12-03 측정값이 그대로 남아 있던 적 있음)
# 저장소의 data/actions_usage.json 은 스냅샷이다: 12-03 #35 뒤로 대시보드 실행(contents: read)은 매회 재기만 하고 파일에 쓰지 않는다.
# 그래서 네트워크를 켠 실행(main)은 usage.measure() 로 그 자리에서 다시 잰다(읽기만). 실패하면 스냅샷으로 돌아가고 그렇게 적는다.
USAGE_SNAPSHOT_WHY = "저장소 스냅샷(data/actions_usage.json)은 자동 갱신 경로가 없음 — 대시보드 실행은 매회 재지만 파일에 쓰지 않음"
DECISIONS_SHOWN = 3
MAX_LIST = 5


def _now():
    return datetime.now(timezone.utc)


def _iso(t):
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(s):
    """UTC 'Z' 또는 오프셋 없는 값만 받는다. 오프셋(+09:00)이 붙은 값은 시각을 어긋나게 읽을 수 있어 받지 않음(None=모름)."""
    s = str(s or "")
    if len(s) < 19 or (len(s) > 19 and s[19:] not in ("Z", "z")):
        return None
    try:
        return datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


class _Items:
    def __init__(self):
        self.rows = []

    def add(self, kind, area, text, evidence=None, basis=None):
        n = sum(1 for r in self.rows if r["area"] == area) + 1
        item = {"id": f"{area}-{n}", "kind": kind, "label": LABEL[kind], "area": area, "text": text}
        if kind in ("fact", "unverified"):
            item["evidence"] = list(evidence or [])
        if kind in ("estimate", "recommendation"):
            item["basis"] = list(basis or [])
        if kind == "recommendation":
            item["action"] = "none"
        self.rows.append(item)
        return item["id"]


# --- 입력 읽기: 모두 읽기만. 실패는 예외 대신 상태로 ---
def read_ledger(path, now):
    """→ (입력 상태, rows). 없으면 missing, 읽다 실패하면 unreadable."""
    import ledger
    path = Path(path)
    if not path.exists():
        return {"name": "ledger", "status": "missing", "asof": None}, None
    try:
        ok, n, last, bad = ledger.verify(path)
        rows = [r for r in ledger.read(path) if "_bad" not in r and isinstance(r, dict)]
        orph = ledger.orphans(path, now) if ok else []
        runs = [r for r in ledger.read(path) if r.get("source") == "chat" and r.get("kind") == "실행" and "seq" in r] if ok else []
        open_runs = ledger._open_runs(runs, now) if ok else []
    except Exception as e:  # noqa: BLE001 — 읽기 실패는 '모름'으로
        return {"name": "ledger", "status": "unreadable", "asof": None, "error": type(e).__name__}, None
    sync_state = None  # 보조 상태 파일(ledger_sync.json): 없거나 못 읽으면 None = 수집 상태 모름
    try:
        sync_state = json.loads((path.parent / ledger.SYNC_STATE).read_text(encoding="utf-8"))
        if not isinstance(sync_state, dict):
            sync_state = None
    except (OSError, ValueError, RecursionError):
        pass
    return {"name": "ledger", "status": "ok", "asof": _iso(now), "chain_ok": ok, "events": n, "broken_at": bad,
            "head": (last or "")[:12], "orphans": orph, "open_runs": open_runs, "sync": sync_state}, rows


def read_json(name, path, now):
    path = Path(path)
    if not path.exists():
        return {"name": name, "status": "missing", "asof": None}, None
    try:
        return {"name": name, "status": "ok", "asof": _iso(now)}, json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as e:  # 깊게 중첩된 파일도 '못 읽음'
        return {"name": name, "status": "unreadable", "asof": None, "error": type(e).__name__}, None


def read_watch(now, runner):
    """runner(now) → (findings, unreadable repos). runner 가 None 이면 건너뜀, 예외면 못 읽음."""
    if runner is None:
        return {"name": "schedwatch", "status": "skipped", "asof": None}, None, []
    try:
        found, lost = runner(now)
    except Exception as e:  # noqa: BLE001
        return {"name": "schedwatch", "status": "unreadable", "asof": None, "error": type(e).__name__}, None, []
    return {"name": "schedwatch", "status": "ok", "asof": _iso(now)}, found, lost


def default_watch(now):
    import schedwatch
    found, lost = schedwatch.run_all(now)
    return schedwatch.pick(found, now, all_=True), lost


def default_usage(now):
    """Actions 사용량을 지금 다시 잰다 (usage.measure — GitHub 읽기만, 파일 안 씀)."""
    import usage
    return usage.measure(now)


def read_usage(now, path, runner):
    """→ (상태, 자료). runner 가 있으면 실시간 측정을 먼저 쓰고, 못 재거나 일부가 지난 값이면 스냅샷 파일로 돌아간다.
    상태의 source: live(실시간) | snapshot(파일). live_status: skipped | ok | unreadable | partial."""
    live = "skipped"
    if runner is not None:
        try:
            got = runner(now)
            if isinstance(got, list) and got and isinstance(got[0], dict) and isinstance(got[0].get("by_repo"), list):
                if not got[0].get("stale"):
                    return {"name": "actions_usage", "status": "ok", "asof": _iso(now), "source": "live", "live_status": "ok"}, got
                live = "partial"
            else:
                live = "unreadable"
        except Exception:  # noqa: BLE001 — 실시간 측정이 죽어도 스냅샷으로 브리핑은 낸다
            live = "unreadable"
    st, data = read_json("actions_usage", path, now)
    return {**st, "source": "snapshot", "live_status": live}, data


def _usage_ev(st):
    return ["actions_usage(실시간 측정)"] if st.get("source") == "live" else ["actions_usage.json"]


def default_det_hash():
    import discover
    return discover.det_hash()


# --- 칸별 항목 ---
def _uses(rows):
    u = {}
    for r in rows:
        if r.get("kind") == "승인" and r.get("msg"):
            u[r["msg"]] = u.get(r["msg"], 0) + 1
    return u


def qualified_human(r, uses):
    """ledger._check_rows 의 사람 승인 자격과 같게: 채팅 줄 + chat_cited + 사용자 원문 id + 그 원문이 승인 줄 하나에만 쓰임."""
    import ledger
    return (r.get("kind") == "승인" and r.get("actor") == "user" and r.get("source") == "chat" and r.get("provenance") == "chat_cited"
            and bool(ledger.CMSG_RE.match(r.get("msg") or "")) and uses.get(r.get("msg"), 0) == 1)


def effective_expiry(r):
    """ledger 와 같게 min(expires, 기록 시각+72h). 못 읽으면 None(= 막힘으로 보고 대기에 안 셈)."""
    import ledger
    e, a = _parse(r.get("expires")), _parse(r.get("at"))
    if not e or not a:
        return None
    return min(e, a + timedelta(hours=ledger.MAX_APPROVAL_H))


def pending_approvals(rows, now):
    """→ (정정 줄 뺀 시간순 줄, 승인 대기 줄 목록). 정정된 줄은 없는 줄, 만료 경계는 ledger._check_rows 와 같게(now >= 만료),
    같은 업무·대상에 사람 결정이 뒤따른 AI 권고는 처리된 것."""
    srt = sorted(rows, key=lambda r: r.get("seq", 0) if isinstance(r.get("seq"), int) else 0)
    voided = {r.get("of") for r in srt if r.get("kind") == "정정"}
    srt = [r for r in srt if r.get("seq") not in voided]
    uses, wait, latest = _uses(srt), [], {}
    for r in srt:
        if r.get("kind") == "지시":
            latest[str(r.get("ref"))] = r
    wait += [r for r in latest.values() if r.get("state") == "AWAITING_APPROVAL"]
    for i, r in enumerate(srt):
        exp = effective_expiry(r)
        if r.get("kind") == "승인" and r.get("state") == "AWAITING_APPROVAL" and r.get("actor") != "user" and exp and now < exp:
            if not any(qualified_human(x, uses) and str(x.get("ref")) == str(r.get("ref"))
                       and str(x.get("target")) == str(r.get("target")) for x in srt[i + 1:]):
                wait.append(r)
    return srt, wait


def ledger_items(it, st, rows, now):
    ev = ["ledger"]
    if st["status"] != "ok":
        it.add("unverified", "ledger", f"작업 기록판을 읽지 못함({st['status']}) — 지시·승인 상태는 모름", ev)
        return
    n = st["events"]
    if not st["chain_ok"]:
        a = it.add("fact", "ledger", f"기록판 사슬이 {st['broken_at']}번째 줄에서 깨짐 (전체 {n}줄)", ev)
        it.add("recommendation", "ledger", "사람이 그 줄을 확인할 때까지 기록판에 더 쓰지 말 것 (승인 필요 작업은 막힘)", basis=[a])
        return
    it.add("fact", "ledger", f"기록판 사슬 정상, {n}줄", ev)
    times = [_parse(r.get("at")) for r in rows]
    times = [t for t in times if t]
    if any(t > now + timedelta(minutes=5) for t in times):
        it.add("unverified", "ledger", "기록판에 미래 시각 줄이 있음 — 시계 이상이거나 잘못된 기록, 최신 여부는 모름", ev)
        last = None
    else:
        last = max(times, default=None)
    if last:
        age = now - last
        f = it.add("fact", "ledger", f"시각이 읽히는 줄 중 가장 늦은 시각 {_iso(last)} ({int(age.total_seconds() // 3600)}시간 전)", ev)
        if age > timedelta(hours=LEDGER_STALE_H):
            e = it.add("estimate", "ledger", f"{LEDGER_STALE_H}시간 넘게 새 줄이 없음 — 채팅 지시·승인이 기록판에 안 들어오고 있을 수 있음", basis=[f])
            it.add("recommendation", "ledger", "채팅에서 받은 지시·승인은 ledger.py order/approve 로 기록 (기록 없으면 claim 이 막음)", basis=[e])
    else:
        it.add("unverified", "ledger", "기록판에 시각이 있는 줄이 없음 — 최신 여부는 모름", ev)
    ss = st.get("sync")
    if not ss:
        it.add("unverified", "ledger", "기록판 수집 상태 파일이 없음 — '입력 없음'인지 '수집 실패'인지 모름", ev)
    elif ss.get("source_ok") is not True:
        it.add("fact", "ledger", f"기록판 수집 실패 또는 상태 불명: {ss.get('error') or '원인 미상'} (마지막 시도 {ss.get('last_sync_at')})", ev)
    else:
        it.add("fact", "ledger", f"기록판 수집 정상(마지막 {ss.get('last_sync_at')}, 덧붙임 {ss.get('appended')}건), 원본의 마지막 입력 시각 {ss.get('last_input_at') or '없음'}", ev)
    rc = (ss or {}).get("reconcile") if isinstance(ss, dict) else None
    if rc is not None and not isinstance(rc, dict):
        it.add("unverified", "ledger", "원문 대조 상태 파일 형식 오류 — 조회 상태·누락 건수 모름 (0건이 아님)", ev)
        rc = None
    elif not rc:
        it.add("unverified", "ledger", "원문 대조(reconcile) 상태 없음 — 조회 상태·완전성·누락 건수 모두 모름 (0건이 아님)", ev)
    elif rc.get("status") == "NOT_RUN":
        it.add("unverified", "ledger", f"원문 대조 NOT_RUN ({rc.get('at')}): {rc.get('error') or '사유 미상'} — 누락 건수 모름(0건이 아님), 마지막 성공 {rc.get('last_success_at') or '없음'}", ev)
    else:
        full = rc.get("status") == "OK"
        f = it.add("fact", "ledger", f"원문 대조 {rc.get('status')}({'전체 조회' if full else '부분·완전성 미확인'}) {rc.get('at')}: {rc.get('since')} 이후 사용자 지시 {rc.get('checked')}건 조회, "
                   f"누락 발견 {rc.get('missing')}건·복구 {rc.get('recovered')}건·미복구 {rc.get('unrecovered')}건·건너뜀 {rc.get('skipped')}건, 마지막 성공 {rc.get('last_success_at') or '없음'} (그 이전 구간은 UNKNOWN)", ev)
        if not full:
            it.add("estimate", "ledger", "전체 조회 성공이 아니라 누락 건수는 하한이다", basis=[f])
    ok_at = _parse((rc or {}).get("last_success_at")) if rc else None
    if ok_at and ok_at > now + timedelta(minutes=5):
        ok_at = None  # 미래 시각 = 믿지 않음
    if rc and (ok_at is None or now - ok_at > timedelta(hours=RECONCILE_STALE_H)):
        e = it.add("estimate", "ledger", f"{RECONCILE_STALE_H}시간 넘게 전체 조회 성공이 없음 — 예약 회차 미실행 또는 조회 실패일 수 있음(정상 간격 최대 12시간, 실패 시 상한 보장 없음)", ev)
    srt, wait = pending_approvals(rows, now)
    if wait:
        ids = ", ".join(f"{r['kind']} {r.get('ref')}" + (f" → {r['target']}" if r.get("target") else "") for r in wait[:MAX_LIST]) + (f" 외 {len(wait) - MAX_LIST}건" if len(wait) > MAX_LIST else "")
        a = it.add("fact", "ledger", f"승인 대기 {len(wait)}건: {ids}", ev)
        it.add("recommendation", "ledger", "대기 중인 승인 건을 사용자에게 묶어서 올릴 것", basis=[a])
    else:
        it.add("fact", "ledger", "기록판 기준 승인 대기 0건 (기록되지 않은 채팅 승인은 보이지 않음)", ev)
    uses = _uses(srt)
    human = [r for r in srt if qualified_human(r, uses)]
    for r in human[-DECISIONS_SHOWN:]:
        it.add("fact", "ledger", f"사용자 결정 기록 {r.get('at')}: {r.get('ref')} → {r.get('label')} ({r.get('target')})", ev)
    if not human:
        it.add("unverified", "ledger", "기록판에 사용자 결정 줄이 없음 — 과거 채팅 승인은 소급 기록하지 않아 결정 이력은 모름", ev)
    for o in st.get("orphans", [])[:MAX_LIST]:
        a = it.add("fact", "ledger", f"고아 의심 실행: {o['task']} · 시도 {o['attempt']} · {o['at']} 부터 RUNNING", ev)
        it.add("recommendation", "ledger", "결과를 사람이 확인한 뒤 기록 (자동 해제 없음)", basis=[a])


def default_stall(now, unit_status):
    import output_watch
    return output_watch.run_all(now, unit_status)


def read_stall(now, runner, unit_status):
    """runner(now, unit_status) → 사업별 판정 줄. None 이면 건너뜀, 예외면 못 읽음."""
    if runner is None:
        return {"name": "output_watch", "status": "skipped", "asof": None}, None
    try:
        rows = runner(now, unit_status)
        if not isinstance(rows, list):
            raise TypeError("rows")
    except Exception as e:  # noqa: BLE001
        return {"name": "output_watch", "status": "unreadable", "asof": None, "error": type(e).__name__}, None
    return {"name": "output_watch", "status": "ok", "asof": _iso(now)}, rows


def _kst(t):
    return t.astimezone(KST).strftime("%m-%d %H:%M KST") if isinstance(t, datetime) else "모름"


def _stall_ev(r):
    return [f"output_watch#{r.get('task')}"]


def stall_items(it, st, rows, units_ok):
    ev = ["output_watch"]
    if st["status"] != "ok":
        why = {"skipped": "건너뜀", "unreadable": "못 읽음"}.get(st["status"], st["status"])
        it.add("unverified", "stall", f"산출물 정지 감시 결과 없음({why}) — 사업 산출물이 나오는지 모름", ev)
        return
    if not units_ok:
        it.add("unverified", "stall", "조직 명부를 못 읽어 명부 status 로 정한 '의도된 정지'를 반영 못 함", ev + ["registry/units.yaml"])
    ids = []
    for r in rows:
        if r.get("verdict") == "stall":
            ids.append(it.add("fact", "stall", f"산출물 정지 의심: {r.get('name')} · 마지막 산출물 {_kst(r.get('last_output'))} · " + "; ".join(r.get("notes") or []), _stall_ev(r)))
        elif r.get("verdict") == "unknown":
            it.add("unverified", "stall", f"산출물 모름: {r.get('name')} — " + "; ".join(r.get("notes") or ["자료 없음"]), _stall_ev(r))
    n = {v: sum(1 for r in rows if r.get("verdict") == v) for v in ("ok", "stall", "paused", "unknown")}
    it.add("fact", "stall", f"산출물 정지 감시 {len(rows)}곳: 정상 {n['ok']} · 정지 의심 {n['stall']} · 의도된 정지 {n['paused']} · 모름 {n['unknown']}", ev)
    if ids:
        it.add("recommendation", "stall", f"산출물 정지 의심 {len(ids)}곳: 실행은 성공해도 산출이 없을 수 있음 — 원인을 보고 조치는 사람이 결정 (채팅 경보는 12-21 뒤)", basis=ids)


def panel_stall(st, rows, now):
    """산출물 정지 칸: 사업마다 한 줄 (사업·마지막 산출물 시각·기대·판정). 못 읽은 사업은 '모름' 줄로 남기고 unknown 에도 적는다."""
    if st["status"] != "ok" or rows is None:
        why = {"skipped": "산출물 정지 감시를 건너뜀(--no-net 또는 연결 안 함)", "unreadable": "산출물 정지 감시가 실패함"}.get(st["status"], st["status"])
        return _unknown(["output_watch"], why, ["사업별 산출물 정지 여부"])
    out, unk = [], []
    order = {"stall": 0, "unknown": 1, "ok": 2, "paused": 3}
    for r in sorted([r for r in rows if isinstance(r, dict)], key=lambda r: order.get(r.get("verdict"), 9)):
        last = r.get("last_output")
        notes = "; ".join(r.get("notes") or [])
        out.append({"kind": "business", "task": r.get("task"), "name": _s(r.get("name")), "verdict": r.get("verdict"), "label": _s(r.get("label")),
                    "last_output": _iso(last) if isinstance(last, datetime) else None, "expected": _s(r.get("expected")), "note": notes,
                    "text": f"{_s(r.get('name'))} · 마지막 산출물 {'해당 없음' if r.get('verdict') == 'paused' and last is None else _kst(last)} · 기대: {_s(r.get('expected'))} · {_s(r.get('label'))}" + (f" ({notes})" if notes else ""),
                    "evidence": _stall_ev(r)})
        if r.get("verdict") == "unknown":
            unk.append(f"{_s(r.get('name'))}: {notes or '자료 없음'}")
    return _panel(out, ["output_watch", "schedules.json#output_watch"], st["asof"], unk + ["내용이 빈 산출물(파일은 생겼는데 칸이 빔)은 이 칸이 못 봄 — 커밋 시각만 봄"], limit=len(out) or 1)


def watch_items(it, st, found, lost):
    ev = ["schedwatch"]
    if st["status"] != "ok":
        why = {"skipped": "건너뜀", "unreadable": "못 읽음"}.get(st["status"], st["status"])
        it.add("unverified", "watch", f"예약 감시 결과 없음({why}) — 예약 누락·지연은 모름", ev)
        return
    for repo in lost:
        it.add("unverified", "watch", f"{repo} 를 못 읽음 — 그 업무는 판정 못 함", ev)
    if not found:
        if lost:
            it.add("unverified", "watch", "못 읽은 저장소가 있어 '이상 0건'을 말할 수 없음 (읽은 업무만 이상 없음)", ev)
        else:
            it.add("fact", "watch", "예약 감시: 읽은 업무 전체에서 이상 0건 (판정 창은 schedwatch 기준)", ev)
        return
    import schedwatch
    ids = []
    for f in found[:MAX_LIST]:
        when = f["slot"].astimezone(KST).strftime("%m-%d %H:%M") + " 회차" if f.get("slot") else "업무 전체"
        st_txt = "·".join(schedwatch.LABEL.get(s, str(s)) for s in f.get("states", [])) or "상태 없음"
        ids.append(it.add("fact", "watch", f"{f.get('name', f.get('task'))} · {when} · {st_txt}", ev))
    if len(found) > MAX_LIST:
        it.add("fact", "watch", f"그 밖에 {len(found) - MAX_LIST}건 더 있음 (schedwatch.py --all)", ev)
    bad = [f for f in found if set(f.get("states", [])) - {"LATE"}]
    if bad:
        it.add("recommendation", "watch", f"지연 말고 이상 {len(bad)}건: 원인을 보고 재실행 여부는 사람이 결정 (자동 복구 확대 X)", basis=ids)


def freeze_items(it, fz_st, fz, now, hash_now):
    ev = ["a2_freeze.json"]
    if fz_st["status"] != "ok":
        it.add("unverified", "freeze", f"A2 고정 정보를 못 읽음({fz_st['status']})", ev)
        return
    if not isinstance(fz, dict) or not isinstance(fz.get("active"), bool):
        it.add("unverified", "freeze", "A2 고정 정보 모양이 달라 읽지 못함 (active 가 true/false 아님) — 동결 상태는 모름", ev)
        return
    if not fz["active"]:
        it.add("fact", "freeze", "A2 고정 꺼짐 (active=false)", ev)
        return
    f = it.add("fact", "freeze", f"A2 그림자 기준선 고정 중: 시도 {fz.get('attempt', '번호 없음')}, 시작 {fz.get('attempt_start', '시각 없음')}", ev)
    if hash_now is None:
        it.add("unverified", "freeze", "고정 파일 해시를 계산하지 못함 — 동결 위반 여부는 모름", ev)
    elif not isinstance(fz.get("det_hash"), str) or not fz.get("det_hash"):
        it.add("unverified", "freeze", "기록된 고정 해시가 없음 — 위반 여부는 모름", ev)
    elif hash_now == fz.get("det_hash"):
        it.add("fact", "freeze", "고정 파일 해시가 기록값과 같음", ev + ["discover.det_hash"])
    else:
        a = it.add("fact", "freeze", "고정 파일 해시가 기록값과 다름 — 동결 위반", ev + ["discover.det_hash"])
        it.add("recommendation", "freeze", "고정 파일 변경을 되돌릴 것 (A2 1차 FAIL 과 같은 실수 방지). 되돌리기 PR 만 허용", basis=[a])


def cost_items(it, st, usage, now):
    ev = _usage_ev(st)
    if st["status"] != "ok" or not isinstance(usage, list) or not usage or not isinstance(usage[0], dict):
        it.add("unverified", "cost", f"GitHub Actions 사용량 자료를 못 읽음 또는 모양 이상({st['status']}) — 무료 한도 잔량은 모름", ev)
        return
    u = usage[0]
    repos = [r for r in (u.get("by_repo") or []) if isinstance(r, dict)]
    times = [_parse(str(r.get("measured_kst", "")).replace(" ", "T") + ":00") for r in repos]
    times = [t.replace(tzinfo=KST) if t else None for t in times]
    oldest = min((t for t in times if t), default=None) if times and all(times) else None
    future = any(t and t > now + timedelta(minutes=5) for t in times)
    if oldest is None or future or now - oldest > timedelta(hours=USAGE_STALE_H):
        when = (f"가장 오래된 측정 {oldest.strftime('%Y-%m-%d %H:%M KST')}" if oldest else "측정 시각이 없거나 읽히지 않는 저장소 있음") + (", 미래 시각 있음" if future else "")
        why = f" · {USAGE_SNAPSHOT_WHY}, 실시간 측정 {st.get('live_status', 'skipped')}" if st.get("source") == "snapshot" else ""
        a = it.add("unverified", "cost", f"Actions 사용량 자료가 낡았거나 믿기 어려움({when}{why}) — 지금 한도 상태는 모름", ev)
        it.add("recommendation", "cost", "비공개 저장소 Actions 는 계속 금지하고, 네트워크를 켠 채 brief 를 다시 돌리거나 `python dashboard/usage.py` 로 새로 재서 확인 (공개 저장소 시험만 사용)", basis=[a])
        return
    if u.get("month") != now.astimezone(KST).strftime("%Y-%m"):
        it.add("unverified", "cost", f"Actions 사용량 자료의 달({u.get('month')})이 이번 달이 아님 — 이번 달 한도는 모름", ev)
        return
    src = "실시간 측정" if st.get("source") == "live" else "스냅샷"
    f = it.add("fact", "cost", f"Actions {u.get('month')} 사용 {u.get('used')}/{u.get('included')}분 ({u.get('state')}, {src}, 가장 오래된 측정 {oldest.strftime('%m-%d %H:%M')} KST)", ev)
    lost = [str(x) for x in (u.get("unreadable") or []) if x]
    if lost:
        it.add("unverified", "cost", f"Actions 사용량: 못 읽은 저장소 {len(lost)}곳({', '.join(lost[:5])}) — 그 저장소 사용분은 합계에 없음", ev)
    if u.get("state") in ("초과", "경고"):
        it.add("recommendation", "cost", "비공개 저장소 Actions 실행 금지 유지, 추가 과금 여부는 사용자가 확인", basis=[f])


def table_items(it, st, tb, now):
    ev = ["freezes.json"]
    if st["status"] != "ok":
        it.add("unverified", "freeze", f"동결 통합표(registry/freezes.json)를 못 읽음({st['status']}) — 동결 5곳은 각 원본에서 따로 확인해야 함", ev)
        return
    items = tb.get("items") if isinstance(tb, dict) else None
    if not isinstance(items, list):
        it.add("unverified", "freeze", "동결 통합표 모양이 달라 읽지 못함", ev)
        return
    raw = len(items)
    items = [x for x in items if isinstance(x, dict)]
    it.add("fact", "freeze", f"동결 통합표 {len(items)}곳 (기록 {tb.get('updated', '날짜 없음')})", ev)
    if raw != len(items):
        it.add("unverified", "freeze", f"동결 통합표에 모양이 이상한 항목 {raw - len(items)}개 — 읽지 못함", ev)
    unchecked = [x.get("id") for x in items if x.get("verified_by") != "checked"]
    if unchecked:
        it.add("unverified", "freeze", f"원본과 직접 대조하지 않은 동결: {', '.join(map(str, unchecked[:MAX_LIST]))}", ev)
    for x in items:
        u = _parse(x["until"][:10] + "T00:00:00") if isinstance(x.get("until"), str) and x.get("until") else None
        if u and now <= u <= now + timedelta(days=FREEZE_SOON_D):
            a = it.add("fact", "freeze", f"동결 해제 예정이 {FREEZE_SOON_D}일 안: {x.get('name') or x.get('id') or '이름 없음'} ({x.get('until')})", ev)
            it.add("recommendation", "freeze", "해제 조건을 원본에서 확인 (날짜가 돼도 자동 해제 X)", basis=[a])


def _guard(it, area, name, fn, *args):
    """칸 하나가 예상 못 한 모양에 걸려도 브리핑 전체가 죽지 않게: 그 칸은 '모름'으로 남기고, 그 칸이 반쯤 쓴 항목은 지운다."""
    n = len(it.rows)
    try:
        fn(*args)
    except Exception as e:  # noqa: BLE001
        del it.rows[n:]
        it.add("unverified", area, f"{name} 자료 모양이 예상과 달라 처리하지 못함({type(e).__name__}) — 그 칸은 모름", [area])


# --- 칸(panels): 결정·프로젝트·완료·비용·위험. 항목 목록(items)과 달리 화면 칸 하나에 쓰는 구조 자료 ---
PANELS = ("decisions", "projects", "done", "cost", "risk", "units", "now", "orders", "progress", "blocked", "next", "verify", "freshness", "metrics", "stall")
PANEL_ROWS = 5
RISK_GRADES = ("상", "중", "하")
RISK_STATES = ("PROTECTED", "NOT_VERIFIED", "PARTIAL", "UNPROTECTED", "NOT_APPLICABLE")


def _panel(rows, source, asof, unknown=None, why="", limit=None):
    """상태: ok(근거 있는 줄이 있음) · empty(읽었고 0건) · UNKNOWN(못 읽음·근거 없음). 근거 없는 줄은 칸에 넣지 않는다."""
    rows = [r for r in rows if isinstance(r.get("evidence"), list) and r["evidence"]]
    return {"status": "ok" if rows else "empty", "asof": asof, "source": source, "rows": rows[:limit or PANEL_ROWS],
            "total": len(rows), "unknown": list(unknown or []), "why": why}


def _unknown(source, why, unknown=None):
    return {"status": "UNKNOWN", "asof": None, "source": source, "rows": [], "total": 0, "unknown": list(unknown or []), "why": why}


def _s(v):
    return v if isinstance(v, str) else "?"


def panel_decisions(st, rows, now):
    if st["status"] != "ok":
        return _unknown(["ledger"], f"기록판을 읽지 못함({st['status']})", ["승인 대기", "사용자 결정"])
    if not st.get("chain_ok"):
        return _unknown(["ledger"], "기록판 사슬이 깨져 믿을 수 없음", ["승인 대기", "사용자 결정"])
    srt, wait = pending_approvals(rows, now)
    out = [{"kind": "pending", "text": f"{r['kind']} {r.get('ref')}" + (f" → {r['target']}" if r.get("target") else ""),
            "at": r.get("at"), "evidence": [f"ledger#{r.get('seq')}"]} for r in wait if isinstance(r.get("seq"), int)]
    uses = _uses(srt)
    human = [r for r in srt if qualified_human(r, uses) and isinstance(r.get("seq"), int)]
    import ledger
    out += [{"kind": "decided", "text": f"{r.get('ref')} → {r.get('label')} ({r.get('target')}) · 근거 {ledger.assurance_of(r)}", "at": r.get("at"),
             "assurance": ledger.assurance_of(r), "evidence": [f"ledger#{r['seq']}"]} for r in human[-DECISIONS_SHOWN:]]
    return _panel(out, ["ledger"], st["asof"], ["기록판에 안 들어온 채팅 승인·지시"], "")


def panel_done(st, rows, now):
    if st["status"] != "ok" or not st.get("chain_ok"):
        return _unknown(["ledger"], "기록판을 읽지 못했거나 사슬이 깨짐", ["완료 업무"])
    srt, _ = pending_approvals(rows, now)
    done = [r for r in srt if r.get("state") == "COMPLETED" and r.get("kind") in ("지시", "실행") and isinstance(r.get("seq"), int)]
    out = [{"text": f"{_s(r.get('ref'))} · {_s(r.get('label'))}", "at": _s(r.get("at")),
            "evidence": [f"ledger#{r['seq']}"] + ([r["evidence"]] if isinstance(r.get("evidence"), str) and r["evidence"].startswith("https://") else [])}
           for r in done[::-1]]
    return _panel(out, ["ledger"], st["asof"], ["기록판 밖에서 끝난 일(PR 머지 등)"])


def panel_projects(st, stg):
    if st["status"] != "ok" or not isinstance(stg, dict) or not isinstance(stg.get("stages"), list):
        return _unknown(["stages.json"], f"단계 표를 못 읽음({st['status']})", ["프로젝트(부서)별 진행"])
    stages = [x for x in stg["stages"] if isinstance(x, dict)]
    counts = {}
    for x in stages:
        counts[x.get("state")] = counts.get(x.get("state"), 0) + 1
    out = [{"kind": "summary", "text": "본사 단계 " + " · ".join(f"{k} {v}" for k, v in sorted(counts.items(), key=lambda kv: str(kv[0]))),
            "evidence": ["stages.json"]}]
    for x in stages:
        if x.get("state") == "active":
            ev = [e for e in x["evidence"] if isinstance(e, str) and e.strip()] if isinstance(x.get("evidence"), list) else []
            out.append({"kind": "active", "text": f"{x.get('id') if isinstance(x.get('id'), (str, int)) else '번호 없음'} {x.get('name') if isinstance(x.get('name'), str) else '이름 없음'} — 진행 중" + (" (합성 시험 단계)" if x.get("synthetic") else ""),
                        "evidence": ["stages.json"] + ev})
    return _panel(out, ["stages.json"], st["asof"], ["하위 사업(PTA·증권사 등) 진행률은 각 로드맵 원본에서 따로 읽어야 함"])


def panel_cost(st, usage, now):
    """실제 지출 원장이 이 저장소에 없다 → AI API·구독 지출은 UNKNOWN 으로 명시하고, 아는 것(Actions 분)만 근거와 함께."""
    unknown = ["AI API 지출", "구독 사용량", "OCI 청구"]
    if st["status"] != "ok" or not isinstance(usage, list) or not usage or not isinstance(usage[0], dict):
        return _unknown(["actions_usage.json"], f"Actions 사용량을 못 읽음({st['status']})", ["GitHub Actions"] + unknown)
    u = usage[0]
    repos = [r for r in (u.get("by_repo") or []) if isinstance(r, dict)]
    times = [_parse(str(r.get("measured_kst", "")).replace(" ", "T") + ":00") for r in repos]
    times = [t.replace(tzinfo=KST) if t else None for t in times]
    if not times or not all(times) or max(times) > now + timedelta(minutes=5) or now - min(times) > timedelta(hours=USAGE_STALE_H) \
            or u.get("month") != now.astimezone(KST).strftime("%Y-%m"):
        why = f" ({USAGE_SNAPSHOT_WHY})" if st.get("source") == "snapshot" else ""
        return _unknown(_usage_ev(st), "Actions 사용량이 낡았거나 이번 달 것이 아니거나 시각을 믿을 수 없음" + why, ["GitHub Actions"] + unknown)
    ev = _usage_ev(st)
    src = "실시간 측정" if st.get("source") == "live" else "스냅샷"
    row = {"text": f"Actions {u.get('month')} {u.get('used')}/{u.get('included')}분 ({u.get('state')}, {src})", "evidence": ev}
    return _panel([row], ev, st["asof"], unknown)


def read_risk_counts(path):
    """위험 장부는 비공개: 상태·등급 칸만 세고 위험 이름·내용은 읽어도 내보내지 않는다. → (입력 상태, 집계 또는 None)"""
    path = Path(path)
    if not path.exists():
        return {"name": "risk_register", "status": "missing", "asof": None}, None
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        return {"name": "risk_register", "status": "unreadable", "asof": None, "error": type(e).__name__}, None
    states, grades, total, hi_open, skipped = {}, {}, 0, 0, 0
    col_state = col_grade = None
    for line in text.splitlines():
        if not line.startswith("|"):
            col_state = col_grade = None  # 표가 끝나면 열 위치를 버림 (다른 표가 물려받지 않게)
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if "등급" in cells and any(c.startswith("상태") for c in cells):
            col_grade = cells.index("등급")
            col_state = next(i for i, c in enumerate(cells) if c.startswith("상태"))
            ncols = len(cells)
            continue
        if col_state is None or set("".join(cells)) <= set("-: "):
            continue
        word = cells[col_state].replace("*", "").split()[0] if len(cells) > col_state and cells[col_state].strip() else ""
        if len(cells) != ncols or word not in RISK_STATES:
            skipped += 1  # 못 읽은 행은 조용히 빼지 않고 센다
            continue
        grade = cells[col_grade].replace("*", "").strip()
        grade = grade if grade in RISK_GRADES else "기타"  # 등급은 허용된 낱말만 내보냄 (자유 문구 유출 방지)
        total += 1
        states[word] = states.get(word, 0) + 1
        grades[grade] = grades.get(grade, 0) + 1
        if grade == "상" and word not in ("PROTECTED", "NOT_APPLICABLE"):
            hi_open += 1
    if not total:
        return {"name": "risk_register", "status": "unreadable", "asof": None, "error": "no_rows"}, None
    mt = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
    return {"name": "risk_register", "status": "ok", "asof": _iso(mt)}, {"total": total, "states": states, "grades": grades,
                                                                     "high_not_protected": hi_open, "skipped_rows": skipped}


def panel_risk(st, counts, now):
    if st["status"] != "ok" or not counts:
        return _unknown(["risk_register"], f"위험 장부를 읽지 못함({st['status']}) — 건수·상태 모름", ["위험 건수", "방어 상태"])
    order = [x for x in RISK_STATES if x in counts["states"]]
    asof = st.get("asof") or _iso(now)
    age = (now - _parse(asof)).days if _parse(asof) else None
    row = {"text": f"위험 {counts['total']}건: " + " · ".join(f"{x} {counts['states'][x]}" for x in order)
                   + f" — 등급 상이면서 보호 안 된 것 {counts['high_not_protected']}건"
                   + (f" · 못 읽은 행 {counts['skipped_rows']}개(건수에서 빠짐)" if counts.get("skipped_rows") else "")
                   + (f" · 장부 파일 {age}일 전 수정" if age and age >= 1 else ""), "evidence": ["risk_register"], "counts": counts}
    unk = ["위험 이름·내용(비공개 장부에만)"] + ([f"못 읽은 위험 행 {counts['skipped_rows']}개"] if counts.get("skipped_rows") else [])
    return _panel([row], ["risk_register"], asof, unk)


# --- 칸 확장 (P1 12-10): 부서 상태·현재 업무·지시·진행률·차단·다음 예정·검증·자료 시각. 설계·완료 조건 docs/BRIEFING_EXPANSION.md ---
ORDER_TEXT_MAX = 60   # 지시 글은 보관함(비공개) brief.json 에만 가고, 그래도 앞 60자만
ORDER_STALE_MIN = 30  # orders.py 의 '처리 중 30분 넘으면 죽은 회차'와 같게
FRESH_LIMIT_H = {"ledger": LEDGER_STALE_H, "actions_usage": USAGE_STALE_H, "roadmap": 168, "risk_register": 168}
NO_CHAT = "채팅 스레드에서 지금 하는 작업(저장소에 기록 안 남음)"


def _one(v, n=ORDER_TEXT_MAX):
    return " ".join(str(v or "").split())[:n]


def roadmap_updated(path):
    """roadmap.md 머리의 '마지막 갱신: **YYYY-MM-DD HH:MM KST**' 줄 → UTC 시각 또는 None. 파일 수정 시각(체크아웃 시각)은 자료 시각이 아니라 쓰지 않는다."""
    import re
    try:
        m = re.search(r"마지막 갱신:\s*\*\*(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}) KST\*\*", Path(path).read_text(encoding="utf-8")[:3000])
        return datetime.strptime(f"{m.group(1)}T{m.group(2)}", "%Y-%m-%dT%H:%M").replace(tzinfo=KST).astimezone(timezone.utc) if m else None
    except (OSError, ValueError):
        return None


def read_orders(path, now):
    import orders
    path = Path(path)
    if not path.exists():
        return {"name": "orders", "status": "missing", "asof": None}, None
    try:
        return {"name": "orders", "status": "ok", "asof": _iso(now)}, orders.current(path)
    except Exception as e:  # noqa: BLE001
        return {"name": "orders", "status": "unreadable", "asof": None, "error": type(e).__name__}, None


def read_units(path, now):
    import registry
    try:
        reg = registry.load(path) if path else registry.load()
        return {"name": "units", "status": "ok", "asof": _iso(now)}, reg
    except Exception as e:  # noqa: BLE001
        return {"name": "units", "status": "unreadable", "asof": None, "error": type(e).__name__}, None


def read_roadmap(path, now):
    import roadmap
    path = Path(path)
    if not path.exists():
        return {"name": "roadmap", "status": "missing", "asof": None}, None
    try:
        return {"name": "roadmap", "status": "ok", "asof": _iso(now)}, roadmap.parse(path.read_text(encoding="utf-8").replace("`", ""))
    except Exception as e:  # noqa: BLE001
        return {"name": "roadmap", "status": "unreadable", "asof": None, "error": type(e).__name__}, None


def panel_units(st, reg):
    if st["status"] != "ok" or not reg:
        return _unknown(["registry/units.yaml"], f"조직 명부를 못 읽음({st['status']})", ["부서·프로젝트 상태"])
    import registry
    us = [u for u in registry.units(reg) if isinstance(u, dict) and u.get("id")]
    cnt = {}
    for u in us:
        cnt[u.get("status")] = cnt.get(u.get("status"), 0) + 1
    rows = [{"kind": "summary", "text": f"명부 {len(us)}곳: " + " · ".join(f"{k} {v}" for k, v in sorted(cnt.items(), key=lambda kv: str(kv[0]))), "evidence": ["registry/units.yaml"]}]
    for u in us:
        rows.append({"kind": "unit", "id": u["id"], "status": u.get("status"), "text": f"{_s(u.get('name'))} ({u['id']}) — {_s(u.get('status'))}"
                     + (f" · 상위 {u['parent']}" if u.get("parent") else ""), "evidence": [f"registry/units.yaml#{u['id']}"]})
    return _panel(rows, ["registry/units.yaml"], st["asof"], ["부서별 실제 가동 여부(명부 status 는 운영 상태 선언일 뿐 실행 증거가 아님)"], limit=len(rows))


def _stale_open(o, now):
    """처리 중인데 30분 넘었거나, 시각을 못 읽거나 미래면(믿을 수 없음) 의심으로 본다."""
    if o.get("status") != "처리 중":
        return False
    t = _parse(o.get("updated") or o.get("at"))
    return (not t) or t > now + timedelta(minutes=5) or now - t > timedelta(minutes=ORDER_STALE_MIN)


def panel_orders(st, ords, now):
    if st["status"] != "ok" or ords is None:
        return _unknown(["orders.jsonl"], f"지시 기록을 못 읽음({st['status']})", ["사용자 지시와 처리 상태"])
    import orders
    vis = sorted(orders.visible(ords, now), key=lambda o: o["status"] not in orders.OPEN)
    rows = [{"kind": "order", "id": o["id"], "status": o["status"], "at": o.get("at"), "updated": o.get("updated"),
             "text": f"[{o['status']}] {_one(o.get('text')) or '(글 없음)'}" + (" — 30분 넘게 처리 중, 죽은 회차 의심(시각 이상 포함)" if _stale_open(o, now) else ""),
             "evidence": [f"orders.jsonl#{o['id']}"]} for o in vis]
    open_n = sum(1 for o in ords if o["status"] in orders.OPEN)
    rows.insert(0, {"kind": "summary", "text": f"지시 {len(ords)}건 중 대기·처리 중 {open_n}건 (끝난 지시는 24시간만 화면에 둠)", "evidence": ["orders.jsonl"]})
    return _panel(rows, ["orders.jsonl"], st["asof"], ["기록판·보관함에 안 들어온 채팅 지시"], limit=8)


def panel_now(ost, ords, lst, lrows, now):
    rows, unk = [], [NO_CHAT]
    if ost["status"] == "ok" and ords is not None:
        for o in ords:
            if o["status"] == "처리 중":
                rows.append({"kind": "order", "text": f"지시 처리 중: {_one(o.get('text')) or '(글 없음)'} (시작 {o.get('updated')})" + (" — 30분 넘음, 죽은 회차 의심" if _stale_open(o, now) else ""),
                             "evidence": [f"orders.jsonl#{o['id']}"]})
    else:
        unk.append(f"지시 기록 못 읽음({ost['status']})")
    if lst["status"] == "ok" and lst.get("chain_ok"):
        import ledger
        for o in lst.get("open_runs", []):
            rows.append({"kind": "run", "text": f"실행 {o.get('task')} 시도 {o.get('attempt')} — {o.get('at')} 부터 RUNNING" + (f", {ledger.ORPHAN_H}시간 넘음(고아 의심)" if o.get("orphan") else ""),
                         "evidence": [f"ledger#{o.get('seq')}"]})
    else:
        unk.append(f"기록판 못 읽음({lst['status']}) — 실행 중 여부 모름")
    if not rows and len(unk) > 1:
        return _unknown(["orders.jsonl", "ledger"], "입력 일부를 못 읽어 '없음'을 확인할 수 없음", unk)
    return _panel(rows, ["orders.jsonl", "ledger"], ost.get("asof") or lst.get("asof"), unk)


def panel_progress(st, reg, rst, rm, now, rpath):
    if st["status"] != "ok" or not reg or rst["status"] != "ok" or rm is None:
        return _unknown(["roadmap.md", "registry/units.yaml"], f"로드맵 또는 명부를 못 읽음(명부 {st['status']}·로드맵 {rst['status']})", ["프로젝트별 진행률"])
    import registry
    byname = {p["name"]: p for p in rm}
    rows, unk, seen = [], [], set()
    for u in registry.units(reg):
        sec = registry.section(reg, u["id"]) if isinstance(u, dict) and u.get("id") else None
        if not sec:
            unk.append(f"{_s(u.get('name'))}({u.get('id')}): 로드맵 칸 지정 없음 — 진행률 UNKNOWN")
            continue
        if sec in seen:
            continue
        seen.add(sec)
        p = byname.get(sec)
        if not p and u.get("status") == "archived":  # 종료(보관) 프로젝트: 활성 목록에서 빠짐 — '모름'이 아니라 '종료'. 기록은 roadmap.md 에 그대로 있음
            rows.append({"kind": "progress", "project": sec, "pct": None, "closed": True, "text": f"{sec} — 종료(보관), 진행률 계산에서 제외 (기록은 roadmap.md 에 보존)", "evidence": ["registry/units.yaml", f"roadmap.md#{sec}"]})
            continue
        if not p or not p["total"]:
            rows.append({"kind": "progress", "project": sec, "pct": None, "text": f"{sec} — 진행률 UNKNOWN (로드맵에 체크 항목 없음)", "evidence": ["registry/units.yaml"]})
            unk.append(f"{sec} 진행률(근거 항목 없음)")
            continue
        cur = next((ph for ph in p["phases"] if ph.get("current")), None)
        ph_ = [ph for ph in p["phases"] if ph["total"]]
        avg = round(sum(ph["pct"] for ph in ph_) / len(ph_)) if ph_ else None  # 항목 없는 단계는 평균에서 뺀다
        flat = round(p["done"] / p["total"] * 100)
        nxt = next(iter((cur["now_items"] + cur["remaining"]) if cur else []), "")
        step = (f" · 현재 단계 {cur['order']} {cur['name']} ({cur['done']}/{cur['total']})" if cur else "") + (f" · 다음 {_one(nxt)}" if nxt else "") + (f" · 다음 고비 {_one(p['milestone'])}" if p.get("milestone") else "")
        rows.append({"kind": "progress", "project": sec, "pct": avg, "flat_pct": flat, "done": p["done"], "total": p["total"],
                     "basis": f"roadmap.md '## {sec}' 체크 {p['done']}/{p['total']} = 전체 {flat}%, 항목 있는 단계 {len(ph_)}개의 단계별 % 평균 {avg}% — 항목 수 비율, 작업량·기간 비율 아님",
                     "text": f"{sec} — 체크리스트 완료율 {flat}% ({p['done']}/{p['total']}) · 단계 평균 {avg if avg is not None else 'UNKNOWN'}% (작업량·완성도 아님){step}", "evidence": [f"roadmap.md#{sec}"]})
    t = roadmap_updated(rpath)
    if not t:
        unk.append("roadmap.md 마지막 갱신 시각(머리 줄을 못 읽음)")
    return _panel(rows, ["roadmap.md", "registry/units.yaml"], _iso(t) if t else None, unk + ["항목이 적을수록 한 항목의 비중이 커짐 — 퍼센트를 일정 예측으로 읽지 말 것"], limit=len(rows) or 1)


def panel_blocked(lst, lrows, now, ost, ords, gst, stg):
    rows, unk = [], []
    if lst["status"] == "ok" and lst.get("chain_ok"):
        _, wait = pending_approvals(lrows or [], now)
        for r in wait:
            if isinstance(r.get("seq"), int):
                rows.append({"kind": "approval", "text": f"승인 대기: {r.get('kind')} {r.get('ref')}" + (f" → {r['target']}" if r.get("target") else "") + f" — 이유: 사용자 결정 전({r.get('state')})", "evidence": [f"ledger#{r['seq']}"]})
    else:
        unk.append(f"기록판 승인 대기(못 읽음: {lst['status']})")
    if ost["status"] == "ok" and ords is not None:
        import orders as _o
        for o in _o.visible(ords, now):
            if o["status"] in ("승인 필요", "막힘"):
                rows.append({"kind": "order", "text": f"지시 {o['status']}: {_one(o.get('text')) or '(글 없음)'} — {_one(o.get('answer'), 100) or '이유 기록 없음'}", "evidence": [f"orders.jsonl#{o['id']}"]})
    else:
        unk.append(f"지시 기록(못 읽음: {ost['status']})")
    if gst["status"] == "ok" and isinstance(stg, dict) and isinstance(stg.get("gates"), list):
        for g in stg["gates"]:
            if isinstance(g, dict) and g.get("status") == "open" and g.get("kind") in ("blocker", "approval") and isinstance(g.get("id"), str):
                need = g.get("required_for")
                rows.append({"kind": g["kind"], "text": f"{'승인 필요' if g['kind'] == 'approval' else '차단 조건'} {g['id']}: {_one(g.get('title'), 90)}" + (f" — 막는 대상 {', '.join(map(str, need))}" if isinstance(need, list) and need else ""),
                             "evidence": [f"stages.json#{g['id']}"]})
    else:
        unk.append(f"운영 관문 표(못 읽음: {gst['status']})")
    if not rows and unk:
        return _unknown(["ledger", "orders.jsonl", "stages.json"], "입력 일부를 못 읽어 '없음'을 확인할 수 없음", unk)
    return _panel(rows, ["ledger", "orders.jsonl", "stages.json"], now and _iso(now), unk + ["기록판에 안 들어온 채팅 승인 대기"], limit=10)


def _cron_set(f, lo, hi):
    out = set()
    for part in f.split(","):
        if part == "*":
            out |= set(range(lo, hi + 1))
        elif "-" in part:
            a, b = part.split("-")
            out |= set(range(int(a), int(b) + 1))
        else:
            out.add(int(part))
    return out


def next_cron(cron, now):
    """UTC cron(분 시 일 월 요일, 요일 0=일) 다음 시각. 일·월은 '*' 만 지원(schedules.json 이 그렇게만 씀) — 다르면 ValueError."""
    m, h, dom, mon, dow = cron.split()
    if dom != "*" or mon != "*":
        raise ValueError("cron 일·월 칸은 * 만 지원")
    ms, hs, ds = _cron_set(m, 0, 59), _cron_set(h, 0, 23), {d % 7 for d in _cron_set(dow, 0, 7)}
    t = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
    for _ in range(8 * 24 * 60):
        if t.minute in ms and t.hour in hs and (t.isoweekday() % 7) in ds:
            return t
        t += timedelta(minutes=1)
    raise ValueError("8일 안에 다음 회차 없음")


def panel_next(sst, sch, fst, fz, now):
    if sst["status"] != "ok" or not isinstance(sch, dict) or not isinstance(sch.get("tasks"), list):
        return _unknown(["schedules.json"], f"예약 표를 못 읽음({sst['status']})", ["다음 실행 예정"])
    rows, unk = [], []
    for t in sch["tasks"]:
        if not isinstance(t, dict) or not t.get("id"):
            continue
        if not t.get("cron"):
            unk.append(f"{t['id']}: 회차(cron) 없는 감시 — 예정 시각 없음")
            continue
        try:
            n = next_cron(t["cron"], now)
        except (ValueError, TypeError) as e:
            unk.append(f"{t['id']}: 다음 회차 계산 못 함({_one(e, 40)})")
            continue
        rows.append((n, {"kind": "schedule", "at": _iso(n), "text": f"{_s(t.get('name'))} — {n.astimezone(KST).strftime('%m-%d %H:%M KST')} 예정 (cron {t['cron']} UTC, {int((n - now).total_seconds() // 60)}분 뒤)",
                         "evidence": [f"schedules.json#{t['id']}"]}))
    out = [r for _, r in sorted(rows, key=lambda x: x[0])]
    if fst["status"] == "ok" and isinstance(fz, dict):
        for it_ in fz.get("items", []):
            if isinstance(it_, dict) and it_.get("id") == "a2-baseline" and it_.get("until") and str(it_["until"]) >= now.astimezone(KST).strftime("%Y-%m-%d"):
                out.append({"kind": "date", "text": f"A2 판정: 이르면 {it_['until']} (조건: {_one(it_.get('release_condition'), 80)})", "evidence": ["freezes.json#a2-baseline"]})
    else:
        unk.append("동결표를 못 읽어 A2 판정 예정일 모름")
    return _panel(out, ["schedules.json", "freezes.json"], sst["asof"], unk + ["예정 시각은 cron 기준 — GitHub 예약은 96·110분 늦게 시작한 실측이 있어 실제 시작 보장 아님", "사용자 승인을 기다리는 작업의 시작일은 정해진 게 없음"], limit=len(out) or 1)


def panel_verify(gst, stg):
    if gst["status"] != "ok" or not isinstance(stg, dict) or not isinstance(stg.get("gates"), list) or not isinstance(stg.get("stages"), list):
        return _unknown(["stages.json"], f"단계·관문 표를 못 읽음({gst['status']})", ["검증 결과"])
    lv = {}
    for g in stg["gates"]:
        for e in (g.get("evidence") or []) if isinstance(g, dict) else []:
            if isinstance(e, dict):
                k = (str(e.get("level")), str(e.get("result")))
                lv[k] = lv.get(k, 0) + 1
    real = sum(v for (l, r), v in lv.items() if l == "real" and r == "PASS")
    other = sum(v for (l, r), v in lv.items() if l not in ("synthetic",) and not (l == "real" and r == "PASS"))
    syn = sum(v for (l, r), v in lv.items() if l == "synthetic" and r == "PASS")
    synfail = sum(v for (l, r), v in lv.items() if l == "synthetic" and r != "PASS")
    og = [g for g in stg["gates"] if isinstance(g, dict) and g.get("status") == "open"]
    rows = [{"kind": "summary", "text": f"관문 근거: 합성 PASS {syn}건 · 합성 PASS 아님 {synfail}건 · 실제 운영 PASS {real}건 · 그 밖의 근거(승인 기록 등) {other}건 (합성 시험 통과는 실제 운영 검증이 아님)", "evidence": ["stages.json"]},
            {"kind": "summary", "text": f"열린 관문 {len(og)}개 / 전체 {len(stg['gates'])}개", "evidence": ["stages.json"]}]
    for x in stg["stages"]:
        if isinstance(x, dict) and x.get("state") == "active" and isinstance(x.get("verify"), dict):
            v = x["verify"]
            rows.append({"kind": "stage", "text": f"{_s(x.get('id'))} {_s(x.get('name'))}: " + (" · ".join(f"{k} {v[k]}" for k in sorted(v)) or "기록 없음") + (" (합성)" if x.get("synthetic") else " (합성 여부 미기재)"), "evidence": [f"stages.json#{x.get('id')}"]})
    return _panel(rows, ["stages.json"], None, ["실제 운영 관측 결과(운영 관측 기록 입력 없음 — 합성과 섞지 않음)", "스레드 독립 검토 결과의 상세"], limit=8)


def panel_freshness(now, inputs, rows_by):
    """입력마다 '자료 안의 마지막 시각'. 읽은 시각(inputs.asof)이 아니라 자료 시각이다. rows_by = {입력: (시각 또는 None, 설명)}."""
    out = []
    for name, (t, why) in rows_by.items():
        if t:
            age = (now - t).total_seconds() / 3600
            lim = FRESH_LIMIT_H.get(name)
            flag = f" — 낡음(기준 {lim}시간)" if lim and age > lim else ""
            out.append({"kind": "fresh", "input": name, "at": _iso(t), "stale": bool(lim and age > lim), "text": f"{name}: 자료 시각 {_iso(t)} ({age:.0f}시간 전){flag}", "evidence": [name]})
        else:
            out.append({"kind": "fresh", "input": name, "at": None, "stale": None, "text": f"{name}: 자료 시각 모름 ({why})", "evidence": [name]})
    return _panel(out, ["inputs"], _iso(now), [], limit=len(out) or 1)


def _date_t(v):
    return _parse(v + "T00:00:00Z") if isinstance(v, str) and len(v) == 10 else None


def fresh_times(now, st, rows, ords, cs, cu, rms, rs, gs, stg, ts, tb, rpath):
    """입력 → (자료 안의 마지막 시각 또는 None, 모르는 이유). 미래 시각은 믿지 않는다."""
    ok = lambda t: t if t and t <= now + timedelta(minutes=5) else None
    out = {}
    lt = ok(max([t for t in (_parse(r.get("at")) for r in (rows or []) if isinstance(r, dict)) if t], default=None)) if st["status"] == "ok" else None
    out["ledger"] = (lt, "기록판 못 읽음 또는 시각 있는 줄 없음")
    ot = ok(max([t for t in (_parse(o.get("updated") or o.get("at")) for o in (ords or [])) if t], default=None)) if os_ok(ords) else None
    out["orders"] = (ot, "지시 기록 못 읽음 또는 시각 없음")
    ut = None
    if cs["status"] == "ok" and isinstance(cu, list) and cu and isinstance(cu[0], dict):
        ts_ = [_parse(str(r.get("measured_kst", "")).replace(" ", "T") + ":00") for r in (cu[0].get("by_repo") or []) if isinstance(r, dict)]
        ts_ = [t.replace(tzinfo=KST) for t in ts_ if t]
        ut = ok(max(ts_, default=None))
    out["actions_usage"] = (ut, "측정 시각을 못 읽음")
    out["roadmap"] = (ok(roadmap_updated(rpath)) if rms["status"] == "ok" else None, "머리의 마지막 갱신 줄을 못 읽음")
    out["stages"] = (ok(_date_t(stg.get("updated"))) if gs["status"] == "ok" and isinstance(stg, dict) else None, "stages.json updated 칸 없음(날짜만 있음)")
    out["freezes"] = (ok(_date_t(tb.get("updated"))) if ts["status"] == "ok" and isinstance(tb, dict) else None, "freezes.json updated 칸 없음(날짜만 있음)")
    out["risk_register"] = (None, "자료 안에 시각이 없음(파일 수정 시각은 체크아웃마다 바뀌어 쓰지 않음)")
    return out


def _levels_text(stg):
    """단계 완료 수준(PLANNED~STABLE) 개수. 합성 완료와 운영 완료를 한 줄에 같이 보이되 합치지 않는다. 칸이 없으면 UNKNOWN."""
    order = list(stg.get("completions") or []) if isinstance(stg, dict) else []
    rows = [x for x in stg.get("stages", []) if isinstance(x, dict)]
    if not order:
        return " · 완료 수준(completion): UNKNOWN"
    cnt = {k: sum(1 for x in rows if x.get("completion") == k) for k in order}
    unset = sum(1 for x in rows if x.get("completion") not in order)
    return " · 완료 수준 " + " ".join(f"{k} {v}" for k, v in cnt.items() if v) + (f" · 미기재 {unset}(UNKNOWN)" if unset else "")


def read_manuals(root=None, ledger=None):
    """매뉴얼 증명 칸 현황 (읽기 전용, 네트워크 없음): prototype/followup/manuals.py 형식 검사 + 약속 장부에서 증명 칸 연결 줄 수.
    못 읽으면 None (칸에 UNKNOWN). 증거 판정(PR 머지·CI)은 gh 가 필요해 여기서 하지 않는다."""
    root = Path(root) if root else HQ
    try:
        sys.path.insert(0, str(root / "prototype" / "followup"))
        try:
            import manuals
        finally:
            sys.path.pop(0)
        reg = manuals.load_registry().get("manuals", [])
        bad = manuals.check_all(root=root)
        broken = sorted({str(b).split(":")[0] for b in bad})
        led = json.loads((Path(ledger) if ledger else root / "prototype" / "followup" / "promises.json").read_text(encoding="utf-8")).get("items", [])
        linked = sum(1 for i in led if isinstance(i, dict) and (i.get("probe") or {}).get("kind") == "manual_proof")
        return {"total": len(reg), "broken": broken, "ledger_total": len(led), "ledger_linked": linked}
    except Exception:  # noqa: BLE001 — 이 칸이 죽어도 브리핑 전체는 낸다
        return None


def panel_metrics(now, pn, stg, gst, ords, ost, lst, lrows, rc, fresh, counts):
    """완성도 지표를 따로 낸다 (12-10 사용자 판정 5절: 6종, 12-22 ⑦ 매뉴얼 증명 칸 추가). 서로 더하거나 평균 내지 않는다.
    체크리스트 완료율은 '항목 수 비율'일 뿐 프로젝트 완성도·작업량이 아니다 → 작업량 기반 진행률은 입력이 없어 UNKNOWN."""
    rows, unk = [], []
    pr = pn.get("progress", {})
    if pr.get("status") == "ok":
        items = [r for r in pr["rows"] if isinstance(r.get("done"), int) and isinstance(r.get("total"), int) and r["total"]]
        none = [r for r in pr["rows"] if r not in items and not r.get("closed")]
        shut = [r["project"] for r in pr["rows"] if r.get("closed")]
        rows.append({"kind": "indicator", "id": "checklist", "value": None, "evidence": ["roadmap.md"],
                     "text": "① 체크리스트 완료율(완성도·작업량 아님): " + " · ".join(f"{r['project']} {r['done']}/{r['total']}" for r in items) + (f" · 항목 없음 {len(none)}곳" if none else "") + (f" · 종료 제외 {', '.join(shut)}" if shut else "")})
    else:
        rows.append({"kind": "indicator", "id": "checklist", "value": None, "evidence": ["roadmap.md"], "text": "① 체크리스트 완료율: UNKNOWN (로드맵 또는 조직 명부를 못 읽음)"})
    if gst["status"] == "ok" and isinstance(stg, dict) and isinstance(stg.get("stages"), list) and isinstance(stg.get("gates"), list):
        sc = {}
        for x in stg["stages"]:
            if isinstance(x, dict):
                sc[x.get("state")] = sc.get(x.get("state"), 0) + 1
        syn_done = sum(1 for x in stg["stages"] if isinstance(x, dict) and x.get("state") == "done" and x.get("synthetic") is True)
        nosyn = sum(1 for x in stg["stages"] if isinstance(x, dict) and x.get("state") == "done" and "synthetic" not in x)
        rows.append({"kind": "indicator", "id": "stage_state", "value": None, "evidence": ["stages.json"],
                     "text": "② 개발 단계 상태: " + " · ".join(f"{k} {v}" for k, v in sorted(sc.items(), key=lambda kv: str(kv[0]))) + f" (done 중 합성 단계 {syn_done}" + (f" · 합성 여부 미기재 {nosyn}" if nosyn else "") + ")" + _levels_text(stg)})
        gates = [g for g in stg["gates"] if isinstance(g, dict)]
        bad_ev = sum(1 for g in gates if not isinstance(g.get("evidence", []), list) or any(not isinstance(e, dict) for e in g.get("evidence", [])))
        ev = lambda g: [e for e in (g.get("evidence") or []) if isinstance(e, dict)] if isinstance(g.get("evidence", []), list) else []
        # real PASS 가 있고 같은 관문에 real FAIL·NOT_RUN 기록이 남아 있지 않은 것만. 결과 지문·SHA 판정(gates.py)은 안 거친 '기록 형식 기준' 이다.
        real_g = sum(1 for g in gates if any(e.get("level") == "real" and e.get("result") == "PASS" for e in ev(g))
                     and not any(e.get("level") == "real" and e.get("result") != "PASS" for e in ev(g)))
        syn_g = sum(1 for g in gates if any(e.get("level") == "synthetic" and e.get("result") == "PASS" for e in ev(g)))
        if not gates or bad_ev:
            rows.append({"kind": "indicator", "id": "real_verified", "value": None, "evidence": ["stages.json"],
                         "text": "③ 실제 운영 검증률: UNKNOWN (" + ("관문 0개" if not gates else f"근거 모양을 못 읽은 관문 {bad_ev}개") + ")"})
        else:
            rows.append({"kind": "indicator", "id": "real_verified", "value": [real_g, len(gates)], "evidence": ["stages.json"],
                         "text": f"③ 실제 운영 검증률(기록 형식 기준, 지문·SHA 판정 gates.py 미적용): 관문 {real_g}/{len(gates)}개에 실제 PASS 기록 (합성 PASS 관문 {syn_g}개는 포함 안 함)"})
        blk = sum(1 for g in gates if g.get("status") == "open" and g.get("kind") == "blocker")
        vopen = sum(1 for g in gates if g.get("status") == "open" and g.get("kind") == "verify")
        apv = sum(1 for g in gates if g.get("status") == "open" and g.get("kind") == "approval")
    else:
        rows.append({"kind": "indicator", "id": "stage_state", "value": None, "evidence": ["stages.json"], "text": "② 개발 단계 상태: UNKNOWN (단계 표 못 읽음)"})
        rows.append({"kind": "indicator", "id": "real_verified", "value": None, "evidence": ["stages.json"], "text": "③ 실제 운영 검증률: UNKNOWN (관문 표 못 읽음)"})
        blk = apv = vopen = None
    unv = counts.get("unverified")
    risk = (rc or {}).get("states", {})
    rows.append({"kind": "indicator", "id": "blocked_unverified", "value": None, "evidence": ["stages.json", "risk_register", "brief.items"],
                 "text": "④ 차단·미검증: 열린 차단 관문 " + (f"{blk}개 · 열린 검증 관문 {vopen}개" if blk is not None else "UNKNOWN") + f" · 브리핑 미검증 항목 {unv}개 · 위험 장부 NOT_VERIFIED "
                         + (f"{risk.get('NOT_VERIFIED', 0)}건·UNPROTECTED {risk.get('UNPROTECTED', 0)}건" + (f" (못 읽은 행 {rc['skipped_rows']}개 제외)" if rc.get("skipped_rows") else "") if rc else "UNKNOWN")})
    waits = []
    if lst["status"] == "ok" and lst.get("chain_ok"):
        waits.append(f"기록판 승인 대기 {len(pending_approvals(lrows or [], now)[1])}건")
    else:
        waits.append("기록판 승인 대기 UNKNOWN")
    if ost["status"] == "ok" and ords is not None:
        waits.append(f"지시 승인 필요 {sum(1 for o in ords if isinstance(o, dict) and o.get('status') == '승인 필요')}건(마지막 상태 기준, 24시간 제한 없음)")
    else:
        waits.append("지시 승인 필요 UNKNOWN")
    waits.append(f"열린 승인 관문 {apv}개" if apv is not None else "열린 승인 관문 UNKNOWN")
    lt = fresh.get("ledger", (None, ""))[0]
    stale = f" · 기록판 마지막 기록 {int((now - lt).total_seconds() // 3600)}시간 전이라 '0건'이 '없음'이라는 뜻은 아님" if lt and (now - lt) > timedelta(hours=LEDGER_STALE_H) else ""
    rows.append({"kind": "indicator", "id": "waiting_user", "value": None, "evidence": ["ledger", "orders.jsonl", "stages.json"],
                 "text": "⑤ 사용자 결정 대기: " + " · ".join(waits) + " (기록판 밖 채팅 승인은 안 보임)" + stale})
    known = sorted([(t, n) for n, (t, _) in fresh.items() if t])
    miss = [n for n, (t, _) in fresh.items() if not t]
    rows.append({"kind": "indicator", "id": "last_data", "value": None, "evidence": ["inputs"],
                 "text": "⑥ 최종 데이터 갱신: " + (f"가장 늦은 {known[-1][1]} {_iso(known[-1][0])} · 가장 오래된 {known[0][1]} {_iso(known[0][0])}" if known else "시각을 읽은 입력 없음")
                         + (f" · 시각 모름 {', '.join(miss)}" if miss else "")})
    mn = read_manuals()
    if mn is None:
        rows.append({"kind": "indicator", "id": "manual_proof", "value": None, "evidence": ["prototype/followup/manuals.json"],
                     "text": "⑦ 매뉴얼 증명 칸: UNKNOWN (등록부·문서를 못 읽음)"})
    else:
        rows.append({"kind": "indicator", "id": "manual_proof", "value": [len(mn["broken"]), mn["total"]], "evidence": ["prototype/followup/manuals.json", "prototype/followup/promises.json"],
                     "text": f"⑦ 매뉴얼 증명 칸(형식 기준, 증거 판정은 약속 장부): 등록 {mn['total']}개 중 증명 없음·깨짐 {len(mn['broken'])}개" + (f" ({', '.join(mn['broken'])})" if mn["broken"] else "")
                             + f" · 약속 장부 {mn['ledger_total']}줄 중 증명 칸 연결 {mn['ledger_linked']}줄"})
    rows.append({"kind": "indicator", "id": "workload_progress", "value": None, "evidence": ["roadmap.md"],
                 "text": "작업량 기반 프로젝트 진행률: UNKNOWN — 작업량·공수 입력이 없고 체크 항목 수는 작업량이 아님"})
    unk.append("작업량 기반 진행률(입력 없음)")
    return _panel(rows, ["roadmap.md", "stages.json", "ledger", "orders.jsonl", "risk_register"], _iso(now), unk, limit=len(rows))


def safe_fresh(*a):
    try:
        return fresh_times(*a)
    except Exception:  # noqa: BLE001 — 시각 계산이 죽어도 브리핑 전체는 낸다
        return {}


def os_ok(ords):
    return isinstance(ords, list)


def build(now=None, ledger_path=None, watch_runner=default_watch, freeze_path=None, table_path=None, usage_path=None, det_hash=default_det_hash,
          stages_path=None, risk_path=None, orders_path=None, units_path=None, roadmap_path=None, schedules_path=None, usage_runner=None,
          stall_runner=None):
    """브리핑 dict. 모든 입력은 읽기만. watch_runner=None 이면 예약 감시를 건너뜀. stall_runner=None 이면 산출물 정지 감시를 건너뜀(칸 UNKNOWN).
    usage_runner(now) 가 있으면 Actions 사용량을 실시간으로 재고(읽기만), 없거나 실패하면 스냅샷 파일을 쓴다."""
    import orders
    now = now or _now()
    ledger_path = ledger_path or (orders.INBOX / "ledger.jsonl")
    inputs, it = [], _Items()
    st, rows = read_ledger(ledger_path, now)
    inputs.append({k: v for k, v in st.items() if k not in ("orphans", "open_runs")})
    _guard(it, "ledger", "기록판", ledger_items, it, st, rows, now)
    ws, found, lost = read_watch(now, watch_runner)
    inputs.append(ws)
    _guard(it, "watch", "예약 감시", watch_items, it, ws, found, lost)
    fs, fz = read_json("a2_freeze", freeze_path or HQ / "registry" / "a2_freeze.json", now)
    inputs.append(fs)
    try:
        h = det_hash() if fs["status"] == "ok" else None
    except Exception:  # noqa: BLE001
        h = None
    _guard(it, "freeze", "A2 고정", freeze_items, it, fs, fz, now, h)
    cs, cu = read_usage(now, usage_path or HERE / "data" / "actions_usage.json", usage_runner)
    inputs.append(cs)
    _guard(it, "cost", "Actions 사용량", cost_items, it, cs, cu, now)
    ts, tb = read_json("freezes", table_path or HQ / "registry" / "freezes.json", now)
    inputs.append(ts)
    _guard(it, "freeze", "동결 통합표", table_items, it, ts, tb, now)
    gs, stg = read_json("stages", stages_path or HQ / "registry" / "stages.json", now)
    inputs.append(gs)
    rs, rc = read_risk_counts(risk_path or (orders.INBOX / "risk" / "register.md"))
    inputs.append(rs)
    os_, ords = read_orders(orders_path or (orders.INBOX / "orders.jsonl"), now)
    inputs.append(os_)
    us_, reg = read_units(units_path, now)
    inputs.append(us_)
    rms, rm = read_roadmap(roadmap_path or HQ / "roadmap.md", now)
    inputs.append(rms)
    ustat = None  # 명부 status (의도된 정지 판정용). 못 읽으면 None → 그렇게 적는다
    if us_["status"] == "ok" and reg:
        try:
            import registry
            ustat = {u["id"]: u.get("status") for u in registry.units(reg) if isinstance(u, dict) and u.get("id")}
        except Exception:  # noqa: BLE001
            ustat = None
    sts, srows = read_stall(now, stall_runner, ustat or {})
    inputs.append(sts)
    _guard(it, "stall", "산출물 정지 감시", stall_items, it, sts, srows or [], ustat is not None)
    ss, sch = read_json("schedules", schedules_path or HERE / "schedules.json", now)
    inputs.append(ss)
    panels = {}
    for name, fn, args in (("decisions", panel_decisions, (st, rows or [], now)), ("projects", panel_projects, (gs, stg)),
                           ("done", panel_done, (st, rows or [], now)), ("cost", panel_cost, (cs, cu, now)), ("risk", panel_risk, (rs, rc, now)),
                           ("units", panel_units, (us_, reg)), ("now", panel_now, (os_, ords, st, rows, now)), ("orders", panel_orders, (os_, ords, now)),
                           ("progress", panel_progress, (us_, reg, rms, rm, now, roadmap_path or HQ / "roadmap.md")), ("blocked", panel_blocked, (st, rows, now, os_, ords, gs, stg)),
                           ("next", panel_next, (ss, sch, ts, tb, now)), ("verify", panel_verify, (gs, stg)), ("stall", panel_stall, (sts, srows, now)),
                           ("freshness", panel_freshness, (now, inputs, safe_fresh(now, st, rows, ords, cs, cu, rms, rs, gs, stg, ts, tb, roadmap_path or HQ / "roadmap.md")))):
        try:
            panels[name] = fn(*args)
        except Exception as e:  # noqa: BLE001 — 칸 하나가 죽어도 나머지는 낸다
            panels[name] = _unknown([name], f"자료 모양이 예상과 달라 처리하지 못함({type(e).__name__})")
    items = it.rows
    counts = {k: sum(1 for x in items if x["kind"] == k) for k in KINDS}
    try:
        panels["metrics"] = panel_metrics(now, panels, stg, gs, ords, os_, st, rows, rc, safe_fresh(now, st, rows, ords, cs, cu, rms, rs, gs, stg, ts, tb, roadmap_path or HQ / "roadmap.md"), counts)
    except Exception as e:  # noqa: BLE001
        panels["metrics"] = _unknown(["metrics"], f"자료 모양이 예상과 달라 처리하지 못함({type(e).__name__})")
    withev = [x for x in items if x["kind"] in ("fact", "unverified")]
    return {"version": VERSION, "generated_at": _iso(now), "generated_kst": now.astimezone(KST).strftime("%Y-%m-%d %H:%M KST"),
            "mode": "read_only", "llm": False, "inputs": inputs, "counts": counts,
            "headline": headline(items, counts), "panels": panels, "evidence_coverage": f"{sum(1 for x in withev if x['evidence'])}/{len(withev)}",
            "items": items}


def headline(items, counts):
    recs = [x for x in items if x["kind"] == "recommendation"]
    base = f"사실 {counts['fact']} · 추정 {counts['estimate']} · 미검증 {counts['unverified']} · 권고 {counts['recommendation']}"
    return base + (f" — 먼저: {recs[0]['text']}" if recs else " — 권고 없음")


def check_brief(b):
    """브리핑이 약속을 지키는지 → 문제 목록(빈 목록이면 통과)."""
    errs, seen = [], set()
    items = b.get("items", [])
    if not isinstance(items, list) or not all(isinstance(x, dict) for x in items):
        return ["items 모양 이상"]
    ids = {x.get("id") for x in items}
    kind_of = {x.get("id"): x.get("kind") for x in items}
    for x in items:
        i, k = x.get("id"), x.get("kind")
        if i in seen:
            errs.append(f"{i}: id 중복")
        seen.add(i)
        if k not in KINDS:
            errs.append(f"{i}: 알 수 없는 종류 {k}")
            continue
        if x.get("label") != LABEL[k]:
            errs.append(f"{i}: 이름표가 종류와 다름")
        if not str(x.get("text", "")).strip():
            errs.append(f"{i}: 내용 없음")
        if k in ("fact", "unverified"):
            ev = x.get("evidence")
            if not isinstance(ev, list) or not ev or not all(isinstance(e, str) and e.strip() for e in ev):
                errs.append(f"{i}: {LABEL[k]}에 근거 없음")
            if "basis" in x or "action" in x:
                errs.append(f"{i}: {LABEL[k]}에 권고·추정 칸이 섞임")
        if k in ("estimate", "recommendation"):
            bs = x.get("basis") or []
            if "evidence" in x:
                errs.append(f"{i}: {LABEL[k]}에 사실 근거 칸이 섞임")
            if not isinstance(bs, list) or not bs or not all(isinstance(t, str) for t in bs):
                errs.append(f"{i}: {LABEL[k]}에 근거 항목 없음")
                continue
            if not bs:
                errs.append(f"{i}: {LABEL[k]}에 근거 항목 없음")
            for t in bs:
                if t not in ids:
                    errs.append(f"{i}: 없는 근거 {t}")
                elif kind_of[t] == "recommendation":
                    errs.append(f"{i}: 권고를 근거로 삼음")
                elif k == "estimate" and kind_of[t] != "fact":
                    errs.append(f"{i}: 추정은 사실만 근거로 삼음")
        if k == "recommendation" and x.get("action") != "none":
            errs.append(f"{i}: 권고가 실행을 담음")
    errs += check_panels(b.get("panels"))
    if b.get("counts") != {k: sum(1 for x in items if x.get("kind") == k) for k in KINDS}:
        errs.append("counts 가 항목과 다름")
    if b.get("llm") is not False or b.get("mode") != "read_only":
        errs.append("읽기 전용·LLM 없음 표시가 바뀜")
    return errs


def check_panels(panels):
    """칸 약속: 정해진 칸이 다 있고, ok 칸의 줄은 전부 근거가 있으며, 근거가 없으면 UNKNOWN/empty — 숨기지 않는다."""
    if not isinstance(panels, dict) or set(panels) != set(PANELS):
        return ["panels 칸 구성이 다름"]
    errs = []
    for name, p in panels.items():
        if not isinstance(p, dict) or p.get("status") not in ("ok", "empty", "UNKNOWN") or not isinstance(p.get("rows"), list):
            errs.append(f"{name}: 칸 모양 이상")
            continue
        if p["status"] == "ok" and not p["rows"]:
            errs.append(f"{name}: ok 인데 줄 없음")
        if p["status"] != "ok" and p["rows"]:
            errs.append(f"{name}: {p['status']} 인데 줄이 있음")
        if p["status"] == "UNKNOWN" and (p.get("asof") or not str(p.get("why", "")).strip()):
            errs.append(f"{name}: UNKNOWN 은 시각 없이 이유가 있어야 함")
        for r in p["rows"]:
            ev = r.get("evidence") if isinstance(r, dict) else None
            if not isinstance(ev, list) or not ev or not all(isinstance(e, str) and e.strip() for e in ev) or not str(r.get("text", "")).strip():
                errs.append(f"{name}: 근거 없는 줄")
    return errs


def write(b, out):
    """보관함에 한 번에 교체해 씀 (임시 파일 → 교체). 검사에 실패하면 쓰지 않는다."""
    errs = check_brief(b)
    if errs:
        raise ValueError("브리핑 검사 실패: " + "; ".join(errs[:5]))
    out = Path(out)
    tmp = out.with_name(out.name + f".tmp{os.getpid()}")
    try:
        tmp.write_text(json.dumps(b, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        os.replace(tmp, out)
    finally:
        if tmp.exists():
            tmp.unlink()
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", nargs="?", default="show", choices=["show", "write"])
    ap.add_argument("--no-net", action="store_true")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    import orders
    b = build(watch_runner=None if a.no_net else default_watch, usage_runner=None if a.no_net else default_usage,
              stall_runner=None if a.no_net else default_stall)
    if a.cmd == "write":
        try:
            p = write(b, a.out or (orders.INBOX / "brief.json"))
        except (ValueError, OSError) as e:
            sys.exit(f"브리핑 쓰기 실패: {e}")
        print(f"썼음: {p} · {b['headline']}")
        return
    errs = check_brief(b)
    print(json.dumps(b, ensure_ascii=False, indent=1))
    if errs:
        sys.exit("브리핑 검사 실패: " + "; ".join(errs[:5]))


if __name__ == "__main__":
    main()
