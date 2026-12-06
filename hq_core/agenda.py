"""자율 운영 루프 A1: 업무 후보 검사·중복 제거·점수·선택·상태 전이 (합성, 순수 함수).

설계: docs/AUTONOMY_LOOP.md. 이 모듈은 I/O·네트워크·AI 호출이 없다. 저장(보관함 agenda.jsonl)과
실행(예약 회차, 나중에 hq_core 큐)은 호출하는 쪽이 한다. A1 에서는 어디에도 쓰지 않는다(운영 활성화 아님).

원장 = 덧붙이기 전용 줄 목록. 한 후보의 현재 상태 = 그 id 의 마지막 유효 줄.
원장에 잘못된 줄(모양·전이 오류)이 하나라도 있으면 select 는 아무것도 고르지 않는다(fail closed).
"""

import json
import re
from datetime import datetime, timedelta, timezone

SCHEMA = 1
GATES = ("auto", "pr", "approval")
RISK = {"auto": 1, "pr": 2, "approval": 3}
LEVELS = ("V0", "V1", "V2")
ACTIVE = ("open", "working", "done_unverified", "blocked")
# 상태 전이표. reopen·cooldown 해제·closed 는 merge 가 만든다.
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

CONFIG = {
    "version": 1,
    "due_hours": 48,            # 이 안이면 마감 층
    "round_limit": 3,           # 한 회차에 집는 후보 수 (지시 처리와 같음)
    "round_ai_calls": 6,        # 한 회차 AI 호출 상한 (추정치 합)
    "cooldown_hours": 72,       # 2번 실패 뒤 쉬는 시간
    "fail_limit": 2,
    "reopen_days": 7,           # 이 안에 reopen 2번이면 severity +1, 즉시 보고
    "blocked_report_hours": 24,
    "v2_kinds": ["hq_core", "security", "approval_path", "money"],
    "v1_kinds": ["incident", "recovery", "ops"],
}

ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}:[^\s]{1,200}$")
NAME_RE = re.compile(r"^[a-z][a-z0-9_.\-]{0,63}$")
CTRL_RE = re.compile(r"[\x00-\x1f\x7f​-‏‪-‮⁦-⁩﻿]")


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
    if isinstance(v, bool) or not isinstance(v, int) or not low <= v <= high:
        raise ValueError(f"{name}: {low}~{high} 정수")
    return v


def _text(v, limit, name):
    if not isinstance(v, str) or not v.strip() or len(v) > limit or CTRL_RE.search(v):
        raise ValueError(f"{name}: 한 줄 {limit}자 이내, 제어·숨은 글자 금지")
    return v.strip()


def check(c):
    """후보 하나를 검사해 정규화한 새 dict 를 돌려준다. 틀리면 ValueError.
    되돌릴 수 없는 일은 gate 를 approval 로 올린다(더 엄격한 쪽)."""
    if not isinstance(c, dict):
        raise ValueError("후보는 dict")
    allowed = {"id", "unit", "kind", "title", "evidence", "detected_at", "due", "severity", "gate",
               "reversible", "est", "depends_on", "repo", "paths"}
    extra = set(c) - allowed
    if extra:
        raise ValueError(f"모르는 칸: {sorted(extra)}")
    if not isinstance(c.get("id"), str) or not ID_RE.match(c["id"]):
        raise ValueError("id: '<감지기>:<대상>' 모양")
    for k in ("unit", "kind"):
        if not isinstance(c.get(k), str) or not NAME_RE.match(c[k]):
            raise ValueError(f"{k}: 소문자 이름")
    ev = c.get("evidence")
    if not isinstance(ev, list) or not ev or len(ev) > 10:
        raise ValueError("evidence: 근거 1~10개 (근거 없는 후보는 버림)")
    gate = c.get("gate")
    if gate not in GATES:
        raise ValueError("gate: auto|pr|approval")
    if not isinstance(c.get("reversible"), bool):
        raise ValueError("reversible: true|false")
    est = c.get("est")
    if not isinstance(est, dict) or set(est) != {"ai_calls", "minutes", "usd"}:
        raise ValueError("est: {ai_calls, minutes, usd}")
    usd = est["usd"]
    if usd is not None and (isinstance(usd, bool) or not isinstance(usd, (int, float)) or not 0 <= usd < 1e6
                            or usd != usd):
        raise ValueError("est.usd: 0 이상 숫자 또는 null(모름)")
    deps = c.get("depends_on", [])
    if not isinstance(deps, list) or len(deps) > 20 or any(not isinstance(d, str) or not ID_RE.match(d) for d in deps):
        raise ValueError("depends_on: 후보 id 목록")
    if c["id"] in deps:
        raise ValueError("depends_on: 자기 자신")
    paths = c.get("paths", [])
    if not isinstance(paths, list) or len(paths) > 50 or any(
            not isinstance(p, str) or not p or len(p) > 200 or p.startswith("/") or ".." in p.split("/") for p in paths):
        raise ValueError("paths: 저장소 안 상대 경로 목록")
    repo = c.get("repo")
    if repo is not None and (not isinstance(repo, str) or not NAME_RE.match(repo)):
        raise ValueError("repo: 저장소 이름")
    out = {
        "id": c["id"], "unit": c["unit"], "kind": c["kind"],
        "title": _text(c.get("title"), 120, "title"),
        "evidence": [_text(e, 300, "evidence") for e in ev],
        "detected_at": iso(utc(c.get("detected_at"))),
        "due": None if c.get("due") is None else iso(utc(c["due"])),
        "severity": _int(c.get("severity"), 0, 3, "severity"),
        "gate": gate if c["reversible"] else "approval",
        "reversible": c["reversible"],
        "est": {"ai_calls": _int(est["ai_calls"], 0, 100, "est.ai_calls"),
                "minutes": _int(est["minutes"], 0, 10000, "est.minutes"),
                "usd": usd},
        "depends_on": sorted(set(deps)),
        "repo": repo,
        "paths": sorted(set(paths)),
    }
    return out


def required_level(c, cfg=CONFIG):
    """후보에 필요한 검증 수준. 보안·돈(severity 3)·핵심 종류는 V2, 운영·복구는 V1, 나머지 V0."""
    if c["severity"] == 3 or c["kind"] in cfg["v2_kinds"]:
        return "V2"
    if c["kind"] in cfg["v1_kinds"]:
        return "V1"
    return "V0"


# ---------- 원장 ----------

def _line(cid, state, now, **extra):
    d = {"v": SCHEMA, "id": cid, "at": iso(now), "state": state}
    d.update({k: v for k, v in extra.items() if v is not None})
    return d


def replay(lines):
    """줄 목록 → (상태 dict, 오류 목록). 상태[id] = {state, cand, fails, reopens(시각 목록), cooldown_until, since, ...}."""
    state, errors, last_at = {}, [], {}
    for n, raw in enumerate(lines, 1):
        try:
            d = json.loads(raw) if isinstance(raw, str) else dict(raw)
            if d.get("v") != SCHEMA or not isinstance(d.get("id"), str) or not ID_RE.match(d["id"]):
                raise ValueError("모양")
            at = utc(d["at"])
            cid, to = d["id"], d.get("state")
            cur = state.get(cid)
            if cid in last_at and at < last_at[cid]:
                raise ValueError("시각 역행")
            if cur is None:
                if to != "open" or "cand" not in d:
                    raise ValueError("첫 줄은 후보를 담은 open")
                cand = check(d["cand"])
                if cand["id"] != cid:
                    raise ValueError("id 불일치")
                rec = {"state": "open", "cand": cand, "fails": 0, "reopens": [], "cooldown_until": None,
                       "since": iso(at), "verified_level": None, "evidence": []}
            else:
                rec = dict(cur)
                if to not in MOVES.get(cur["state"], ()):
                    raise ValueError(f"전이 {cur['state']}→{to}")
                if "cand" in d:
                    cand = check(d["cand"])
                    if cand["id"] != cid:
                        raise ValueError("id 불일치")
                    rec["cand"] = cand
                if to == "verified":
                    lvl, ev = d.get("level"), d.get("evidence")
                    if lvl not in LEVELS or LEVELS.index(lvl) < LEVELS.index(required_level(rec["cand"])):
                        raise ValueError("검증 수준 부족")
                    if not isinstance(ev, list) or not ev:
                        raise ValueError("검증 증거 없음")
                    rec["verified_level"], rec["evidence"] = lvl, [_text(e, 300, "evidence") for e in ev]
                if to == "failed":
                    rec["fails"] = cur["fails"] + 1
                if to == "cooldown":
                    if cur["fails"] < CONFIG["fail_limit"]:
                        raise ValueError("실패 횟수 부족")
                    rec["cooldown_until"] = iso(utc(d["until"]))
                if to == "open" and cur["state"] == "cooldown":
                    if at < utc(cur["cooldown_until"]):
                        raise ValueError("쿨다운 중")
                    rec["fails"], rec["cooldown_until"] = 0, None
                if to == "open" and cur["state"] in ("verified", "closed"):
                    rec["reopens"] = cur["reopens"] + [iso(at)]
                    rec["verified_level"], rec["evidence"] = None, []
                    if "cand" not in d:
                        raise ValueError("다시 열 때는 후보를 다시 담음")
                if to == "open" and cur["state"] == "failed" and cur["fails"] >= CONFIG["fail_limit"]:
                    raise ValueError("실패 한도 → cooldown 만 가능")
                rec["state"] = to
                rec["since"] = iso(at)
            state[cid] = rec
            last_at[cid] = at
        except Exception as e:  # 잘못된 줄은 상태에 반영하지 않고 오류로 남김
            errors.append(f"{n}번째 줄: {e}")
    return state, errors


def transition(state, cid, to, now, *, level=None, evidence=None, note=None, cfg=CONFIG):
    """상태 전이 줄 하나를 만든다(검사 포함). 실패 한도에 닿으면 failed 다음에 cooldown 줄도 붙여 목록으로 돌려준다."""
    cur = state.get(cid)
    if cur is None:
        raise KeyError(cid)
    if to not in MOVES[cur["state"]] or to in ("cooldown",):
        raise ValueError(f"전이 {cur['state']}→{to}")
    if cur["state"] in ("verified", "closed", "cooldown"):
        raise ValueError("다시 열기는 merge 가 한다")
    if to == "open" and cur["state"] == "failed" and cur["fails"] >= cfg["fail_limit"]:
        raise ValueError("실패 한도")
    extra = {"note": _text(note, 200, "note") if note else None}
    if to == "verified":
        if level not in LEVELS or LEVELS.index(level) < LEVELS.index(required_level(cur["cand"], cfg)):
            raise ValueError(f"검증 수준 부족: {required_level(cur['cand'], cfg)} 필요")
        if not evidence:
            raise ValueError("검증 증거 없음")
        extra.update(level=level, evidence=list(evidence))
    lines = [_line(cid, to, now, **extra)]
    if to == "failed" and cur["fails"] + 1 >= cfg["fail_limit"]:
        lines.append(_line(cid, "cooldown", now, until=iso(now + timedelta(hours=cfg["cooldown_hours"]))))
    return lines


def merge(state, candidates, now, cfg=CONFIG):
    """감지 결과를 원장 줄로. 새 id → open, 열린 id → 줄 없음(중복 제거), verified·closed 가 다시 보임 → reopen,
    쿨다운 끝난 id → open, 쿨다운 중 → 무시. 이번에 안 보인 open·blocked → closed(문제 사라짐).
    (줄 목록, 거부된 후보 [(원본 id, 이유)]) 를 돌려준다."""
    lines, rejected, seen = [], [], set()
    for raw in candidates:
        try:
            c = check(raw)
        except ValueError as e:
            rejected.append((raw.get("id") if isinstance(raw, dict) else None, str(e)))
            continue
        if c["id"] in seen:
            continue
        seen.add(c["id"])
        cur = state.get(c["id"])
        if cur is None:
            lines.append(_line(c["id"], "open", now, cand=c))
        elif cur["state"] in ("verified", "closed"):
            recent = [t for t in cur["reopens"] if utc(t) >= now - timedelta(days=cfg["reopen_days"])]
            if len(recent) + 1 >= 2:
                c["severity"] = min(3, c["severity"] + 1)
            lines.append(_line(c["id"], "open", now, cand=c, note="다시 생김"))
        elif cur["state"] == "cooldown":
            if now >= utc(cur["cooldown_until"]):
                lines.append(_line(c["id"], "open", now, cand=c, note="쿨다운 끝"))
    for cid, rec in sorted(state.items()):
        if rec["state"] in ("open", "blocked") and cid not in seen:
            lines.append(_line(cid, "closed", now, note="감지 안 됨"))
    return lines, rejected


# ---------- 점수·선택 ----------

def _bucket(v, edges):
    for i, e in enumerate(edges):
        if v <= e:
            return i + 1
    return len(edges) + 1


def score(c, now, *, blocks=0, current_stage=False, reduces_user=False, cfg=CONFIG):
    """(층, 점수, 근거). 층이 작을수록 먼저, 같은 층에선 점수가 클수록 먼저."""
    due = utc(c["due"]) if c["due"] else None
    left = (due - now).total_seconds() / 3600 if due else None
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
    usd = c["est"]["usd"]
    cost = 5 if usd is None or usd >= 1 else max(_bucket(c["est"]["ai_calls"], (0, 1, 3, 9)),
                                                 _bucket(c["est"]["minutes"], (5, 15, 30, 60)))
    risk = RISK[c["gate"]]
    value = (1000 * impact * urgency) // (cost + risk)
    return layer, value, {"impact": impact, "urgency": urgency, "cost": cost, "risk": risk, "layer": layer,
                          "cfg": cfg["version"]}


def select(state, now, *, errors=(), halted=False, current_stage_units=(), reduces_user_ids=(),
           foreign_paths=(), cfg=CONFIG):
    """이번 회차에 집을 후보. (고른 것 [{id, layer, score, why}], 건너뛴 것 [{id, reason}]).
    - 원장 오류·긴급 중단·시계 멈춤이면 아무것도 안 고름.
    - gate=approval 은 실행하지 않음(승인 묶음으로). 비용 모름(usd null)은 고르지 않음.
    - 의존이 안 끝났거나, 같은 저장소에 이미 진행 중·이번에 고른 것이 있거나, 다른 담당 소유 파일을 건드리면 건너뜀.
    """
    if halted:
        return [], [{"id": "*", "reason": "긴급 중단·시계 멈춤"}]
    if errors:
        return [], [{"id": "*", "reason": f"원장 오류 {len(errors)}건 — 고르지 않음"}]
    foreign = set(foreign_paths)
    busy = {r["cand"]["repo"] for r in state.values() if r["state"] == "working" and r["cand"]["repo"]}
    blocks = {}
    for r in state.values():
        if r["state"] in ACTIVE:
            for d in r["cand"]["depends_on"]:
                blocks[d] = blocks.get(d, 0) + 1
    ranked, skipped = [], []
    for cid, r in state.items():
        if r["state"] != "open":
            continue
        c = r["cand"]
        if c["gate"] == "approval":
            skipped.append({"id": cid, "reason": "승인 필요 — 승인 묶음"})
            continue
        if c["est"]["usd"] is None:
            skipped.append({"id": cid, "reason": "비용 모름"})
            continue
        waiting = [d for d in c["depends_on"] if state.get(d, {}).get("state") != "verified"]
        if waiting:
            skipped.append({"id": cid, "reason": f"의존 대기 {waiting}"})
            continue
        hit = sorted(set(c["paths"]) & foreign)
        if hit:
            skipped.append({"id": cid, "reason": f"다른 담당 소유 파일 {hit}"})
            continue
        layer, value, why = score(c, now, blocks=blocks.get(cid, 0), current_stage=c["unit"] in current_stage_units,
                                  reduces_user=cid in reduces_user_ids, cfg=cfg)
        ranked.append((layer, -value, c["detected_at"], cid, why))
    ranked.sort()
    picked, calls, repos = [], 0, set(busy)
    for layer, neg, _, cid, why in ranked:
        c = state[cid]["cand"]
        if len(picked) >= cfg["round_limit"]:
            skipped.append({"id": cid, "reason": "회차 한도"})
            continue
        if c["repo"] and c["repo"] in repos:
            skipped.append({"id": cid, "reason": f"저장소 {c['repo']} 동시 1개"})
            continue
        if calls + c["est"]["ai_calls"] > cfg["round_ai_calls"]:
            skipped.append({"id": cid, "reason": "회차 AI 호출 한도"})
            continue
        picked.append({"id": cid, "layer": layer, "score": -neg, "why": why})
        calls += c["est"]["ai_calls"]
        if c["repo"]:
            repos.add(c["repo"])
    return picked, sorted(skipped, key=lambda s: s["id"])


# ---------- 보고 분류 ----------

def report(state, now, *, errors=(), cfg=CONFIG):
    """예외 중심 보고. immediate(즉시) · bundle(승인 묶음) · digest(하루 요약 숫자). 쓸 게 없으면 빈 목록·0."""
    immediate, bundle = [], []
    if errors:
        immediate.append({"id": "*", "why": f"원장 오류 {len(errors)}건"})
    digest = {"verified": 0, "failed": 0, "open": 0, "working": 0, "cooldown": 0}
    day_ago = now - timedelta(days=1)
    for cid, r in sorted(state.items()):
        c, st, since = r["cand"], r["state"], utc(r["since"])
        if st in digest and (st not in ("verified", "failed") or since >= day_ago):
            digest[st] += 1
        if st in ACTIVE and c["severity"] == 3:
            immediate.append({"id": cid, "why": "보안·돈"})
        elif st == "cooldown" and since >= day_ago:
            immediate.append({"id": cid, "why": f"{cfg['fail_limit']}번 실패 → 쿨다운"})
        elif st == "blocked" and now - since >= timedelta(hours=cfg["blocked_report_hours"]):
            immediate.append({"id": cid, "why": "24시간 넘게 막힘"})
        elif st == "open" and len([t for t in r["reopens"] if utc(t) >= now - timedelta(days=cfg["reopen_days"])]) >= 2:
            immediate.append({"id": cid, "why": "7일 안 2번 다시 생김"})
        if st == "open" and c["gate"] == "approval":
            bundle.append({"id": cid, "title": c["title"], "evidence": c["evidence"][0]})
    return {"immediate": immediate, "bundle": bundle, "digest": digest}


def demo():
    """합성 데모: 후보 3개 → merge → select → 전이 → report. 숫자만 출력."""
    now = utc("2026-12-07T00:00:00Z")
    base = {"unit": "hq", "detected_at": iso(now), "due": None, "reversible": True,
            "est": {"ai_calls": 1, "minutes": 10, "usd": 0}}
    cands = [
        dict(base, id="alerts:token:x", kind="ops", title="합성 토큰 만료 임박", evidence=["synthetic:1"], severity=2,
             gate="approval"),
        dict(base, id="issues:row1", kind="docs", title="합성 문서 정리", evidence=["synthetic:2"], severity=0, gate="auto"),
        dict(base, id="lamps:wf", kind="incident", title="합성 워크플로 실패", evidence=["synthetic:3"], severity=2,
             gate="auto", due=iso(now + timedelta(hours=10))),
    ]
    ledger = []
    st, err = replay(ledger)
    lines, rej = merge(st, cands, now)
    ledger += lines
    st, err = replay(ledger)
    picked, skipped = select(st, now, errors=err)
    for p in picked:
        ledger += transition(st, p["id"], "working", now)
        st, err = replay(ledger)
    rep = report(st, now, errors=err)
    print(json.dumps({"lines": len(ledger), "rejected": len(rej), "picked": [p["id"] for p in picked],
                      "skipped": len(skipped), "bundle": len(rep["bundle"]), "errors": len(err)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(demo())
