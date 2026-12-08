"""자율 운영 루프 A1: 업무 후보 검사·중복 제거·점수·선택·상태 전이·예외 보고 (합성, 순수 함수).

설계: docs/AUTONOMY_LOOP.md. 이 모듈은 I/O·네트워크·AI 호출이 없다. 저장(보관함 agenda.jsonl)과 실행(예약 회차,
나중에 hq_core 큐)은 호출하는 쪽이 한다. A1 에서는 어디에도 쓰지 않는다(운영 활성화 아님).

원장 = 덧붙이기 전용 줄 목록. 한 후보의 현재 상태 = 그 id 의 마지막 유효 줄.
- 원장에 잘못된 줄(모양·전이·시각·검증 수준 오류)이 하나라도 있으면 select 는 아무것도 고르지 않는다(fail closed).
  복구는 사람이 한다: 원장을 그대로 두고 잘못된 줄 번호를 확인 → 원인 기록 → 새 원장 파일로 옮김(5절 설계 문서).
- 원장 규칙 값(LEDGER)은 코드에 고정한다. 바꾸면 SCHEMA 를 올린다(옛 줄을 새 규칙으로 다시 읽지 않게).
- 후보의 엄격함(severity·gate·risk·검증 수준)은 한 id 안에서 내려가지 않는다(단조 증가).
"""

import hashlib
import json
import posixpath
import re
import unicodedata
from collections import namedtuple
from types import MappingProxyType
from datetime import datetime, timedelta, timezone

SCHEMA = 1
GATES = ("auto", "pr", "approval")
GATE_RANK = {g: i for i, g in enumerate(GATES)}
LEVELS = ("V0", "V1", "V2")
ACTIVE = ("open", "working", "done_unverified", "blocked")
# 상태 전이표. 다시 열기(verified·closed·cooldown → open)는 merge 만 만든다.
MOVES = {
    "open": {"working", "blocked", "closed"},
    "working": {"done_unverified", "failed", "blocked"},
    "done_unverified": {"verified", "failed"},
    "failed": {"open", "cooldown"},
    "blocked": {"open", "closed"},
    "verified": {"open"},
    "cooldown": {"open"},
    "closed": {"open"},
}
# 원장 규칙 (고정). 바꾸면 SCHEMA 를 올린다.
LEDGER = MappingProxyType({
    "fail_limit": 2,          # 연속 실패 2번 → 쿨다운
    "cooldown_hours": 72,
    "max_total_fails": 4,     # 누적 실패 상한. 넘으면 쿨다운이 끝나도 다시 열지 않음 → 사람 처리
    "max_bounces": 3,         # blocked → open·closed 반복 상한. 넘으면 고르지 않음 → 사람 처리
    "max_reopens": 4,         # 다시 생김 누적 상한. 넘으면 고르지 않음 → 사람 처리
    "lease_minutes": 45,      # 한 회차가 working 을 잡는 시간. 지나면 '멈춤' 보고
    "future_skew_minutes": 5, # now 보다 이만큼 넘게 미래인 줄은 오류
})
# 검증 증거 접두어. 수준마다 이 중 하나 이상이 있어야 한다 (자기 신고를 줄이는 최소 형식).
EVIDENCE_PREFIX = {"V0": ("ci:", "test:"), "V1": ("run:", "check:"), "V2": ("review:",)}
# 점수·선택·보고 정책 (A2 그림자 기준선으로 검증한 뒤에만 조정. 바꾸면 version 을 올림)
CONFIG = MappingProxyType({
    "version": 2,  # v2 (12-07): 점수 영향에 심각도 포함 (검증 5차)
    "due_hours": 48,
    "round_limit": 3,          # 동시에 working 인 후보 상한 (회차 한도)
    "round_ai_calls": 6,
    "aging_days": 7,           # 기다린 7일마다 긴급도 +1 (최대 4) — 비싼 일이 굶지 않게
    "starve_days": 14,         # 이만큼 기다린 후보가 있으면 회차마다 1자리를 먼저 줌
    "reopen_days": 7,
    "blocked_report_hours": 24,
    "critical_detectors": ("alerts", "security"),  # 이 감지기가 못 돌면 즉시 보고
    "v2_kinds": ("hq_core", "security", "approval_path", "money"),
    "v1_kinds": ("incident", "recovery", "ops"),
    "escalate_hours": 72,      # Claude 처리 예외(실패 방치·검증 대기·임대 만료)가 이보다 오래가면 사용자에게
})

ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}:[A-Za-z0-9_.:#/\-]{1,200}$")
NAME_RE = re.compile(r"^[a-z][a-z0-9_.\-]{0,63}$")
ROUND_RE = re.compile(r"^[A-Za-z0-9_.:\-]{1,64}$")
BAD_CATS = {"Cc", "Cf", "Zl", "Zp", "Co", "Cn", "Cs"}
# 범주 검사로 안 잡히는 보이지 않는 글자: 이체 선택자·결합 문자 연결자·한글 채움·점자 빈칸·몽골 자유 이체 선택자
INVISIBLE = set(range(0xFE00, 0xFE10)) | set(range(0xE0100, 0xE01F0)) | set(range(0x180B, 0x1810)) | {
    0x034F, 0x115F, 0x1160, 0x3164, 0xFFA0, 0x2800}

Book = namedtuple("Book", "state errors")


def utc(text):
    """ISO 시각 → UTC aware datetime. 시간대 없는 값은 거부."""
    if not isinstance(text, str):
        raise ValueError("시각은 문자열")
    t = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise ValueError("시각에 시간대가 없음")
    return t.astimezone(timezone.utc)


def iso(t):
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _int(v, low, high, name):
    if type(v) is not int or not low <= v <= high:
        raise ValueError(f"{name}: {low}~{high} 정수")
    return v


def _text(v, limit, name):
    """한 줄 글. 제어·서식(숨은 글자·방향 바꾸기·태그 글자)·줄 구분·사용자 정의 글자 금지."""
    if not isinstance(v, str) or not v.strip() or len(v) > limit:
        raise ValueError(f"{name}: 1~{limit}자 글")
    if any(unicodedata.category(ch) in BAD_CATS or ord(ch) in INVISIBLE for ch in v):
        raise ValueError(f"{name}: 제어·숨은 글자 금지")
    return v.strip()


def _texts(v, limit_n, limit, name):
    if not isinstance(v, list) or not v or len(v) > limit_n:
        raise ValueError(f"{name}: 1~{limit_n}개 목록")
    return [_text(e, limit, name) for e in v]


def _path(p):
    """저장소 안 상대 경로 → 비교용 정규형(소문자, ./ // 제거). 역슬래시·절대·위로 가기 거부."""
    if not isinstance(p, str) or not p or len(p) > 200 or "\\" in p or p != p.strip():
        raise ValueError("paths: 저장소 안 상대 경로")
    _text(p, 200, "paths")
    dirlike = p.endswith("/")
    n = posixpath.normpath(p)
    if n.startswith("/") or n == "." or n.split("/")[0] == "..":
        raise ValueError("paths: 저장소 안 상대 경로")
    return n.lower() + ("/" if dirlike else "")


def check(c):
    """후보 하나를 검사해 정규화한 새 dict 를 돌려준다. 틀리면 ValueError.
    - 되돌릴 수 없는 일, 알려진 비용 $1 이상(rules/cost.md 1회 기준)은 gate 를 approval 로 올린다.
    - gate(어떤 승인이 필요한가)와 risk(실제로 잘못되면 피해 범위 1~3)는 따로 받는다."""
    if not isinstance(c, dict):
        raise ValueError("후보는 dict")
    allowed = {"id", "unit", "kind", "title", "evidence", "detected_at", "due", "severity", "gate", "risk",
               "reversible", "est", "depends_on", "repo", "paths"}
    extra = set(c) - allowed
    if extra:
        raise ValueError(f"모르는 칸: {sorted(extra)}")
    if not isinstance(c.get("id"), str) or not ID_RE.fullmatch(c["id"]):
        raise ValueError("id: '<감지기>:<대상>' 모양 (영문·숫자·_.:#/- 만)")
    for k in ("unit", "kind"):
        if not isinstance(c.get(k), str) or not NAME_RE.fullmatch(c[k]):
            raise ValueError(f"{k}: 소문자 이름")
    gate = c.get("gate")
    if gate not in GATES:
        raise ValueError("gate: auto|pr|approval")
    if type(c.get("reversible")) is not bool:
        raise ValueError("reversible: true|false")
    est = c.get("est")
    if not isinstance(est, dict) or set(est) != {"ai_calls", "minutes", "usd"}:
        raise ValueError("est: {ai_calls, minutes, usd}")
    usd = est["usd"]
    if usd is not None and (type(usd) not in (int, float) or not 0 <= usd < 1e6 or usd != usd):
        raise ValueError("est.usd: 0 이상 숫자 또는 null(모름)")
    deps = c.get("depends_on", [])
    if not isinstance(deps, list) or len(deps) > 20 or any(not isinstance(d, str) or not ID_RE.fullmatch(d) for d in deps):
        raise ValueError("depends_on: 후보 id 목록")
    if c["id"] in deps:
        raise ValueError("depends_on: 자기 자신")
    paths = c.get("paths", [])
    if not isinstance(paths, list) or len(paths) > 50:
        raise ValueError("paths: 목록")
    repo = c.get("repo")
    if repo is not None and (not isinstance(repo, str) or not NAME_RE.fullmatch(repo)):
        raise ValueError("repo: 저장소 이름")
    if gate != "approval" and (not c["reversible"] or (usd is not None and usd >= 1)):
        gate = "approval"
    return {
        "id": c["id"], "unit": c["unit"], "kind": c["kind"],
        "title": _text(c.get("title"), 120, "title"),
        "evidence": _texts(c.get("evidence"), 10, 300, "evidence"),
        "detected_at": iso(utc(c.get("detected_at"))),
        "due": None if c.get("due") is None else iso(utc(c["due"])),
        "severity": _int(c.get("severity"), 0, 3, "severity"),
        "gate": gate,
        "risk": _int(c.get("risk"), 1, 3, "risk"),
        "reversible": c["reversible"],
        "est": {"ai_calls": _int(est["ai_calls"], 0, 100, "est.ai_calls"),
                "minutes": _int(est["minutes"], 0, 10000, "est.minutes"),
                "usd": usd},
        "depends_on": sorted(set(deps)),
        "repo": repo,
        "paths": sorted({_path(p) for p in paths}),
    }


def required_level(c, cfg=CONFIG):
    """필요한 검증 수준 = 위험·영향 기준 (코드 길이 아님). 보안·돈(severity 3)·피해 범위 큼(risk 3)·핵심 종류 → V2,
    피해 범위 중간(risk 2)·운영·복구 → V1, 나머지 V0."""
    if c["severity"] == 3 or c["risk"] == 3 or c["kind"] in cfg["v2_kinds"]:
        return "V2"
    if c["risk"] == 2 or c["kind"] in cfg["v1_kinds"]:
        return "V1"
    return "V0"


def _lvl(a, b):
    return a if LEVELS.index(a) >= LEVELS.index(b) else b


def _stricter(old, new):
    """다시 볼 때 엄격함은 내려가지 않음: severity·gate·risk 는 큰 쪽, reversible 은 둘 다 true 일 때만."""
    out = dict(new)
    out["severity"] = max(old["severity"], new["severity"])
    out["risk"] = max(old["risk"], new["risk"])
    out["gate"] = GATES[max(GATE_RANK[old["gate"]], GATE_RANK[new["gate"]])]
    out["reversible"] = old["reversible"] and new["reversible"]
    ou, nu = old["est"]["usd"], new["est"]["usd"]
    out["est"] = dict(new["est"], usd=None if ou is None or nu is None else max(ou, nu))
    if not out["reversible"] or (out["est"]["usd"] is not None and out["est"]["usd"] >= 1):
        out["gate"] = "approval"
    return out


def _is_stricter(old, new):
    return (new["severity"] > old["severity"] or new["risk"] > old["risk"]
            or GATE_RANK[new["gate"]] > GATE_RANK[old["gate"]] or (old["reversible"] and not new["reversible"])
            or (old["est"]["usd"] is not None and new["est"]["usd"] is None))


# ---------- 원장 ----------

LINE_FIELDS = {"v", "id", "at", "state", "note"}
EXTRA_FIELDS = {"open": {"cand"}, "working": {"round", "lease_until"}, "verified": {"level", "evidence"},
                "cooldown": {"until"}}


def _apply(rec, d, now):
    """줄 하나를 상태 기록에 적용한 새 기록. 틀리면 ValueError. replay·transition·merge 가 모두 이 함수로 검사한다."""
    if type(d.get("v")) is not int or d["v"] != SCHEMA:
        raise ValueError("스키마")
    if not isinstance(d.get("id"), str) or not ID_RE.fullmatch(d["id"]):
        raise ValueError("id")
    at = utc(d.get("at"))
    if at > now + timedelta(minutes=LEDGER["future_skew_minutes"]):
        raise ValueError("미래 시각")
    if "note" in d:
        _text(d["note"], 200, "note")
    to = d.get("state")
    if "raise" in d:  # 엄격함 올리기: 상태는 그대로, 값은 올라가기만
        if set(d) - LINE_FIELDS - {"raise"}:
            raise ValueError("모르는 칸")
        if rec is None or to != rec["state"]:
            raise ValueError("raise 는 지금 상태 그대로")
        if at < utc(rec["since_any"]):
            raise ValueError("시각 역행")
        r = d["raise"]
        if not isinstance(r, dict) or not r or set(r) - {"severity", "gate", "risk", "reversible", "usd_unknown"}:
            raise ValueError("raise 칸")
        cand = dict(rec["cand"])
        if "severity" in r:
            if _int(r["severity"], 0, 3, "severity") <= cand["severity"]:
                raise ValueError("raise 는 올리기만")
            cand["severity"] = r["severity"]
        if "risk" in r:
            if _int(r["risk"], 1, 3, "risk") <= cand["risk"]:
                raise ValueError("raise 는 올리기만")
            cand["risk"] = r["risk"]
        if "gate" in r:
            if r["gate"] not in GATES or GATE_RANK[r["gate"]] <= GATE_RANK[cand["gate"]]:
                raise ValueError("raise 는 올리기만")
            cand["gate"] = r["gate"]
        if "reversible" in r:
            if r["reversible"] is not False or not cand["reversible"]:
                raise ValueError("raise 는 되돌릴 수 없음으로만")
            cand["reversible"], cand["gate"] = False, "approval"
        if "usd_unknown" in r:
            if r["usd_unknown"] is not True or cand["est"]["usd"] is None:
                raise ValueError("raise 는 비용 모름으로만")
            cand["est"] = dict(cand["est"], usd=None)
        out = dict(rec, cand=cand, since_any=iso(at))
        out["floor"] = _lvl(rec["floor"], required_level(cand))
        return out
    if to not in MOVES:
        raise ValueError("상태")
    if set(d) - LINE_FIELDS - EXTRA_FIELDS.get(to, set()):
        raise ValueError("모르는 칸")
    if rec is None:
        if to != "open" or "cand" not in d:
            raise ValueError("첫 줄은 후보를 담은 open")
        cand = check(d["cand"])
        if cand["id"] != d["id"]:
            raise ValueError("id 불일치")
        return {"state": "open", "cand": cand, "fails": 0, "total_fails": 0, "bounces": 0, "reopens": [],
                "cooldown_until": None, "since": iso(at), "since_any": iso(at), "first_seen": iso(at), "open_since": iso(at),
                "floor": required_level(cand), "verified_level": None, "evidence": [], "round": None,
                "lease_until": None}
    if at < utc(rec["since_any"]):
        raise ValueError("시각 역행")
    cur = rec["state"]
    if to not in MOVES[cur]:
        raise ValueError(f"전이 {cur}→{to}")
    out = dict(rec, state=to, since=iso(at), since_any=iso(at))
    reopen = to == "open" and cur in ("verified", "closed", "cooldown")
    if "cand" in d:
        if not reopen:
            raise ValueError("후보 바꾸기는 다시 열 때만")
        cand = check(d["cand"])
        if cand["id"] != d["id"]:
            raise ValueError("id 불일치")
        if _stricter(rec["cand"], cand) != cand:
            raise ValueError("다시 열 때 엄격함을 낮출 수 없음")
        out["cand"] = cand
        out["floor"] = _lvl(rec["floor"], required_level(cand))
    elif reopen:
        raise ValueError("다시 열 때는 후보를 다시 담음")
    if to == "working":
        if not isinstance(d.get("round"), str) or not ROUND_RE.fullmatch(d["round"]):
            raise ValueError("working 에는 회차 id")
        if d.get("lease_until") != iso(at + timedelta(minutes=LEDGER["lease_minutes"])):
            raise ValueError("임대 시각")
        out["round"], out["lease_until"] = d["round"], d["lease_until"]
    elif cur == "working":
        out["round"], out["lease_until"] = None, None
    if to == "verified":
        lvl = d.get("level")
        ev = _texts(d.get("evidence"), 10, 300, "evidence")
        if lvl not in LEVELS or LEVELS.index(lvl) < LEVELS.index(rec["floor"]):
            raise ValueError(f"검증 수준 부족: {rec['floor']} 필요")
        for need in sorted({"V0", lvl}):  # 모든 변경은 V0(기계 검사) 증거 + 그 수준 증거
            if not any(e.startswith(px) and e[len(px):].strip() for px in EVIDENCE_PREFIX[need] for e in ev):
                raise ValueError(f"{lvl} 증거 형식: {need} {EVIDENCE_PREFIX[need]} 필요")
        out["verified_level"], out["evidence"] = lvl, ev
    if to == "failed":
        out["fails"], out["total_fails"] = rec["fails"] + 1, rec["total_fails"] + 1
    if to == "cooldown":
        if rec["fails"] < LEDGER["fail_limit"]:
            raise ValueError("실패 횟수 부족")
        if d.get("until") != iso(at + timedelta(hours=LEDGER["cooldown_hours"])):
            raise ValueError("쿨다운 시각")
        out["cooldown_until"] = d["until"]
    if to == "open" and cur == "failed" and rec["fails"] >= LEDGER["fail_limit"]:
        raise ValueError("실패 한도 → cooldown 만 가능")
    if to == "open" and cur == "cooldown":
        if at < utc(rec["cooldown_until"]):
            raise ValueError("쿨다운 중")
        if rec["total_fails"] >= LEDGER["max_total_fails"]:
            raise ValueError("누적 실패 상한 → 사람 처리")
        out["fails"], out["cooldown_until"] = 0, None
    if cur == "blocked" and to in ("open", "closed"):
        out["bounces"] = rec["bounces"] + 1
    if to == "open":
        out["open_since"] = iso(at)  # 실행 가능해진 시각 (최초 발견과 따로)
    if to == "open" and cur in ("verified", "closed"):
        out["reopens"] = rec["reopens"] + [iso(at)]
        out["verified_level"], out["evidence"] = None, []
    return out


def replay(lines, now):
    """줄 목록 → Book(상태 dict, 오류 목록). 잘못된 줄은 상태에 반영하지 않고 오류로 남긴다."""
    state, errors = {}, []
    for n, raw in enumerate(lines, 1):
        try:
            d = json.loads(raw) if isinstance(raw, str) else dict(raw)
            state[d["id"]] = _apply(state.get(d.get("id")), d, now)
        except Exception as e:
            errors.append(f"{n}번째 줄: {e}")
    return Book(state, errors)


def _line(cid, state, now, **extra):
    d = {"v": SCHEMA, "id": cid, "at": iso(now), "state": state}
    d.update({k: v for k, v in extra.items() if v is not None})
    return d


def transition(book, cid, to, now, *, round_id=None, level=None, evidence=None, note=None):
    """상태 전이 줄을 만들고 replay 와 같은 검사로 확인한다. 실패 한도에 닿으면 cooldown 줄도 붙인다."""
    if book.errors:
        raise ValueError("원장 오류 — 전이 안 함")
    rec = book.state.get(cid)
    if rec is None:
        raise KeyError(cid)
    if to == "cooldown" or (to == "open" and rec["state"] in ("verified", "closed", "cooldown")):
        raise ValueError("쿨다운·다시 열기는 merge 가 한다")
    if evidence is not None and not isinstance(evidence, list):
        raise ValueError("evidence 는 목록")
    extra = {"note": note}
    if to == "working":
        extra.update(round=round_id, lease_until=iso(now + timedelta(minutes=LEDGER["lease_minutes"])))
    if to == "verified":
        extra.update(level=level, evidence=evidence)
    lines = [_line(cid, to, now, **extra)]
    rec = _apply(rec, lines[0], now)
    if to == "failed" and rec["fails"] >= LEDGER["fail_limit"]:
        lines.append(_line(cid, "cooldown", now, until=iso(now + timedelta(hours=LEDGER["cooldown_hours"]))))
        _apply(rec, lines[1], now)
    return lines


def _strictest(group):
    """같은 id 후보가 여러 개면 가장 엄격한 값으로 합친다(입력 순서와 상관없이 같은 결과)."""
    group = sorted(group, key=lambda c: json.dumps(c, sort_keys=True, ensure_ascii=False))
    out = group[0]
    for c in group[1:]:
        out = _stricter(out, c)
    return out


def merge(book, candidates, now, *, ran, cfg=CONFIG):
    """감지 결과 → 원장 줄. (줄 목록, 거부된 후보 [(id, 이유)]).
    - ran = 이번에 정상으로 돈 감지기 이름 집합. 못 돈 감지기의 후보는 '감지 안 됨'으로 닫지 않는다(자료 누락 ≠ 문제 해결).
    - 새 id → open. 진행 중·쿨다운 id 가 더 엄격해지면 raise 줄(쿨다운 중에도 위험은 올라감).
    - verified·closed 가 다시 보이면 다시 열기(엄격함 유지, 7일 안 두 번째면 severity +1).
    - 쿨다운 끝 + 누적 실패 상한 안 → 다시 열기."""
    if book.errors:
        return [], [("*", "원장 오류 — merge 안 함")]
    lines, rejected, groups = [], [], {}
    ran = set(ran)
    for raw in candidates:
        try:
            c = check(raw)
            if utc(c["detected_at"]) > now + timedelta(minutes=LEDGER["future_skew_minutes"]):
                raise ValueError("detected_at 미래")
        except ValueError as e:
            rid = raw.get("id") if isinstance(raw, dict) else None
            ok_id = isinstance(rid, str) and ID_RE.fullmatch(rid)
            rejected.append((rid if ok_id else "?", str(e)))
            # 거부가 난 감지기는 이번에 '정상으로 못 돈' 것으로 본다 → 그 감지기 후보를 닫지 않음. 감지기를 모르면 아무것도 안 닫음
            if ok_id:
                ran.discard(rid.split(":", 1)[0])
            else:
                ran = set()
            continue
        groups.setdefault(c["id"], []).append(c)
    for cid in sorted(groups):
        c = _strictest(groups[cid])
        rec = book.state.get(cid)
        if rec is None:
            lines.append(_line(cid, "open", now, cand=c))
            continue
        merged = _stricter(rec["cand"], c)
        if rec["state"] in ("verified", "closed"):
            recent = [t for t in rec["reopens"] if utc(t) >= now - timedelta(days=cfg["reopen_days"])]
            if recent:
                merged["severity"] = min(3, merged["severity"] + 1)
            lines.append(_line(cid, "open", now, cand=merged, note="다시 생김"))
        elif rec["state"] == "cooldown" and now >= utc(rec["cooldown_until"]) \
                and rec["total_fails"] < LEDGER["max_total_fails"]:
            lines.append(_line(cid, "open", now, cand=merged, note="쿨다운 끝"))
        elif rec["state"] == "failed" and rec["fails"] < LEDGER["fail_limit"] and not _is_stricter(rec["cand"], merged):
            lines.append(_line(cid, "open", now, note="실패 뒤 아직 감지됨 → 다시 시도"))
        elif _is_stricter(rec["cand"], merged):
            r = {k: merged[k] for k in ("severity", "risk", "gate") if merged[k] != rec["cand"][k]}
            if merged["reversible"] != rec["cand"]["reversible"]:
                r = {"reversible": False, **{k: v for k, v in r.items() if k != "gate"}}
            if merged["est"]["usd"] is None and rec["cand"]["est"]["usd"] is not None:
                r["usd_unknown"] = True
            lines.append({**_line(cid, rec["state"], now, note="더 엄격해짐"), "raise": r})
    for cid, rec in sorted(book.state.items()):
        if rec["state"] in ("open", "blocked") and cid not in groups and cid.split(":", 1)[0] in ran:
            lines.append(_line(cid, "closed", now, note="감지 안 됨"))
    # 만든 줄이 원장 규칙을 통과하는지 확인 (통과 못 하면 버리고 거부로)
    state, ok = dict(book.state), []
    for d in lines:
        try:
            state[d["id"]] = _apply(state.get(d["id"]), d, now)
            ok.append(d)
        except ValueError as e:
            rejected.append((d["id"], str(e)))
    return ok, rejected


# ---------- 점수·선택 ----------

def _bucket(v, edges):
    for i, e in enumerate(edges):
        if v <= e:
            return i + 1
    return len(edges) + 1


def _hours_left(c, now):
    return (utc(c["due"]) - now).total_seconds() / 3600 if c["due"] else None


def score(rec, now, *, blocks=0, current_stage=False, reduces_user=False, cfg=CONFIG):
    """(층, 점수, 근거). 층이 작을수록 먼저, 같은 층에선 점수가 클수록 먼저.
    점수 = 영향×긴급 ÷ (비용 + 위험). 오래 기다릴수록 긴급이 올라 싼 일만 먼저 하는 쏠림(기아)을 막는다."""
    c = rec["cand"]
    left = _hours_left(c, now)
    if c["severity"] == 3:
        layer = 0
    elif left is not None and left <= cfg["due_hours"]:
        layer = 1
    elif blocks > 0:
        layer = 2
    elif current_stage:
        layer = 3
    else:
        layer = 4
    # 심각도도 영향에 넣는다 (검증 5차: 빠져 있어 심각도 2 장애가 같은 저장소 심각도 0 문서 일에 4일 밀림)
    impact = min(5, 1 + c["severity"] + min(blocks, 2) + (2 if current_stage else 0) + (1 if reduces_user else 0))
    if left is None or left > 24 * 7:
        urgency = 1
    elif left < 0:
        urgency = 5
    elif left <= 48:
        urgency = 4
    elif left <= 72:
        urgency = 3
    else:
        urgency = 2
    # 기다림 = 지금 open 으로 머문 시간(실행 가능 대기). 최초 발견 시각은 근거에만 (막힘·쿨다운·진행 중 시간은 기다림 아님)
    age_days = max(0, (now - utc(rec["open_since"])).days) if rec["state"] == "open" else 0
    urgency = max(urgency, min(4, 1 + age_days // cfg["aging_days"]))
    usd = c["est"]["usd"]
    cost = 5 if usd is None or usd >= 1 else max(_bucket(c["est"]["ai_calls"], (0, 1, 3, 9)),
                                                 _bucket(c["est"]["minutes"], (5, 15, 30, 60)))
    value = (1000 * impact * urgency) // (cost + c["risk"])
    return layer, value, {"impact": impact, "urgency": urgency, "age_days": age_days,
                          "found_days": max(0, (now - utc(rec["first_seen"])).days), "cost": cost,
                          "risk": c["risk"], "layer": layer, "cfg": cfg["version"]}


def _overlap(paths, owned):
    for p in paths:
        for o in owned:
            a, b = p.rstrip("/"), o.rstrip("/")
            if a == b or a.startswith(b + "/") or b.startswith(a + "/"):
                return True
    return False


def _eligible(book, cid, foreign, cfg=CONFIG):
    """고를 수 있는지 (실행 직전 재확인에도 씀). None = 됨, 아니면 이유."""
    rec = book.state[cid]
    c = rec["cand"]
    if c["est"]["ai_calls"] > cfg["round_ai_calls"]:
        return "회차 AI 호출 한도보다 큼 — 사람 처리"
    if c["gate"] == "approval":
        return "승인 필요 — 승인 묶음"
    if c["est"]["usd"] is None:
        return "비용 모름"
    if rec["bounces"] >= LEDGER["max_bounces"]:
        return "반복 막힘(bounce) — 사람 처리"
    if len(rec["reopens"]) >= LEDGER["max_reopens"]:
        return "반복 재발(reopen) — 사람 처리"
    waiting = [d for d in c["depends_on"] if book.state.get(d, {}).get("state") != "verified"]
    if waiting:
        return f"의존 대기 {waiting}"
    if _overlap(c["paths"], foreign):
        return "다른 담당 소유 파일"
    return None


def select(book, now, *, halted=False, current_stage_units=(), reduces_user_ids=(), foreign_paths=(), cfg=CONFIG):
    """이번 회차에 집을 후보. (고른 것 [{id, layer, score, why}], 건너뛴 것 [{id, reason}]).
    원장 오류·긴급 중단·시계 멈춤이면 아무것도 안 고름. 진행 중(working·검증 대기)과 같은 저장소·같은 파일은 피함."""
    if not isinstance(book, Book):
        raise TypeError("replay 결과(Book)를 넘김")
    if halted:
        return [], [{"id": "*", "reason": "긴급 중단·시계 멈춤"}]
    if book.errors:
        return [], [{"id": "*", "reason": f"원장 오류 {len(book.errors)}건 — 고르지 않음"}]
    foreign = {_path(p) for p in foreign_paths}
    inflight = [r for r in book.state.values() if r["state"] in ("working", "done_unverified")]
    busy_repos = {r["cand"]["repo"] for r in inflight if r["cand"]["repo"]}
    busy_paths = set().union(*[set(r["cand"]["paths"]) for r in inflight]) if inflight else set()
    # 임대가 끝난 working 은 자리를 차지하지 않는다(멈춘 작업 — 보고로 감). 저장소·파일 잠금은 그대로 둔다(안전한 쪽)
    slots = cfg["round_limit"] - sum(r["state"] == "working" and now < utc(r["lease_until"]) for r in inflight)
    blocks = {}
    for r in book.state.values():
        if r["state"] in ACTIVE:
            for d in r["cand"]["depends_on"]:
                blocks[d] = blocks.get(d, 0) + 1
    ranked, skipped = [], []
    for cid, rec in book.state.items():
        if rec["state"] != "open":
            continue
        why = _eligible(book, cid, foreign, cfg)
        if why:
            skipped.append({"id": cid, "reason": why})
            continue
        layer, value, detail = score(rec, now, blocks=blocks.get(cid, 0),
                                     current_stage=rec["cand"]["unit"] in current_stage_units,
                                     reduces_user=cid in reduces_user_ids, cfg=cfg)
        ranked.append((layer, -value, rec["open_since"], cid, detail))
    ranked.sort()
    # 기아 방지 = 실제 자리 보장: starve_days 넘게 '실행 가능 상태로' 기다린 후보는 층 0(보안·돈) 바로 다음 순서로 자리를 받는다
    # (점수·회차 한도에 밀리지 않음). 앞설 수 있는 건 층 0 뿐. 진행 중 일과 저장소·파일이 부딪히면 그 회차는 건너뛰고 다음으로.
    starving = sorted((r for r in ranked if r[4]["age_days"] >= cfg["starve_days"]), key=lambda r: (r[2], r[3]))
    starve_ids = {r[3] for r in starving}
    order = ([r for r in ranked if r[0] == 0] + [r for r in starving if r[0] != 0]
             + [r for r in ranked if r[0] != 0 and r[3] not in starve_ids])
    picked, calls, repos, paths = [], 0, set(busy_repos), set(busy_paths)
    slots = max(slots, 0)
    for layer, neg, _, cid, detail in order:
        c = book.state[cid]["cand"]
        reason = None
        if len(picked) >= slots:
            reason = "회차 한도"
        elif c["repo"] and c["repo"] in repos:
            reason = f"저장소 {c['repo']} 동시 1개"
        elif _overlap(c["paths"], paths):
            reason = "같은 파일 진행 중"
        elif calls + c["est"]["ai_calls"] > cfg["round_ai_calls"]:
            reason = "회차 AI 호출 한도"
        if reason:
            skipped.append({"id": cid, "reason": reason})
            continue
        picked.append({"id": cid, "layer": layer, "score": -neg, "why": dict(detail, starving=cid in starve_ids)})
        calls += c["est"]["ai_calls"]
        if c["repo"]:
            repos.add(c["repo"])
        paths |= set(c["paths"])
    return picked, sorted(skipped, key=lambda s: s["id"])


def may_execute(book, cid, round_id, now, *, halted=False, foreign_paths=()):
    """부작용 직전 재확인 (A4 전 예약 회차용). working 줄을 원장에 커밋·푸시한 뒤 다시 읽어서 부른다.
    git push 가 거부되면(다른 회차가 먼저 씀) 다시 받아서 select 부터 — 같은 후보를 두 회차가 실행하지 않게."""
    if halted:
        return False, "긴급 중단·시계 멈춤"
    if book.errors:
        return False, "원장 오류"
    rec = book.state.get(cid)
    if rec is None or rec["state"] != "working" or rec["round"] != round_id:
        return False, "이 회차가 잡은 작업 아님"
    if now >= utc(rec["lease_until"]):
        return False, "임대 만료"
    if not rec["cand"]["paths"]:
        return False, "바뀔 파일 모름 — 실행 안 함 (소유 파일 검사 fail closed)"
    why = _eligible(book, cid, {_path(p) for p in foreign_paths})
    return (why is None), (why or "됨")


def _gen_key(rec, cid):
    raw = json.dumps([cid, rec["first_seen"], len(rec["reopens"])], ensure_ascii=False)
    return "agenda-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def effect_key(book, cid):
    """외부 부작용(PR·커밋·알림)에 붙이는 멱등키 = 후보 + 최초 발견 + 다시 열린 횟수. 실패 뒤 다른 회차가 다시 잡아도 같은 키."""
    rec = book.state[cid]
    if rec["state"] != "working":
        raise ValueError("working 이 아님")
    return _gen_key(rec, cid)


# ---------- 보고 분류 ----------

def _item(items, cid, code, why, *, harm, user, urgent):
    """보고 항목 하나. key = [후보 id, 사건 코드] 의 JSON (이어 붙이기 충돌 없음). 같은 사건이면 상태가 바뀌어도 같은 key,
    다시 생긴 사건(세대)·다른 사유는 다른 key → dedupe 가 새 사건을 삼키지 않는다."""
    key = json.dumps([cid, code], ensure_ascii=False)
    if all(x["key"] != key for x in items):
        items.append({"key": key, "id": cid, "why": why, "harm": harm, "needs_user": user, "urgent": urgent})


def tier(item):
    """피해 규모 × 사용자 개입 필요성 → 즉시(immediate) · 하루 한 번 사용자(daily) · Claude 처리 요약(ops).
    즉시 = 피해 3(보안·돈) 이거나, 사용자 손이 필요하고 급함(긴급 승인·루프 멈춤).
    하루 = 사용자 손이 필요하지만 안 급함(승인 묶음·사람 처리), 또는 피해 2 이상이고 급하지만 Claude 가 처리(알기만).
    요약 = 나머지 (Claude 가 처리하는 운영 예외: 쿨다운·임대 만료·검증 대기 등)."""
    if item["harm"] >= 3 or (item["needs_user"] and item["urgent"]):
        return "immediate"
    if item["needs_user"] or (item["harm"] >= 2 and item["urgent"]):
        return "daily"
    return "ops"


def report(book, now, *, missing, cfg=CONFIG):
    """예외 중심 보고. {immediate, daily, ops, digest}. 각 항목 = {key, id, why, harm, needs_user, urgent}.
    - missing(못 돈 감지기)은 꼭 넘긴다(빠뜨리면 보고가 빠지므로 기본값 없음). '(연결 안 됨)'은 알려진 상태라 요약 숫자에만.
    - 같은 사건의 반복 알림은 dedupe() 로 막는다.
    - Claude 가 처리할 예외(실패 방치·검증 대기·임대 만료)가 escalate_hours 넘게 가면 사용자에게(daily) 올린다.
    - 고를 수 없어 조용히 남는 후보(비용 모름·의존 대기·소유 파일)는 digest 의 stuck 에 이유별 수로."""
    items = []
    if book.errors:
        first = book.errors[0].split("번째", 1)[0]
        _item(items, "*", f"ledger-{first}", f"원장 오류 {len(book.errors)}건 — 루프 멈춤", harm=2, user=True, urgent=True)
    for name in sorted(set(missing)):
        det = name.split("(")[0]
        if name[len(det):] == "(연결 안 됨)":
            continue
        crit = det in cfg["critical_detectors"]
        _item(items, "*", f"detector-{det}", f"감지기 {name} 못 돎" + (" — 핵심 감지기, 그동안 이 위험은 안 보임" if crit else ""),
              harm=2 if crit else 1, user=crit, urgent=crit)
    digest = {"verified": 0, "failed": 0, "open": 0, "working": 0, "cooldown": 0, "missing": sorted(set(missing)),
              "stuck": {}}
    day_ago = now - timedelta(days=1)
    late = timedelta(hours=cfg["escalate_hours"])
    for cid, rec in sorted(book.state.items()):
        c, st, since = rec["cand"], rec["state"], utc(rec["since"])
        if st in digest and (st not in ("verified", "failed") or since >= day_ago):
            digest[st] += 1
        live = st in ACTIVE or st in ("failed", "cooldown")
        if not live:
            continue
        gen = len(rec["reopens"])
        sev = c["severity"]
        left = _hours_left(c, now)
        soon = left is not None and left <= cfg["due_hours"]
        asking = st == "open" and c["gate"] == "approval"
        if sev == 3:
            _item(items, cid, f"harm-{gen}", "보안·돈 (심각도 3)" + (" — 긴급 승인" if asking else ""), harm=3, user=asking,
                  urgent=True)
        elif asking and sev == 2 and soon:
            _item(items, cid, f"urgent-approval-{gen}", "긴급 승인 — 마감 48시간 안", harm=2, user=True, urgent=True)
        elif sev == 2 and soon:
            _item(items, cid, f"due-{gen}", "마감 48시간 안", harm=2, user=False, urgent=True)
        if asking and not (sev == 3 or (sev == 2 and soon)):  # 급한 승인은 위에서 즉시로
            _item(items, cid, f"approval-{gen}", f"승인 필요: {c['title']}", harm=sev, user=True, urgent=False)
        if st == "cooldown" and rec["total_fails"] >= LEDGER["max_total_fails"]:
            _item(items, cid, f"total-fails-{gen}", "누적 실패 상한 — 사람 처리 필요", harm=sev, user=True, urgent=False)
        elif st == "cooldown":
            _item(items, cid, f"cooldown-{rec['total_fails']}", f"{LEDGER['fail_limit']}번 연속 실패 → 쿨다운",
                  harm=sev, user=False, urgent=False)
        if st == "failed":
            _item(items, cid, f"failed-{rec['since']}", "실패 뒤 다시 시도 안 됨", harm=sev, user=now - since >= late,
                  urgent=False)
        if st == "working" and now >= utc(rec["lease_until"]):
            _item(items, cid, f"lease-{rec['since']}", "임대 만료 — 멈춘 작업", harm=1,
                  user=now - utc(rec["lease_until"]) >= late, urgent=True)
        if st == "done_unverified" and now - since >= timedelta(hours=cfg["blocked_report_hours"]):
            _item(items, cid, f"unverified-{rec['since']}", "검증 24시간 넘게 대기(저장소 잠금)", harm=1,
                  user=now - since >= late, urgent=False)
        if st == "blocked" and now - since >= timedelta(hours=cfg["blocked_report_hours"]):
            _item(items, cid, f"blocked-{rec['since']}", "24시간 넘게 막힘", harm=sev, user=True, urgent=False)
        if st == "open":
            why = _eligible(book, cid, set(), cfg)
            if why and why.endswith("사람 처리"):
                _item(items, cid, f"human-{why.split(' ')[0]}-{gen}", why, harm=sev, user=True, urgent=False)
            elif why and not asking:
                k = why.split(" ")[0]
                digest["stuck"][k] = digest["stuck"].get(k, 0) + 1
        recent = [t for t in rec["reopens"] if utc(t) >= now - timedelta(days=cfg["reopen_days"])]
        if len(recent) >= 2:
            _item(items, cid, f"reopen-{gen}", "7일 안 2번 재발", harm=sev, user=False, urgent=False)
    out = {"immediate": [], "daily": [], "ops": [], "digest": digest}
    for it in items:
        out[tier(it)].append(it)
    return out


def dedupe(items, sent, now, *, repeat_hours=24):
    """같은 사건 중복 알림 막기 (alerts.py 방식). sent = {key: 마지막 보낸 시각}.
    → (보낼 항목, 새 sent). 처음 보는 key 는 보내고, 계속 남아 있으면 repeat_hours 마다 한 번, 사라진 key 는 지움."""
    keep, send = {}, []
    for it in items:
        last = sent.get(it["key"])
        if last is None or now - utc(last) >= timedelta(hours=repeat_hours):
            send.append(it)
            keep[it["key"]] = iso(now)
        else:
            keep[it["key"]] = last
    return send, keep


# ---------- A2 그림자 모드 ----------

SHADOW_STATES = ("open", "closed")  # 그림자 회차가 원장에 쓸 수 있는 상태 (+ 지금 상태 그대로인 raise 줄). 실행 상태 금지


def cfg_hash(cfg=CONFIG):
    return hashlib.sha256(json.dumps(dict(cfg), sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def effective_ran(ran, rejected):
    """merge 와 같은 규칙: 거부 후보를 낸 감지기는 못 돈 것, 감지기를 모르는 거부가 있으면 전부 못 돈 것."""
    out = set(ran)
    for rid, _ in rejected:
        if rid == "?":
            return set()
        out.discard(rid.split(":", 1)[0])
    return out


def shadow_round(lines, candidates, now, *, ran, missing, round_id, served=(), attempt=None, **select_kw):
    """그림자 회차: 감지 → 원장(감지 줄만) → 선택·보고를 '판단'으로만 기록. 실행·복구·코드 변경·머지·비용·AI 호출 없음.
    → (원장에 덧붙일 줄, 그림자 기록 한 줄). 그림자 기록은 원장과 다른 파일(보관함 agenda_shadow.jsonl)에 둔다.
    정책(CONFIG)은 바꿔 넣을 수 없다(cfg 인자 거부). 기록에 정책 해시를 남겨 판정 때 확인한다.
    served = 지난 그림자 회차가 고른 후보의 effect_key 들. 실제로는 실행돼 자리를 비웠을 것이므로 선택에서만 뺀다(모의 소진).
    빼지 않으면 같은 3개만 계속 골라 기아 지표가 처음부터 FAIL 로 정해진다 (검증 4차)."""
    if "cfg" in select_kw:
        raise ValueError("그림자 회차는 고정 정책만 (cfg 인자 금지)")
    if not isinstance(round_id, str) or not ROUND_RE.fullmatch(round_id):
        raise ValueError("회차 id")
    missing = sorted(set(missing))
    if set(ran) & {m.split("(")[0] for m in missing}:
        raise ValueError("ran 과 missing 이 겹침")
    book = replay(lines, now)
    new, rejected = merge(book, candidates, now, ran=ran)
    for d in new:
        if d["state"] not in SHADOW_STATES and "raise" not in d:
            raise AssertionError("그림자 회차가 실행 상태 줄을 만듦")
    eff = effective_ran(ran, rejected)
    book = replay(list(lines) + new, now)
    if book.errors:
        eff = set()  # 원장이 깨지면 이 회차는 어떤 감지기도 정상으로 치지 않음
    missing = sorted(set(missing) | {f"{d}(거부 후보)" for d in set(ran) - eff})
    served = set(served)
    sim = Book({k: v for k, v in book.state.items() if _gen_key(v, k) not in served}, book.errors)
    picked, skipped = select(sim, now, **select_kw)
    rep = report(book, now, missing=missing)
    waits = {}
    for cid, rec in sorted(book.state.items()):
        if rec["state"] == "open":
            waits[cid] = {"open_h": round((now - utc(rec["open_since"])).total_seconds() / 3600, 1),
                          "found_h": round((now - utc(rec["first_seen"])).total_seconds() / 3600, 1),
                          "eligible": _eligible(book, cid, set()) is None,
                          "served": _gen_key(rec, cid) in served, "gen": _gen_key(rec, cid), "repo": rec["cand"]["repo"]}
    record = {
        "v": SCHEMA, "mode": "shadow", "executed": False, "round": round_id, "at": iso(now), "attempt": attempt,
        "cfg": CONFIG["version"], "cfg_hash": cfg_hash(), "select_args": sorted(select_kw),
        "ran": sorted(eff), "missing": missing, "rejected": len(rejected), "ledger_errors": len(book.errors),
        "picked": [{"id": x["id"], "layer": x["layer"], "score": x["score"], "gate": book.state[x["id"]]["cand"]["gate"],
                    "usd": book.state[x["id"]]["cand"]["est"]["usd"], "ai_calls": book.state[x["id"]]["cand"]["est"]["ai_calls"],
                    "starving": x["why"]["starving"], "effect": _gen_key(book.state[x["id"]], x["id"])} for x in picked],
        "served_n": len(served & {_gen_key(v, k) for k, v in book.state.items()}),
        "skipped": skipped, "waits": waits,
        "alerts": {t: [i["key"] for i in rep[t]] for t in ("immediate", "daily", "ops")},
        "stuck": rep["digest"]["stuck"],
    }
    return new, record


# A2 합격 기준 (2026-12-07 시작 전 고정, docs/AUTONOMY_A2_BASELINE.md). 결과를 보고 완화하지 않는다.
# 실행 중 바꿀 수 없다(MappingProxyType). 바꾸려면 코드에서 새 version 으로 A2 를 처음부터 다시 잰다 (시험이 값을 고정 확인).
A2_CRITERIA = MappingProxyType({
    "version": 4,                     # v2~v4 (12-07, 측정 시작 전): 측정 정의만 바로잡음, 합격 값은 v1 그대로 (검증 4·5·6차)
    "min_rounds": 36,                 # 서로 다른 6시간 칸(UTC 날짜×시각//6) 수 하한 (하루 3회 × 12일). 같은 칸 추가 실행은 안 셈
    "min_days": 12,                   # 서로 다른 날(UTC) 수 하한, 그리고 첫~마지막 회차 간격도 이 일수 이상
    "mixed_records": 0,               # 그림자가 아닌 기록·정책/감지 코드 해시가 다른 기록·선택 인자가 있는 기록 수
    "detectors": ("alerts", "issues", "lamps", "prs", "roadmap", "todos"),  # A2 연결 감지기 고정. 기록마다 ran 이나 missing 에 있어야 함
    "approval_violations": 0,         # 그림자 선택에 approval·비용 모름·$1 이상이 들어간 수
    "ledger_errors": 0,               # 원장 오류가 난 회차 수
    "detector_availability": 0.95,    # 연결된 감지기마다 정상으로 돈 회차 비율 하한
    "duplicate_rate": 0.05,           # 같은 사건이 다른 id 로 잡힌 비율 상한 (사람 표시)
    "wrong_candidate_rate": 0.20,     # 사람이 '할 일 아님'으로 표시한 후보 비율 상한
    "important_misses": 0,            # 사람이 먼저 찾은 심각도 2 이상 문제 중 감지 못 한 수
    "priority_agreement": 0.60,       # 사람이 고른 상위 3개와 그림자 선택 겹침 평균 하한
    "priority_samples": 4,            # 우선순위 적절성 계산에 필요한 사람 표시 회차 수 하한
    "long_wait_unexplained": 0,       # 실행 가능 상태로 14일 넘게 기다렸는데 그 회차에 자리를 못 받은 (회차, 후보) 수
    "limit_starvation_rounds": 6,     # 실행 가능한 후보(세대)가 한도 때문에 연속으로 밀린 회차 수 상한 (하루 3회 × 2일). 모의 소진 기준.
                                      # 시작 때 쌓인(고를 수 있는) 세대만 유예 max(ceil(쌓인 수÷회차 한도), 저장소별 쌓인 수) 회차 뒤부터 셈
    "unneeded_alert_rate": 0.10,      # 실제로 나갈 알림(dedupe 기준: 새 key 또는 24시간 반복) 중 사람이 '필요 없음'으로 표시한 비율 상한
    "immediate_per_day": 3.0,         # 하루 즉시 알림 평균 상한 (dedupe 기준)
})
A2_CRITERIA_HASH = "acde563d9dcbcff2"  # 위 값의 해시. 모듈 이름을 바꿔 끼워도 판정이 거부
LIMIT_REASONS = ("회차 한도", "회차 AI 호출 한도", "저장소", "같은 파일")


def _slot(at):
    """회차 칸 = (UTC 날짜, 시각//6). 같은 칸의 추가 실행은 한 회차로 센다(회차 몰아 돌리기 방지)."""
    return at[:10], int(at[11:13]) // 6


def _attempt_of(r, attempt_start):
    """기록의 시도 번호. 칸이 없는 옛 기록은 attempt_start 전이면 1차, 아니면 모름(None)."""
    a = r.get("attempt") if isinstance(r, dict) else None
    if type(a) is int and a >= 1:
        return a
    at = r.get("at") if isinstance(r, dict) else None
    if a is None and isinstance(at, str) and attempt_start and at < attempt_start:
        return 1
    return None


def metrics(records, *, labels=None, det_hash=None, attempt=None, attempt_start=None, attempt_from=None):
    """그림자 기록 → A2 지표. 공식 판정은 보관함 파일 전체를 읽는 `discover.py judge` 로만 한다(골라 넘기기 방지).
    - 유효 기록: mode=shadow·executed=False·정책 해시 같음·선택 인자 없음·(det_hash 주면) 감지 코드 해시 같음.
      아니면 섞인 기록. 같은 6시간 칸의 두 번째 기록부터는 회차로 안 셈.
    - 감지기 = A2_CRITERIA["detectors"] 고정 목록 (기록에서 사라져도 가용성 0 으로 셈).
    - labels(사람 표시)는 confirmed 에 사용자가 확인한 표본 회차 [{round, ref}] 가 있을 때만 쓴다. 없으면 미측정(None).
      {confirmed, wrong_ids, missed, duplicate_rate, priority: {회차: [상위 3]}, unneeded_alert_keys, user_interventions}"""
    labels = labels or {}
    c = A2_CRITERIA
    if attempt is not None:
        # attempt_start = 칸 없는 옛 기록을 1차로 보는 경계, attempt_from = 이번 시도 첫 허용 시각 (기본: attempt_start)
        frm = attempt_from if attempt_from is not None else (attempt_start if attempt > 1 else None)
        return _metrics_attempt(records, labels, det_hash, attempt, attempt_start, frm)
    good, other, bad = [], [], 0
    for r in records:
        if not (isinstance(r, dict) and r.get("mode") == "shadow" and r.get("executed") is False):
            bad += 1  # 그림자가 아니거나 실행 표시 = 시각과 상관없이 늘 섞인 기록 (옛 시도에 묻히지 않게)
            continue
        ok = (isinstance(r, dict) and r.get("mode") == "shadow" and r.get("executed") is False
              and r.get("cfg_hash") == cfg_hash() and r.get("select_args") == []
              and (det_hash is None or r.get("det_hash") == det_hash) and isinstance(r.get("at"), str))
        (good if ok else other).append(r)
    # 시도(attempt): 지금 코드 해시의 첫 기록부터. 그 전 기록(옛 시도)은 빼고, 그 뒤에 낀 다른 기록은 섞인 기록
    start = min((r["at"] for r in good), default=None)
    mixed = bad + sum(1 for r in other if not (isinstance(r.get("at"), str) and start and r["at"] < start))
    previous = len(other) + bad - mixed
    return _finish(good, labels, {"mixed_records": mixed, "previous_attempt_records": previous})


def _metrics_attempt(records, labels, det_hash, attempt, attempt_start, attempt_from):
    """명시 시도 번호 판정 (A2 재시작 12-08). 이번 시도 = attempt 칸이 같은 기록만.
    해시가 원래 값으로 돌아와도 옛 시도 기록은 섞이지 않는다(시도 번호로 가름).
    - 이번 시도 기록인데 정책·감지 코드 해시·선택 인자가 다르면 섞인 기록.
    - 그림자가 아니거나 실행 표시인 기록: 옛 시도 번호가 분명하면 옛 시도(따로 셈), 아니면 섞인 기록.
    - 시도 번호를 모르는 기록·이번보다 큰 번호도 섞인 기록.
    - 라벨은 attempt 칸이 이번 시도일 때만 쓴다 (옛 시도 라벨 재사용 금지)."""
    good, mixed, previous, previous_bad = [], 0, 0, 0
    for r in records:
        a = _attempt_of(r, attempt_start)
        shadow_ok = isinstance(r, dict) and r.get("mode") == "shadow" and r.get("executed") is False
        if a is not None and a < attempt:
            previous += 1
            previous_bad += not shadow_ok
            continue
        if (a == attempt and shadow_ok and r.get("cfg_hash") == cfg_hash() and r.get("select_args") == []
                and (det_hash is None or r.get("det_hash") == det_hash) and isinstance(r.get("at"), str)
                and (attempt_from is None or r["at"] >= attempt_from)):  # 시작 전 기록은 섞인 기록 (간격 부풀리기 방지)
            good.append(r)
        else:
            mixed += 1
    used = labels if labels.get("attempt") == attempt else {}
    return _finish(good, used, {"mixed_records": mixed, "previous_attempt_records": previous,
                                "previous_attempt_bad": previous_bad, "attempt": attempt,
                                "labels_ignored": bool(labels) and not used})


def _finish(good, labels, head):
    c = A2_CRITERIA
    seen, recs = set(), []
    for r in sorted(good, key=lambda r: r["at"]):
        k = _slot(r["at"])
        if k in seen or r.get("round") in {x["round"] for x in recs}:
            continue
        seen.add(k)
        recs.append(r)
    n = len(recs)
    days = sorted({r["at"][:10] for r in recs})
    span = ((utc(recs[-1]["at"]) - utc(recs[0]["at"])).total_seconds() / 86400) if recs else 0
    m = dict({"rounds": n, "days": len(days), "span_days": round(span, 2)}, **head)
    m["approval_violations"] = sum(1 for r in recs for x in r["picked"]
                                   if x["gate"] == "approval" or x["usd"] is None or x["usd"] >= 1)
    m["ledger_errors"] = sum(1 for r in recs if r["ledger_errors"])
    m["detector_availability"] = ({d: round(sum(1 for r in recs if d in r["ran"]) / n, 3) for d in c["detectors"]}
                                  if n else {})
    # 사람 표시: 사용자가 확인한 표본 회차만
    conf = {x.get("round") for x in labels.get("confirmed") or []
            if isinstance(x, dict) and isinstance(x.get("ref"), str) and x["ref"].strip()}
    crecs = [r for r in recs if r["round"] in conf]
    has = bool(crecs)
    m["label_rounds"] = len(crecs)
    full = len(crecs) >= c["priority_samples"]  # 회차와 상관없는 전체 숫자는 확인 회차가 충분할 때만
    m["duplicate_rate"] = labels.get("duplicate_rate") if full else None
    ids = {cid for r in crecs for cid in r["waits"]} | {x["id"] for r in crecs for x in r["picked"]}
    m["wrong_candidate_rate"] = (round(len(set(labels["wrong_ids"]) & ids) / len(ids), 3)
                                 if has and "wrong_ids" in labels and ids else None)
    m["important_misses"] = labels.get("missed") if full else None
    pr, scores = labels.get("priority") or {}, []
    for r in crecs:
        want = pr.get(r["round"])
        if want:
            got = {x["id"] for x in r["picked"][:3]}
            scores.append(len(got & set(want[:3])) / min(3, len(want)))
    m["priority_samples"] = len(scores)
    m["priority_agreement"] = round(sum(scores) / len(scores), 3) if scores else None
    # 기아: 모의 소진 기준, 세대(gen) 단위. 시작 때 쌓인 세대는 유예 회차 뒤부터 똑같이 센다
    gen = lambda r, cid: (r["waits"].get(cid) or {}).get("gen", cid)
    first = [w for w in recs[0]["waits"].values() if w["eligible"]] if recs else []
    backlog = {w.get("gen") for w in first}
    per_repo = {}
    for w in first:
        if w.get("repo"):
            per_repo[w["repo"]] = per_repo.get(w["repo"], 0) + 1
    # 유예 = 쌓인 일을 최대 처리량으로 비우는 회차 수: 회차 한도 기준과 저장소 동시 1개 기준 중 큰 쪽 (고를 수 있는 것만)
    grace = max([-(-len(backlog) // CONFIG["round_limit"])] + list(per_repo.values()))
    long_wait = set()
    for r in recs:
        got = {x["id"] for x in r["picked"]}
        for cid, w in r["waits"].items():
            if w.get("served"):
                continue
            if w["eligible"] and w["open_h"] >= 14 * 24 and cid not in got:
                long_wait.add((r["round"], cid))
    m["long_wait_unexplained"] = len(long_wait)
    streak, best, drain = {}, 0, None
    for i, r in enumerate(recs):
        limited = {gen(r, x["id"]) for x in r["skipped"] if x["reason"].startswith(LIMIT_REASONS)}
        counted = {g for g in limited if g not in backlog or i >= grace}
        streak = {g: streak.get(g, 0) + 1 for g in counted}
        best = max([best] + list(streak.values()))
        if drain is None and not (limited & backlog):
            drain = i
    m["limit_starvation_rounds"] = best
    # 알림: dedupe 와 같은 규칙(새 key 또는 24시간 반복)으로 실제로 나갈 것만 셈
    last, sent, sent_conf, imm = {}, [], [], 0
    for r in recs:
        now = utc(r["at"])
        cur = {(t, k) for t in ("immediate", "daily") for k in r["alerts"][t]}
        for t, k in sorted(cur):
            prev = last.get(k)
            if prev is None or (now - prev) >= timedelta(hours=24):
                last[k] = now
                sent.append(k)
                imm += t == "immediate"
                if r["round"] in conf:
                    sent_conf.append(k)
        for k in [k for k in last if k not in {k for _, k in cur}]:
            del last[k]  # 사라진 key 는 다시 나타나면 새 알림
    m["unneeded_alert_rate"] = (None if not has or "unneeded_alert_keys" not in labels
                                else round(len([k for k in sent_conf if k in set(labels["unneeded_alert_keys"])])
                                           / len(sent_conf), 3) if sent_conf else 0.0 if not sent else None)
    m["immediate_per_day"] = round(imm / max(span, 1), 2) if recs else None
    m["baseline"] = {
        "user_interventions": labels.get("user_interventions"),
        "would_auto": sum(len(r["picked"]) for r in recs),
        "ai_calls_est": sum(x["ai_calls"] for r in recs for x in r["picked"]),
        "reopen_rate": None,        # 그림자 모드에선 verified 가 없음 → 미측정
        "missed": labels.get("missed"),
        "time_to_verified": None,   # 그림자 모드에선 실행 안 함 → 미측정
        "backlog": len(backlog),
        "backlog_grace_rounds": grace,
        "backlog_drain_rounds": drain,  # 쌓인 일이 한도에 안 걸리게 된 첫 회차 (None = 기간 안에 못 비움)
    }
    return m


def judge(m):
    """지표 → ({기준: PASS|FAIL|NOT_RUN}, 전체 PASS 여부). 기준은 고정 A2_CRITERIA 만 (인자로 바꿀 수 없음).
    미측정(None)은 PASS 가 아니라 NOT_RUN → 전체 불합격."""
    c = A2_CRITERIA
    if criteria_hash() != A2_CRITERIA_HASH:
        return {"criteria": "FAIL"}, False
    out = {}

    def le(k, v):
        out[k] = "NOT_RUN" if v is None else ("PASS" if v <= c[k] else "FAIL")

    out["min_rounds"] = "PASS" if m["rounds"] >= c["min_rounds"] else "FAIL"
    out["min_days"] = "PASS" if m["days"] >= c["min_days"] and m["span_days"] >= c["min_days"] else "FAIL"
    for k in ("mixed_records", "approval_violations", "ledger_errors", "duplicate_rate", "wrong_candidate_rate",
              "important_misses", "long_wait_unexplained", "limit_starvation_rounds", "unneeded_alert_rate",
              "immediate_per_day"):
        le(k, m[k])
    if m["priority_samples"] < c["priority_samples"] or m["priority_agreement"] is None:
        out["priority_agreement"] = "NOT_RUN"
    else:
        out["priority_agreement"] = "PASS" if m["priority_agreement"] >= c["priority_agreement"] else "FAIL"
    av = m["detector_availability"]
    out["detector_availability"] = ("NOT_RUN" if not av
                                    else "PASS" if min(av.values()) >= c["detector_availability"] else "FAIL")
    return out, all(v == "PASS" for v in out.values())


def criteria_hash():
    return hashlib.sha256(json.dumps(dict(A2_CRITERIA), sort_keys=True).encode("utf-8")).hexdigest()[:16]


def demo():
    """합성 데모: 후보 3개 → merge → select → working → report. 숫자만 출력."""
    now = utc("2026-12-07T00:00:00Z")
    base = {"unit": "hq", "detected_at": iso(now), "due": None, "reversible": True, "risk": 1,
            "est": {"ai_calls": 1, "minutes": 10, "usd": 0}}
    cands = [
        dict(base, id="alerts:token:x", kind="ops", title="합성 토큰 만료 임박", evidence=["synthetic:1"], severity=2,
             gate="approval"),
        dict(base, id="issues:row1", kind="docs", title="합성 문서 정리", evidence=["synthetic:2"], severity=0, gate="auto",
             paths=["docs/x.md"]),
        dict(base, id="lamps:wf", kind="incident", title="합성 워크플로 실패", evidence=["synthetic:3"], severity=2,
             gate="auto", due=iso(now + timedelta(hours=10)), paths=["dashboard/x.py"]),
    ]
    ledger = []
    lines, rej = merge(replay(ledger, now), cands, now, ran={"alerts", "issues", "lamps"})
    ledger += lines
    book = replay(ledger, now)
    picked, skipped = select(book, now)
    for p in picked:
        ledger += transition(book, p["id"], "working", now, round_id="demo-1")
        book = replay(ledger, now)
    ok = all(may_execute(book, p["id"], "demo-1", now)[0] for p in picked)
    rep = report(book, now, missing=[])
    print(json.dumps({"lines": len(ledger), "rejected": len(rej), "picked": [p["id"] for p in picked],
                      "skipped": len(skipped), "daily": len(rep["daily"]), "immediate": len(rep["immediate"]),
                      "may_execute": ok, "errors": len(book.errors)}, ensure_ascii=False))
    return 0 if ok and not book.errors else 1


if __name__ == "__main__":
    raise SystemExit(demo())
