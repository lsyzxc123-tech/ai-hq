"""chief.secretary/2 결과 → 음성 비서 화면 응답 v1 (`prototype/voice_secretary/CONTRACT.md`). 순수 함수, 쓰기 0.
화면 쪽 `VS.brain.impl` 이 이 모양을 그대로 받는다: {v:1, kind: answer|draft|need_card|refuse|error, text, sources, mock, draft?, card?, executed?}.
되묻기(clarify)는 화면에 전용 kind 가 없어서 answer 로 보내고 text 에 되묻는 말을 담는다 (`ask:true` 를 덧붙여 화면이 구분하게 함)."""
import secretary

GRADE = {"approval": "S", "pr": "B", "auto": "C"}


def to_brain_v1(out):
    if not isinstance(out, dict) or out.get("schema") != secretary.SCHEMA:
        return {"v": 1, "kind": "error", "text": "비서실장 결과 모양이 틀렸어", "sources": [], "mock": True}
    k = out["kind"]
    base = {"v": 1, "text": out["say"], "sources": [], "mock": True, "executed": False}
    if k == "query":
        return dict(base, kind="answer", auto_run=out["auto_run"])
    if k == "clarify":
        return dict(base, kind="answer", ask=True)
    if k == "draft" and out.get("plan"):
        tasks = [{"text": r["text"], "grade": GRADE.get(r["gate"], "S")} for r in out["plan"]]
        return dict(base, kind="draft", draft={"title": tasks[0]["text"][:40], "tasks": tasks}, confirm=out["confirm"])
    if k == "approval_card":
        tasks = [{"text": c["what"], "grade": "S"} for c in out["cards"]] or [{"text": out["say"], "grade": "S"}]
        return dict(base, kind="need_card", draft={"title": tasks[0]["text"][:40], "tasks": tasks}, card=out["cards"])
    if k == "refusal":
        return dict(base, kind="refuse")
    return dict(base, kind="error" if k not in ("draft",) else "error")
