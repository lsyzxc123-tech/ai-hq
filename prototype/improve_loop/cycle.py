"""자율 발전 순환 연결 (지시 야간 8번, 격리·합성): 발견 → 원인 분석 → 개선안 → 격리 시험 → 독립 검토 → 교훈 기록 → 다음 세션이 교훈을 읽음.
pipeline.py(#333)의 process 위에 얹는다. 운영 연결·AI 호출·네트워크·비용 0. 기억은 쓰지 않고 '기억 줄'을 만들어 돌려줄 뿐이다(저장은 사람·기존 절차).

막는 것 (지시 8번)
- 근거 없는 개선: 원인 가설에 증거 업무가 2개 미만이면 후보가 못 만들어진다 / 후보에 증거가 없으면 평가 전에 기각.
- 동일 실패 반복: 이전 세션의 부정 교훈(기억 줄)을 읽어 같은 (대상, 방향)을 금지 기간 동안 평가하지 않는다.
- 자기 승인: 교훈은 HYPOTHESIS 로만 나가고(작성자=검증자 불가·운영 근거 없음) 어떤 교훈·기억도 승인·권한이 아니다.
- 민감 정보: 교훈 문장은 redact 를 거치고 promote_gate 가 막으면 기억 줄을 만들지 않는다(종류만 기록).
"""
import importlib.util
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import loop, pipeline  # noqa: E402

BAN_DAYS = 28   # loop.CRIT["ban_weeks"] 4주


def real_memory(p315):
    """#315 memory_index 를 고정 HEAD 작업 폴더에서 읽는다 (hq_core 패키지 안의 모듈로)."""
    spec = importlib.util.spec_from_file_location("hq_core.memory_index", Path(p315) / "hq_core" / "memory_index.py")
    m = importlib.util.module_from_spec(spec); sys.modules["hq_core.memory_index"] = m; spec.loader.exec_module(m)
    return m


class MockMemory:
    """계약만 지키는 모의 (CI 용). 실제는 real_memory."""
    import re as _re
    _SECRET = _re.compile(r"(ghp_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9_-]{20,}|\b[0-9a-f]{40}\b(?<!@))")

    @classmethod
    def redact(cls, t): return cls._SECRET.sub("[TOKEN]", t)

    @classmethod
    def promote_gate(cls, t):
        k = ["token"] if cls._SECRET.search(t) else []
        return {"allowed": not k, "blocked_kinds": k, "authority": "none"}

    @staticmethod
    def grade(l):
        if l.get("refuted_by"): return "REFUTED"
        ops = [e for e in l.get("evidence", []) if e.get("origin") == "operational"]
        return "VERIFIED" if ops and l.get("verifier") and l["verifier"] != l.get("author") and l.get("evidence_checked") else "HYPOTHESIS"


def analyze_root_cause(opps, tasks):
    """반복(repeat) 실패 기회를 원인 가설로. 분류는 결정론: 같은 자원에 몰리면 resource_fault, 아니면 task_specific.
    증거 업무 2개 미만은 가설을 만들지 않는다(근거 없는 개선 방지). 사유 원문은 쓰지 않는다."""
    by_id = {t["task"]: t for t in tasks}
    out = []
    for o in opps:
        if not (o["repeat"] and o["auto_actionable"]):
            continue
        ev = sorted({t for t in o["tasks"] if t})                 # 같은 업무 id 를 두 번 세지 않는다
        res = {by_id.get(t, {}).get("resource") for t in ev}
        cls = "resource_fault" if len(res) == 1 and None not in res else "task_specific"
        if len(ev) >= 2:
            out.append({"unit": o["unit"], "reason_sha": o["reason_sha"], "class": cls, "evidence": ev, "count": len(ev)})
    return out


def lesson_rows(ledger_rows, session, now_ms, mem):
    """원장 줄 → 기억 줄(memory_index 모양). 반증·승인 칸 없음, grade 는 항상 HYPOTHESIS(루프 자신은 검증자가 못 됨)."""
    rows, blocked = [], []
    for r in ledger_rows:
        txt = r.get("lesson") or ""
        if r.get("status") not in ("REJECTED", "HOLD", "AWAITING_APPROVAL") or not txt:
            continue
        gate = mem.promote_gate(txt)          # 원문으로 판정: redact 는 일부 종류(긴 hex 등)를 못 가리므로 가린 뒤 통과시키지 않는다
        if not gate["allowed"]:
            blocked.append({"id": r["id"], "kinds": gate["blocked_kinds"]}); continue
        txt = mem.redact(txt)
        neg = r["status"] in ("REJECTED",)
        rows.append({"id": f"L-{session}-{r['id']}", "key": r["key"], "polarity": "negative" if neg else "pending",
                     "text": txt, "at": now_ms, "expires_at": now_ms + BAN_DAYS * 86400_000, "author": f"loop:{session}",
                     "verifier": None, "evidence_checked": False, "evidence": [{"origin": "synthetic", "ref": r.get("data_sha", "")[:12]}]})
    return rows, blocked


def bans_from_memory(rows, now_ms):
    """이전 세션 교훈에서 금지 키 집합. 부정 교훈만, 만료 전만. 금지는 안전한 방향(막기만 함)이라 HYPOTHESIS 도 따른다."""
    return {r["key"] for r in rows if r.get("polarity") == "negative" and r.get("expires_at", 0) > now_ms}


def run_cycle(report, proposer, base_repo, ports, reviewer, mem, memory_rows=(), session="s1", now_ms=0, seed=1):
    """한 세션의 순환 1바퀴. 돌려주는 값: 결과들·새 기억 줄·가려진 교훈·원장."""
    opps = pipeline.opportunities_from_flow_report(report)
    hyps = analyze_root_cause(opps, report.get("tasks", []))
    led, inbox = loop.Ledger(), {"sent": set(), "files": []}
    banned = bans_from_memory(memory_rows, now_ms)
    outcomes = []
    for h in hyps:
        c = proposer(h)
        if not c:
            continue
        c = {**c, "evidence": h["evidence"]}
        if len(set(c["evidence"])) < 2:                       # 방어 이중화: 제안기가 증거를 줄여도 평가 전에 기각
            outcomes.append({"id": c["id"], "status": "REJECTED", "why": "근거 없는 개선 (증거 2개 미만)"}); continue
        outcomes.append(pipeline.process(c, base_repo, ports, reviewer, led, inbox, tried=lambda k: k in banned, seed=seed))
    rows, blocked = lesson_rows(led.rows, session, now_ms, mem)
    return {"hypotheses": hyps, "outcomes": outcomes, "memory_rows": rows, "blocked_lessons": blocked, "ledger": led, "inbox": inbox,
            "grades": {r["id"]: mem.grade(r) for r in rows}}
