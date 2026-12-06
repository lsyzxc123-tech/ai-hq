"""자율 운영 루프 A1: 업무 후보 검사·중복 제거·점수·선택·상태 전이·예외 보고 (합성, 순수 함수).

설계: docs/AUTONOMY_LOOP.md. 이 모듈은 I/O·네트워크·AI 호출이 없다. 저장(보관함 agenda.jsonl)과 실행(예약 회차,
나중에 hq_core 큐)은 호출하는 쪽이 한다. A1 에서는 어디에도 쓰지 않는다(운영 활성화 아님).

원장 = 덧붙이기 전용 줄 목록. 한 후보의 현재 상태 = 그 id 의 마지막 유효 줄.
- 원장에 잘못된 줄(모양·전이·시각·검증 수준 오류)이 하나라도 있으면 select 는 아무것도 고르지 않는다(fail closed).
  복구는 사람이 한다: 원장을 그대로 두고 잘못된 줄 번호를 확인 → 원인 기록 → 새 원장 파일로 옮김(5절 설계 문서).
- 원장 규칙 값(LEDGER)은 코드에 고정한다. 바꾸면 SCHEMA 를 올린다(옛 줄을 새 규칙으로 다시 읽지 않게).
- 후보의 엄격함(severity·gate·risk·검증 수준)은 한 id 안에서 내려가지 않는다(단조 증가).
"""

import json
import posixpath
import re
import unicodedata
from collections import namedtuple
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
LEDGER = {
    "fail_limit": 2,          # 연속 실패 2번 → 쿨다운
    "cooldown_hours": 72,
    "max_total_fails": 4,     # 누적 실패 상한. 넘으면 쿨다운이 끝나도 다시 열지 않음 → 사람 처리
    "max_bounces": 3,         # blocked → open·closed 반복 상한. 넘으면 고르지 않음 → 사람 처리
    "max_reopens": 4,         # 다시 생김 누적 상한. 넘으면 고르지 않음 → 사람 처리
    "lease_minutes": 45,      # 한 회차가 working 을 잡는 시간. 지나면 '멈춤' 보고
    "future_skew_minutes": 5, # now 보다 이만큼 넘게 미래인 줄은 오류
}
# 검증 증거 접두어. 수준마다 이 중 하나 이상이 있어야 한다 (자기 신고를 줄이는 최소 형식).
EVIDENCE_PREFIX = {"V0": ("ci:", "test:"), "V1": ("run:", "check:"), "V2": ("review:",)}
# 점수·선택·보고 정책 (A2 그림자 기준선으로 검증한 뒤에만 조정. 바꾸면 version 을 올림)
CONFIG = {
    "version": 1,
    "due_hours": 48,
    "round_limit": 3,          # 동시에 working 인 후보 상한 (회차 한도)
    "round_ai_calls": 6,
    "aging_days": 7,           # 기다린 7일마다 긴급도 +1 (최대 4) — 비싼 일이 굶지 않게
    "starve_days": 14,         # 이만큼 기다린 후보가 있으면 회차마다 1자리를 먼저 줌
    "reopen_days": 7,
    "blocked_report_hours": 24,
    "critical_detectors": ["alerts", "security"],  # 이 감지기가 못 돌면 즉시 보고
    "v2_kinds": ["hq_core", "security", "approval_path", "money"],
    "v1_kinds": ["incident", "recovery", "ops"],
}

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
                "cooldown_until": None, "since": iso(at), "since_any": iso(at), "first_seen": iso(at),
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
    impact = min(5, 1 + min(blocks, 2) + (2 if current_stage else 0) + (1 if reduces_user else 0))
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
    age_days = max(0, (now - utc(rec["first_seen"])).days)
    urgency = max(urgency, min(4, 1 + age_days // cfg["aging_days"]))
    usd = c["est"]["usd"]
    cost = 5 if usd is None or usd >= 1 else max(_bucket(c["est"]["ai_calls"], (0, 1, 3, 9)),
                                                 _bucket(c["est"]["minutes"], (5, 15, 30, 60)))
    value = (1000 * impact * urgency) // (cost + c["risk"])
    return layer, value, {"impact": impact, "urgency": urgency, "age_days": age_days, "cost": cost,
                          "risk": c["risk"], "layer": layer, "cfg": cfg["version"]}


def _overlap(paths, owned):
    for p in paths:
        for o in owned:
            a, b = p.rstrip("/"), o.rstrip("/")
            if a == b or a.startswith(b + "/") or b.startswith(a + "/"):
                return True
    return False


def _eligible(book, cid, foreign):
    """고를 수 있는지 (실행 직전 재확인에도 씀). None = 됨, 아니면 이유."""
    rec = book.state[cid]
    c = rec["cand"]
    if c["gate"] == "approval":
        return "승인 필요 — 승인 묶음"
    if c["est"]["usd"] is None:
        return "비용 모름"
    if rec["bounces"] >= LEDGER["max_bounces"]:
        return "반복 막힘 — 사람 처리"
    if len(rec["reopens"]) >= LEDGER["max_reopens"]:
        return "반복 재발 — 사람 처리"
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
    slots = cfg["round_limit"] - sum(r["state"] == "working" for r in inflight)
    blocks = {}
    for r in book.state.values():
        if r["state"] in ACTIVE:
            for d in r["cand"]["depends_on"]:
                blocks[d] = blocks.get(d, 0) + 1
    ranked, skipped = [], []
    for cid, rec in book.state.items():
        if rec["state"] != "open":
            continue
        why = _eligible(book, cid, foreign)
        if why:
            skipped.append({"id": cid, "reason": why})
            continue
        layer, value, detail = score(rec, now, blocks=blocks.get(cid, 0),
                                     current_stage=rec["cand"]["unit"] in current_stage_units,
                                     reduces_user=cid in reduces_user_ids, cfg=cfg)
        ranked.append((layer, -value, rec["first_seen"], cid, detail))
    ranked.sort()
    # 기아 방지: starve_days 넘게 기다린 후보 중 가장 오래된 것을 맨 앞 자리로
    starving = sorted((r for r in ranked if (now - utc(r[2])).days >= cfg["starve_days"]), key=lambda r: (r[2], r[3]))
    if starving and starving[0][0] > 1:  # 층 0(보안·돈)·1(마감) 다음 자리로 — 그보다 앞서지 않음
        ranked.remove(starving[0])
        at = sum(1 for r in ranked if r[0] <= 1)
        ranked.insert(at, starving[0])
    picked, calls, repos, paths = [], 0, set(busy_repos), set(busy_paths)
    for layer, neg, _, cid, detail in ranked:
        c = book.state[cid]["cand"]
        reason = None
        if len(picked) >= max(slots, 0):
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
        picked.append({"id": cid, "layer": layer, "score": -neg, "why": detail})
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
    why = _eligible(book, cid, {_path(p) for p in foreign_paths})
    return (why is None), (why or "됨")


# ---------- 보고 분류 ----------

def report(book, now, *, missing, cfg=CONFIG):
    """예외 중심 보고. immediate(즉시) · bundle(하루 승인 묶음) · digest(하루 요약).
    - 즉시 = 실제 피해·긴급성: 심각도 3, 심각도 2 + 마감 48시간, 긴급 승인, 반복 실패·멈춤·막힘·재발, 원장 오류, 핵심 감지기 못 돎.
    - 한 후보에 이유가 여럿이면 이유마다 한 줄, key 도 이유마다 (중복 알림 막기는 호출자 — alerts.py 방식). 이유가 바뀌면 새 key.
    - missing(못 돈 감지기)은 꼭 넘긴다(빠뜨리면 보고가 빠지므로 기본값 없음).
    - 고를 수 없어 조용히 남는 후보(비용 모름·의존 대기·소유 파일)는 digest 의 stuck 에 이유별 수로."""
    immediate, bundle = [], []

    def hit(cid, code, why):
        immediate.append({"key": f"{cid}:{code}", "id": cid, "why": why})

    if book.errors:
        hit("*", "ledger", f"원장 오류 {len(book.errors)}건 — 루프 멈춤")
    for name in sorted(set(missing)):
        if name.split("(")[0] in cfg["critical_detectors"]:
            hit("*", f"detector-{name.split('(')[0]}", f"감지기 {name} 못 돎")
    digest = {"verified": 0, "failed": 0, "open": 0, "working": 0, "cooldown": 0, "missing": sorted(set(missing)),
              "stuck": {}}
    day_ago = now - timedelta(days=1)
    for cid, rec in sorted(book.state.items()):
        c, st, since = rec["cand"], rec["state"], utc(rec["since"])
        if st in digest and (st not in ("verified", "failed") or since >= day_ago):
            digest[st] += 1
        live = st in ACTIVE or st in ("failed", "cooldown")
        left = _hours_left(c, now)
        soon = left is not None and left <= cfg["due_hours"]
        asking = st == "open" and c["gate"] == "approval"
        urgent = live and (c["severity"] == 3 or (c["severity"] == 2 and soon))
        if urgent:
            base = "보안·돈 (심각도 3)" if c["severity"] == 3 else "마감 48시간 안"
            hit(cid, f"{st}-urgent", ("긴급 승인 — " if asking else "") + base)
        if st == "cooldown":
            if rec["total_fails"] >= LEDGER["max_total_fails"]:
                hit(cid, "total-fails", "누적 실패 상한 — 사람 처리 필요")
            else:
                hit(cid, f"cooldown-{rec['total_fails']}", f"{LEDGER['fail_limit']}번 연속 실패 → 쿨다운")
        if st == "working" and now >= utc(rec["lease_until"]):
            hit(cid, f"lease-{rec['round']}", "임대 만료 — 멈춘 작업")
        if st == "done_unverified" and now - since >= timedelta(hours=cfg["blocked_report_hours"]):
            hit(cid, "unverified", "검증 24시간 넘게 대기")
        if st == "blocked" and now - since >= timedelta(hours=cfg["blocked_report_hours"]):
            hit(cid, f"blocked-{rec['since']}", "24시간 넘게 막힘")
        if st == "open":
            why = _eligible(book, cid, set())
            if why and why.endswith("사람 처리"):
                hit(cid, "human", why)
            elif why and not asking:
                k = why.split(" ")[0]
                digest["stuck"][k] = digest["stuck"].get(k, 0) + 1
        recent = [t for t in rec["reopens"] if utc(t) >= now - timedelta(days=cfg["reopen_days"])]
        if live and len(recent) >= 2:
            hit(cid, f"reopen-{len(rec['reopens'])}", "7일 안 2번 재발")
        if asking and not urgent:
            bundle.append({"id": cid, "title": c["title"], "evidence": c["evidence"][0]})
    return {"immediate": immediate, "bundle": bundle, "digest": digest}


def demo():
    """합성 데모: 후보 3개 → merge → select → working → report. 숫자만 출력."""
    now = utc("2026-12-07T00:00:00Z")
    base = {"unit": "hq", "detected_at": iso(now), "due": None, "reversible": True, "risk": 1,
            "est": {"ai_calls": 1, "minutes": 10, "usd": 0}}
    cands = [
        dict(base, id="alerts:token:x", kind="ops", title="합성 토큰 만료 임박", evidence=["synthetic:1"], severity=2,
             gate="approval"),
        dict(base, id="issues:row1", kind="docs", title="합성 문서 정리", evidence=["synthetic:2"], severity=0, gate="auto"),
        dict(base, id="lamps:wf", kind="incident", title="합성 워크플로 실패", evidence=["synthetic:3"], severity=2,
             gate="auto", due=iso(now + timedelta(hours=10))),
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
                      "skipped": len(skipped), "bundle": len(rep["bundle"]), "immediate": len(rep["immediate"]),
                      "may_execute": ok, "errors": len(book.errors)}, ensure_ascii=False))
    return 0 if ok and not book.errors else 1


if __name__ == "__main__":
    raise SystemExit(demo())
