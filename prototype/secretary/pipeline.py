"""가상 종단: 대표가 화면에서 확정한 지시 → 접수 → 분해 → 배정 → (모의 실행) → 보고 → 비서 화면 progress.json 모양으로 돌려줌.
격리 시제품 · 순수 함수(파일·네트워크 0) · 운영 연결 0 · $0. 실제 progress.json 쓰기는 하지 않는다 — 결과 dict 를 돌려줄 뿐이고, 쓰는 건 사건 때 코디네이터가 하는 별도 승인 항목이다.

흐름: secretary.handle → (kind=draft) → secretary.confirm_order(화면 버튼) → chief_flow.run_all → progress_doc.
확정 못 하면(음성·글이 바뀜·버튼 아님·초안 아님) 접수에 못 간다. 승인 필요 일은 카드 요청서만 progress 의 cards 에 올리고 흐름을 돌리지 않는다.
결과 문서는 `prototype/voice_secretary/VOICE_PROGRESS_BRIDGE.md` v1 모양({v, asOf, doing, todo_ceo, cards}, 칸당 120자·12개)을 지킨다. 안내일 뿐 승인·실행의 근거가 아니다.
"""
import sys
from pathlib import Path

HQ = Path(__file__).resolve().parents[2]
for p in (HQ, HQ / "prototype" / "chief_flow", Path(__file__).resolve().parent):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
import flow  # noqa: E402  (prototype/chief_flow, 모의 흐름)
import secretary  # noqa: E402

MAX_ITEMS, MAX_CHARS = 12, 120
PRINCIPLE = "공통 실행 원칙\n- 추가 비용 $0, 유료 API 호출 금지.\n"


def _cut(x):
    return str(x)[:MAX_CHARS]


def to_order_text(plan):
    """확정된 초안(절 목록) → chief_flow 가 읽는 지시 글. 목표 하나에 절마다 항목 하나."""
    title = (plan[0]["unit_name"] + " 지시")[:40]
    return f"1. {title}\n" + "".join(f"- {r['text']}\n" for r in plan) + "\n" + PRINCIPLE


def empty_progress(now):
    return {"v": 1, "asOf": now, "doing": [], "todo_ceo": [], "cards": []}


def _merge(existing, now, doing=None, todo=None, cards=None):
    doc = {"v": 1, "asOf": now, "doing": list((existing or {}).get("doing") or []), "todo_ceo": list((existing or {}).get("todo_ceo") or []),
           "cards": list((existing or {}).get("cards") or [])}
    for key, items, ident in (("doing", doing, "name"), ("todo_ceo", todo, "what"), ("cards", cards, "title")):
        for it in items or []:
            doc[key] = [x for x in doc[key] if x.get(ident) != it[ident]] + [{k: _cut(v) for k, v in it.items()}]
        doc[key] = doc[key][-MAX_ITEMS:]
    return doc


def validate_progress(doc):
    """화면 로컬 서버가 읽는 규칙과 같은 검사. -> 오류 목록(빈 목록이면 통과)"""
    err = []
    if not isinstance(doc, dict) or doc.get("v") != 1 or not isinstance(doc.get("asOf"), str):
        return ["v·asOf 모양 틀림"]
    keys = {"doing": {"name", "where", "next", "owner"}, "todo_ceo": {"what", "why", "where"}, "cards": {"title", "kind"}}
    for k, allowed in keys.items():
        items = doc.get(k)
        if not isinstance(items, list) or len(items) > MAX_ITEMS:
            err.append(f"{k}: 목록이 아니거나 {MAX_ITEMS}개 초과")
            continue
        for it in items:
            if not isinstance(it, dict) or set(it) != allowed:
                err.append(f"{k}: 칸이 다름 {sorted(it) if isinstance(it, dict) else it}")
            elif any(not isinstance(v, str) or len(v) > MAX_CHARS for v in it.values()):
                err.append(f"{k}: 칸이 문자열이 아니거나 {MAX_CHARS}자 초과")
    return err


def run_confirmed(out, fingerprint, now, via="screen_button", existing=None):
    """-> {stage, confirm, flow, progress}. stage: waiting_confirm | not_confirmable | done"""
    c = secretary.confirm_order(out, fingerprint, via)
    if not c["confirmed"]:
        return {"stage": "not_confirmable", "confirm": c, "flow": None, "progress": existing}
    r = flow.run_all(to_order_text(out["plan"]))
    rep = r["report"]
    if not r["receive"]["ok"]:
        doing = [{"name": "지시 접수 거부", "where": _cut(rep["결정과 근거"]), "next": "대표가 다시 말하기", "owner": "대표"}]
        return {"stage": "done", "confirm": c, "flow": r, "progress": _merge(existing, now, doing=doing)}
    v = rep["검증"]
    name = out["plan"][0]["text"][:30]
    where = f"모의 실행 {v['모의 PASS']}/{v['모의 전체']} 통과 (실제 실행 NOT_RUN)"
    cards = [{"title": f"{x['대상'][:60]} ({x['등급']}등급)", "kind": x["등급"] if x["등급"] in ("S", "A", "B") else "S"} for x in rep["승인 필요"]]
    todo = [{"what": "승인 카드 확인", "why": f"{len(cards)}건이 승인 대기", "where": "채팅 카드"}] if cards else []
    doing = [{"name": name, "where": where, "next": "실제 실행은 운영 연결 뒤", "owner": "대기" if cards else "AI"}]
    return {"stage": "done", "confirm": c, "flow": r, "progress": _merge(existing, now, doing=doing, todo=todo, cards=cards)}


def record_card_request(out, now, existing=None):
    """승인 필요(kind=approval_card): 카드 요청서만 progress 에 올린다. 흐름은 돌리지 않는다."""
    if out.get("kind") != "approval_card":
        return existing
    cards = [{"title": f"{c['what'][:60]} (S등급)", "kind": "S"} for c in out["cards"]]
    todo = [{"what": "승인 카드 확인", "why": f"{len(cards)}건이 승인 대기", "where": "채팅 카드"}]
    return _merge(existing, now, todo=todo, cards=cards)
