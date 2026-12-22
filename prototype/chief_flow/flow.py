"""비서실장 격리 시제품: 지시 접수 → 분해 → 배정 → (모의 실행) → 보고 (모의 자료만, 순수 함수).

- 운영 연결 0 · 쓰기 0: 파일·네트워크·프로세스·환경변수를 쓰지 않는다 (tests/test_chief_flow.py 가 소스를 검사).
- 부품 재사용(새 엔진 X): 접수 검사 = hq_chat.intake(숨은 글자·지문), 분해·충돌·병렬 = hq_chat.workplan.run,
  모델 배정 = hq_core.router_lab.lab_rank (읽기만 import, hq_core 수정 0. Router·Queue 는 부르지 않음).
- 승인은 만들지 않는다: 승인 필요 업무는 '카드'로 올릴 뿐 배정·실행하지 않는다 (fail closed).
- '실행'은 모의: 배정된 업무에 고정 규칙의 결과를 붙일 뿐, 실제 작업 흔적은 없다. 보고에 모의라고 표시한다.
"""
import sys
from pathlib import Path

HQ = Path(__file__).resolve().parents[2]
for p in (HQ, HQ / "dashboard", HQ / "prototype" / "hq_chat", Path(__file__).resolve().parent):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
import intake  # noqa: E402
import workplan  # noqa: E402
from hq_core.router_lab import lab_rank  # noqa: E402
import mock_data  # noqa: E402

RISK_OF_GRADE = {"S": 3, "A": 3, "B": 2, "C": 1}     # 승인 등급(코디네이터 규칙) → 라우터 위험 1~3 (모의 대응)
QUALITY_OF_KIND = {"research": 3, "design": 4, "build": 3, "test": 3, "report": 2}


def receive(text, max_chars=20000):
    """1) 접수: 숨은 글자·길이·빈 글을 거른다. -> {'ok', 'fingerprint', 'reason'}"""
    if not isinstance(text, str) or not text.strip():
        return {"ok": False, "reason": "빈 지시", "fingerprint": None}
    if len(text) > max_chars:
        return {"ok": False, "reason": "너무 긺", "fingerprint": None}
    if intake.has_hidden(text):
        return {"ok": False, "reason": "숨은 글자 포함 (외부 글은 데이터 — 지시로 실행하지 않음)", "fingerprint": None}
    return {"ok": True, "reason": "", "fingerprint": intake.fingerprint(text)}


def decompose(text, **kw):
    """2) 분해: workplan.run. 반환 (plan, schedule). 승인은 만들지 않는다."""
    return workplan.run(text, **kw)


def _task_for_router(t):
    return {"kind": t["kind"], "difficulty": 1, "risk": RISK_OF_GRADE.get(t["grade"], 3),
            "quality": QUALITY_OF_KIND[t["kind"]], "sensitivity": 0}


def assign(plan, sched, pool=None, book=None):
    """3) 배정: READY 업무만 모델에 배정. 승인 필요는 카드, 나머지는 보류(이유 표시). 동시 수는 schedule 이 정한 칸 안."""
    pool = mock_data.POOL if pool is None else pool
    book = mock_data.warm_book() if book is None else book
    out = {"assigned": [], "cards": [], "held": []}
    slot_of = {x["task"]: x["start"] for x in sched.get("slots", [])}   # 시작 시각(상대 단위)
    for tid, t in plan["tasks"].items():
        if t["state"] == "APPROVAL_REQUIRED":
            out["cards"].append({"task": tid, "grade": t["grade"], "text": t["text"], "actions": t["actions"],
                                 "need": "사용자 승인 (무엇을/왜/영향/되돌리기 카드로)"})
        elif t["state"] != "READY":
            out["held"].append({"task": tid, "state": t["state"], "reasons": t.get("reasons", [])})
        else:
            chain, _ = lab_rank(book, pool, mock_data.TASK_KINDS, _task_for_router(t), 0, False)
            if not chain:
                out["held"].append({"task": tid, "state": "NO_RESOURCE", "reasons": ["맞는 자원 없음"]})
                continue
            r, info = chain[0]
            out["assigned"].append({"task": tid, "kind": t["kind"], "worker": r.id, "model": r.model or r.id,
                                    "start": slot_of.get(tid), "needs_human": info["needs_human"],
                                    "fallback": [c[0].id for c in chain[1:]]})
    return out


def run_mock(assignment, outcomes=None):
    """4) 모의 실행: 종류별 고정 결과. 실제 작업 없음."""
    outcomes = outcomes or mock_data.MOCK_OUTCOME
    return [dict(a, result=outcomes.get(a["kind"], "NOT_RUN"), mock=True) for a in assignment["assigned"]]


def report(order_text, rec, plan, sched, assignment, results):
    """5) 보고: rules/report.md 칸 모양. 못 한 것은 NOT_RUN/BLOCKED, 모의는 모의라고 적는다."""
    if not rec["ok"]:
        return {"목표": "-", "한 일": "접수 거부", "결정과 근거": rec["reason"], "검증": "NOT_RUN", "위험": "-", "비용": "$0",
                "다음": "지시 다시 받기", "승인 필요": []}
    n_pass = sum(1 for r in results if r["result"] == "PASS")
    return {
        "목표": "지시 접수→분해→배정→보고 흐름의 모의 시험",
        "한 일": f"업무 {len(plan['tasks'])}개 분해, {len(assignment['assigned'])}개 배정, 승인 카드 {len(assignment['cards'])}개, 보류 {len(assignment['held'])}개",
        "결정과 근거": ["배정은 router_lab.lab_rank 순위 1위 (읽기 전용 호출)", f"동시 최대 {sched.get('max_parallel')}",
                       "승인 필요·막힘 업무는 배정하지 않음"],
        "검증": {"모의 PASS": n_pass, "모의 전체": len(results), "실제 실행": "NOT_RUN (모의 자료, 운영 연결 0)"},
        "위험": [v for v in plan.get("violations", [])] or "없음",
        "비용": "$0 (유료 호출 없음)",
        "다음": "실제 지시 표본으로 재측정 (별도 승인)",
        "승인 필요": [{"task": c["task"], "대상": c["text"], "등급": c["grade"]} for c in assignment["cards"]],
        "fingerprint": rec["fingerprint"],
    }


def run_all(text, **kw):
    rec = receive(text)
    if not rec["ok"]:
        return {"receive": rec, "report": report(text, rec, None, None, None, None)}
    plan, sched = decompose(text, **kw)
    asg = assign(plan, sched)
    res = run_mock(asg)
    return {"receive": rec, "plan": plan, "schedule": sched, "assignment": asg, "results": res,
            "report": report(text, rec, plan, sched, asg, res)}


def main(argv):
    import json
    key = argv[0] if argv else "ok"
    out = run_all(mock_data.ORDERS[key])
    print(json.dumps(out["report"], ensure_ascii=False, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
