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
  python dashboard/brief.py --no-net   # 예약 감시(GitHub 읽기)를 건너뜀 → 그 칸은 '미검증'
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
FREEZE_SOON_D = 7
USAGE_STALE_H = 48  # Actions 사용량 측정이 이보다 오래되면 값은 '모름' (12-03 측정값이 그대로 남아 있던 적 있음)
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
    except Exception as e:  # noqa: BLE001 — 읽기 실패는 '모름'으로
        return {"name": "ledger", "status": "unreadable", "asof": None, "error": type(e).__name__}, None
    sync_state = None  # 보조 상태 파일(ledger_sync.json): 없거나 못 읽으면 None = 수집 상태 모름
    try:
        sync_state = json.loads((path.parent / ledger.SYNC_STATE).read_text(encoding="utf-8"))
        if not isinstance(sync_state, dict):
            sync_state = None
    except (OSError, ValueError):
        pass
    return {"name": "ledger", "status": "ok", "asof": _iso(now), "chain_ok": ok, "events": n, "broken_at": bad,
            "head": (last or "")[:12], "orphans": orph, "sync": sync_state}, rows


def read_json(name, path, now):
    path = Path(path)
    if not path.exists():
        return {"name": name, "status": "missing", "asof": None}, None
    try:
        return {"name": name, "status": "ok", "asof": _iso(now)}, json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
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
    ev = ["actions_usage.json"]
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
        a = it.add("unverified", "cost", f"Actions 사용량 자료가 낡았거나 믿기 어려움({when}) — 지금 한도 상태는 모름", ev)
        it.add("recommendation", "cost", "비공개 저장소 Actions 는 계속 금지하고, 사용량 측정을 새로 돌려 확인 (공개 저장소 시험만 사용)", basis=[a])
        return
    if u.get("month") != now.astimezone(KST).strftime("%Y-%m"):
        it.add("unverified", "cost", f"Actions 사용량 자료의 달({u.get('month')})이 이번 달이 아님 — 이번 달 한도는 모름", ev)
        return
    f = it.add("fact", "cost", f"Actions {u.get('month')} 사용 {u.get('used')}/{u.get('included')}분 ({u.get('state')}, 가장 오래된 측정 {oldest.strftime('%m-%d %H:%M')} KST)", ev)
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
PANELS = ("decisions", "projects", "done", "cost", "risk")
PANEL_ROWS = 5
RISK_GRADES = ("상", "중", "하")
RISK_STATES = ("PROTECTED", "NOT_VERIFIED", "PARTIAL", "UNPROTECTED", "NOT_APPLICABLE")


def _panel(rows, source, asof, unknown=None, why=""):
    """상태: ok(근거 있는 줄이 있음) · empty(읽었고 0건) · UNKNOWN(못 읽음·근거 없음). 근거 없는 줄은 칸에 넣지 않는다."""
    rows = [r for r in rows if isinstance(r.get("evidence"), list) and r["evidence"]]
    return {"status": "ok" if rows else "empty", "asof": asof, "source": source, "rows": rows[:PANEL_ROWS],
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
    out += [{"kind": "decided", "text": f"{r.get('ref')} → {r.get('label')} ({r.get('target')})", "at": r.get("at"),
             "evidence": [f"ledger#{r['seq']}"]} for r in human[-DECISIONS_SHOWN:]]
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
        return _unknown(["actions_usage.json"], "Actions 사용량이 낡았거나 이번 달 것이 아니거나 시각을 믿을 수 없음", ["GitHub Actions"] + unknown)
    row = {"text": f"Actions {u.get('month')} {u.get('used')}/{u.get('included')}분 ({u.get('state')})", "evidence": ["actions_usage.json"]}
    return _panel([row], ["actions_usage.json"], st["asof"], unknown)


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


def build(now=None, ledger_path=None, watch_runner=default_watch, freeze_path=None, table_path=None, usage_path=None, det_hash=default_det_hash,
          stages_path=None, risk_path=None):
    """브리핑 dict. 모든 입력은 읽기만. watch_runner=None 이면 예약 감시를 건너뜀."""
    import orders
    now = now or _now()
    ledger_path = ledger_path or (orders.INBOX / "ledger.jsonl")
    inputs, it = [], _Items()
    st, rows = read_ledger(ledger_path, now)
    inputs.append({k: v for k, v in st.items() if k != "orphans"})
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
    cs, cu = read_json("actions_usage", usage_path or HERE / "data" / "actions_usage.json", now)
    inputs.append(cs)
    _guard(it, "cost", "Actions 사용량", cost_items, it, cs, cu, now)
    ts, tb = read_json("freezes", table_path or HQ / "registry" / "freezes.json", now)
    inputs.append(ts)
    _guard(it, "freeze", "동결 통합표", table_items, it, ts, tb, now)
    gs, stg = read_json("stages", stages_path or HQ / "registry" / "stages.json", now)
    inputs.append(gs)
    rs, rc = read_risk_counts(risk_path or (orders.INBOX / "risk" / "register.md"))
    inputs.append(rs)
    panels = {}
    for name, fn, args in (("decisions", panel_decisions, (st, rows or [], now)), ("projects", panel_projects, (gs, stg)),
                           ("done", panel_done, (st, rows or [], now)), ("cost", panel_cost, (cs, cu, now)), ("risk", panel_risk, (rs, rc, now))):
        try:
            panels[name] = fn(*args)
        except Exception as e:  # noqa: BLE001 — 칸 하나가 죽어도 나머지는 낸다
            panels[name] = _unknown([name], f"자료 모양이 예상과 달라 처리하지 못함({type(e).__name__})")
    items = it.rows
    counts = {k: sum(1 for x in items if x["kind"] == k) for k in KINDS}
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
    """칸 약속: 5개가 다 있고, ok 칸의 줄은 전부 근거가 있으며, 근거가 없으면 UNKNOWN/empty — 숨기지 않는다."""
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
    b = build(watch_runner=None if a.no_net else default_watch)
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
