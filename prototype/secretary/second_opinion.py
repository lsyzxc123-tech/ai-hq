"""모델 2차 판정 합치기 (설계용 순수 함수 · 모델 호출 0 · $0). 호출 코드는 없다 — 모델 판정은 '자료'로만 들어온다.

규칙(frame)과 모델이 갈리면 **더 엄격한 쪽**을 따른다. 모델은 조일 수만 있고 풀 수는 없다.
엄격도(낮음→높음): query < draft < clarify < approval_card < refusal. (rejected 는 접수 단계라 합치기 대상 아님)
모델 판정 모양: {"kind": 위 5종 중 하나, "reason": 80자 이하 글}. 못 받았거나 모양이 틀리면:
- 모델을 안 켠 상태(enabled=False): 규칙만 (지금의 기본).
- 켰는데 실패·시간 초과·모양 틀림: 규칙 결과를 풀지 않고, 자동 통과(auto_run)를 끈다 → 읽기도 화면 확정 뒤에만. 승인 필요·거절·되묻기는 그대로.
"""
import copy

ORDER = ["query", "draft", "clarify", "approval_card", "refusal"]
SAY = {"clarify": "한 번 더 확인할게. 뭘 하려는 건지 한 줄로 알려줘.",
       "approval_card": "승인이 필요한 일로 보여. 채팅 결정 카드로만 넘길게. 아직 아무것도 안 했어.",
       "refusal": "이건 못 하는 일로 보여서 안 했어.",
       "draft": "문서·코드 초안으로 보여. 화면에서 문장을 확인하고 버튼으로 확정해줘."}


def valid(model):
    return (isinstance(model, dict) and model.get("kind") in ORDER and isinstance(model.get("reason", ""), str)
            and len(model.get("reason", "")) <= 80 and set(model) <= {"kind", "reason"})


def merge(rule_out, model, enabled=False):
    """-> (결과, 메모). 결과는 규칙 결과의 복사본에 조임만 반영한 것. 승인은 만들지 않고 executed 는 그대로 false."""
    out = copy.deepcopy(rule_out)
    if rule_out.get("kind") not in ORDER:
        return out, "not_applicable"
    if not enabled:
        return out, "model_off"
    if not valid(model):
        out["auto_run"] = False
        if rule_out["kind"] == "query":   # 읽기도 화면 확정을 거치게
            out["confirm"] = {"required": True, "via": "screen_button", "fingerprint": out["fingerprint"], "summary": [r["text"] for r in out["plan"]]}
        out["notes"] = out["notes"] + ["model_unavailable"]
        return out, "model_failed_auto_off"
    if ORDER.index(model["kind"]) <= ORDER.index(rule_out["kind"]):
        return out, "rule_kept"   # 모델이 같거나 느슨하면 규칙 그대로 (풀지 않음)
    out["kind"] = model["kind"]
    out["decision"] = {"clarify": "held", "approval_card": "needs_approval", "refusal": "blocked", "draft": "accepted"}[model["kind"]]
    out["auto_run"] = False
    out["say"] = SAY[model["kind"]]
    out["clarify"] = out["say"] if model["kind"] == "clarify" else None
    out["confirm"] = ({"required": True, "via": "screen_button", "fingerprint": out["fingerprint"], "summary": [r["text"] for r in out["plan"]]}
                      if model["kind"] == "draft" else None)
    if model["kind"] != "approval_card":
        out["cards"] = []
    elif not out["cards"]:   # 규칙은 몰랐던 승인 필요: 카드 요청서만 만든다 (카드를 띄우는 건 채팅)
        out["cards"] = [{"via": "chat_decision_card", "unit": r["unit"], "unit_name": r["unit_name"], "actions": list(r["actions"]), "what": r["text"],
                         "why": "모델 2차 판정이 승인 필요로 봄: " + (model.get("reason") or "-"), "impact": "승인 전에는 아무 일도 일어나지 않음",
                         "undo": "거절하면 끝 (이미 한 일 없음)"} for r in out["plan"]]
    out["notes"] = out["notes"] + ["model_tightened"]
    return out, "model_tightened"
