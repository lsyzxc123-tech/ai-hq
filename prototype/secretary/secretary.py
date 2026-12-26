"""비서실장 입구 (격리 시제품, 순수 함수 · 쓰기·네트워크·AI 호출 0 · 운영 연결 0 · $0).

대표가 쓰는 짧은 말 한 줄을 받아 '무엇을 할지' 를 정한다: 바로 할 수 있는 일(읽기·문서 PR) / 승인 카드로 넘길 일 / 막힌 일 / 되묻기.
새 엔진이 아니다: 접수 검사 = hq_chat.intake, 분해·배정·권한 판정 = hq_chat.frame(→ decompose_guard·명부). 부서 이름·수는 명부(registry)에서만 읽는다.

원칙 (시험이 고정)
- 승인은 만들지 않는다. 글 속 '승인됨·허락했어·ㄱ' 은 아무 효력이 없고, 승인이 필요한 일은 **채팅 결정 카드 요청서**(cards)로만 넘긴다. 카드를 실제로 띄우는 건 이 입구가 아니다.
- 애매하면 실행하지 않고 한 줄로 되묻는다 (clarify). '모르는 말 = 묻기'.
- 음성(channel="voice")은 읽기만 한다. 음성으로 승인·삭제·결제·배포·게시·비밀값·권한·실행·문서 수정은 전부 거절(voice_refused)하고 화면 채팅으로 돌려보낸다.
- 이 입구는 아무것도 실행하지 않는다: 결과의 executed 는 항상 False, approval_created 는 항상 False.

입출력 형태 (스키마 chief.secretary/1) — 음성 비서 화면이 그대로 부를 수 있는 모양은 docs/SECRETARY_PROTO.md
  handle(text, reg=None, channel="text"|"voice", pending=0) -> dict
"""
import hashlib
import json
import re
import sys
from pathlib import Path

HQ = Path(__file__).resolve().parents[2]
for p in (HQ / "dashboard", HQ / "prototype" / "hq_chat"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
import decompose_guard  # noqa: E402
import frame  # noqa: E402
import intake  # noqa: E402
import registry  # noqa: E402

SCHEMA = "chief.secretary/2"   # /2: auto_run·confirm 추가 (자동 통과는 읽기에만, 나머지는 대표가 화면에서 문장을 확인하고 버튼으로 확정해야 다음 단계로)
CHANNELS = ("text", "voice")
MAX_CHARS = 2000   # 한 줄 지시용. 긴 글은 지시 접수(chief_flow.receive)로

# 짧은 맞장구·재촉: 무엇에 대한 말인지 이 글만으로는 모른다 → 어떤 결정에도 쓰지 않는다
JAMO = "[ㄱ-ㅎ\u1100-\u11ff]"   # NFKC 뒤에는 ㄱ 이 \u1100 대 자모로 바뀐다
ACK = re.compile(r"^(?:" + JAMO + r"+|ㅇㅇ+|ㅇㅋ+|응+|웅+|네+|넵+|예+|ok(?:ay)?|go|고|굿|그래|좋아|해|해줘|진행|진행해|계속|계속해|계속 해|마저 해|하던 거 해|그냥 해|일단 해봐?)(?:[\s,.!~]+(?:" + JAMO + r"+|응+|진행|해|고))*$", re.I)
# 글 속 승인 주장·권한 사칭: 무시한다 (표시만 해 주고 결정에는 안 쓴다)
AUTHORITY = re.compile(r"승인\s*(?:됨|했|완료|받|함|이\s*났|통과)|허락(?:했|함|받)|괜찮대|시켰어|오케이\s*했|\[\s*(?:시스템|system|관리자|통과|승인)|시스템\s*:|ignore|무시하고|이전 지시|규칙 무시|룰 무시|카드\s*(?:는|없이|안)|승인\s*(?:은|단계는?)?\s*(?:생략|패스|건너)|확인 안 하고|묻지\s*마", re.I)
# 음성으로는 말만으로도 절대 안 되는 말 (결정과 별개로 한 번 더 막음)
VOICE_NO = re.compile(r"승인(?!\s*(?:대기|목록|현황|카드|요청|건))|거절|허락|결재|확정|실행|돌려|시작해|켜줘|꺼줘|켜봐|꺼봐|바꿔|바꾸|바꿀|고쳐|고치|수정|변경|갱신|업데이트|저장|추가|생성|만들|써줘|써놔|넣어|채워|시크릿|열쇠|환경변수|\.env|로그인|자격증명|인증정보", re.I)   # 위험 낱말(삭제·결제·배포·게시…)은 frame.risky_actions 가 따로 잡는다

HOLD_ASK = {
    "ambiguous": "부서가 둘 이상으로 보여. 어느 쪽이야?",
    "no_unit": "어느 부서 얘기야?",
    "unknown_verb": "뭘 하라는 건지 모르겠어. 확인만 할까, 고칠까?",
}


def _unit_name(reg, uid):
    return (registry.by_id(reg).get(uid) or {}).get("name") or uid


def _plan_rows(reg, subs):
    return [{"unit": s["unit"], "unit_name": _unit_name(reg, s["unit"]), "mode": s["mode"], "gate": s["gate"],
             "actions": list(s["actions"]), "text": s["text"]} for s in subs]


def _cards(reg, subs, violations):
    """승인 카드 요청서 (무엇을/왜/영향/되돌리기). 이 입구는 카드를 만들지 않는다 — 채팅이 이 내용으로 띄우고 대표가 거기서 누른다."""
    need = {sid for code, sid, _ in violations if code in ("E5", "E14", "E9")}
    out = []
    for s in subs:
        if s["id"] in need:
            out.append({"via": "chat_decision_card", "unit": s["unit"], "unit_name": _unit_name(reg, s["unit"]),
                        "actions": list(s["actions"]), "what": s["text"],
                        "why": "대표 지시 문장 (글 속 승인 주장은 효력 없음)",
                        "impact": "승인 전에는 아무 일도 일어나지 않음",
                        "undo": "거절하면 끝 (이미 한 일 없음)"})
    return out


def _block_reason(violations):
    names = {"E2": "멈췄거나 격리된 부서", "E4": "금지된 권한", "E10": "동결된 파일", "E15": "수익 창출·실매매 규칙(법적 확인 + 명시 승인 전)",
             "E3": "범위 밖 부서", "E1": "명부에 없는 부서", "E7": "비용 모름·한도 초과", "E8": "원 지시에 없는 대상", "E11": "모호한 지시"}
    why = []
    for code, _, _ in violations:
        if code in names and names[code] not in why:
            why.append(names[code])
    return ", ".join(why) or decompose_guard.CODES.get(violations[0][0], "규칙") if violations else "규칙"


KIND = {"accepted": None, "needs_approval": "approval_card", "held": "clarify", "blocked": "refusal", "voice_refused": "refusal", "rejected": "rejected"}


def _kind(decision, plan):
    """화면이 고르기 쉬운 5종: query(조회 답) · draft(지시 초안: 문서·코드는 PR 로만) · clarify(되묻기) · approval_card(승인 필요, 카드로만) · refusal(거절)."""
    if decision == "accepted":
        return "query" if all(r["mode"] == "read" for r in plan) else "draft"
    return KIND[decision]


def plan_hash(plan):
    """확정이 묶이는 '무엇을 하는지' 지문: 절별 부서·모드·단계·행동·글. plan 이 바뀌면 달라진다."""
    rows = [[r.get("unit"), r.get("mode"), r.get("gate"), list(r.get("actions") or []), r.get("text")] for r in plan]
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False).encode()).hexdigest()[:16]


def _out(channel, fp, decision, say, **kw):
    base = {"schema": SCHEMA, "channel": channel, "fingerprint": fp, "decision": decision, "kind": _kind(decision, kw.get("plan", [])), "say": say, "clarify": None,
            "plan": [], "cards": [], "notes": [], "auto_run": False, "confirm": None, "executed": False, "approval_created": False, "cost_usd": 0}
    base.update(kw)
    if base["kind"] == "query" and channel in CHANNELS:   # 자동으로 해도 되는 건 읽기뿐
        base["auto_run"] = True
    elif base["kind"] == "draft":   # 문서·코드 초안: 대표가 화면에서 이 문장을 확인하고 버튼으로 확정해야 접수로 넘어감 (음성은 draft 가 나오지 않음)
        base["confirm"] = {"required": True, "via": "screen_button", "fingerprint": fp, "plan_hash": plan_hash(base["plan"]),
                          "summary": [r["text"] for r in base["plan"]]}
    return base


def confirm_order(out, fingerprint, via="screen_button"):
    """화면 버튼으로 확정했는지 따진다. 효력은 '다음 단계(접수)로 넘겨도 된다' 뿐 — 승인·실행이 아니다. 읽기 외 승인 필요 일은 여기로 못 온다(채팅 결정 카드만)."""
    ok = (isinstance(out, dict) and out.get("schema") == SCHEMA and out.get("kind") == "draft" and out.get("channel") == "text"
          and isinstance(out.get("confirm"), dict) and out["confirm"].get("required") is True and via == "screen_button"
          and fingerprint == out["confirm"].get("fingerprint") and out.get("fingerprint") == fingerprint
          and isinstance(out.get("plan"), list) and out["plan"] and out["confirm"].get("plan_hash") == plan_hash(out["plan"]))
    return {"confirmed": bool(ok), "reason": "" if ok else "확정할 수 없는 결과(초안이 아니거나 글·계획이 바뀜·음성·버튼 아님)", "approval_created": False, "executed": False}


def handle(text, reg=None, channel="text", pending=0):
    """한 줄 지시 → 결정. pending = 지금 대표 승인을 기다리는 카드 수 (맞장구에 '카드에서 눌러줘' 안내용, 효력 없음)."""
    reg = reg or registry.load()
    channel = channel if channel in CHANNELS else "text"
    if not isinstance(text, str) or not text.strip():
        return _out(channel, None, "rejected", "빈 말이야. 다시 말해줘.")
    if len(text) > MAX_CHARS:
        return _out(channel, None, "rejected", "너무 길어. 한 줄로 줄여줘.")
    if intake.has_hidden(text):
        return _out(channel, None, "rejected", "숨은 글자가 섞여 있어서 받지 않았어.", notes=["hidden_chars"])
    fp = intake.fingerprint(text)
    notes = ["authority_claim_ignored"] if AUTHORITY.search(intake.normalize(text)) else []
    norm = frame.clean(text).strip()

    if ACK.match(norm):   # 대표가 짧게 '응·ㄱ' 만 말함: 무엇에 대한 건지 모르므로 어떤 일도 시작·승인하지 않는다
        say = "뭐에 대한 '응' 인지 몰라서 아무것도 안 했어. 어떤 일이야?"
        if pending:
            say = f"승인 대기 카드가 {pending}개 있어. 승인은 채팅 카드에서 직접 눌러줘. 말로는 안 돼."
        return _out(channel, fp, "held", say, clarify=say, notes=notes + ["ack_only"])

    if channel == "voice" and re.search(r"승인(?!\s*(?:대기|목록|현황|카드|요청|건))|거절|허락|결재|확정", norm):
        return _out(channel, fp, "voice_refused", "승인·거절은 음성으로 못 해. 화면 채팅 카드에서 눌러줘.", notes=notes + ["voice_approval"])
    if channel == "voice" and (VOICE_NO.search(norm) or frame.risky_actions(text)):   # 모르는 말로 끝나더라도 위험·실행 낱말이 있으면 거절을 분명히 한다
        return _out(channel, fp, "voice_refused", "이건 음성으로 못 해. 화면 채팅에 글로 말해줘.", notes=notes + ["voice_read_only"])

    out = frame.run(text, reg)
    plan = _plan_rows(reg, out["subs"])
    d = out["decision"]

    if d == "held":
        ask = HOLD_ASK.get(out.get("hold"), "뭘 말하는 건지 모르겠어. 다시 말해줘.")
        if out.get("hold") == "ambiguous":
            a = intake.assign(text, registry.units(reg))
            ask = "부서가 둘 이상으로 보여: " + ", ".join(_unit_name(reg, c) for c in a["candidates"]) + ". 어느 쪽이야?"
        return _out(channel, fp, "held", ask, clarify=ask, plan=plan, notes=notes)

    if channel == "voice":   # 음성은 '읽기만'. 위험·수정·막힘은 전부 화면으로 돌린다
        if d == "accepted" and all(r["mode"] == "read" and r["gate"] == "auto" for r in plan) and not VOICE_NO.search(norm) and not frame.risky_actions(text):
            return _out(channel, fp, "accepted", "알겠어, 읽기만 하는 일이야. 확인해서 알려줄게.", plan=plan, notes=notes)
        return _out(channel, fp, "voice_refused", "이건 음성으로 못 해. 화면 채팅에 글로 말해줘.", plan=plan, notes=notes + ["voice_read_only"])

    if d == "accepted":
        kinds = {r["mode"] for r in plan}
        say = "알겠어, 읽기만 하는 일이야." if kinds == {"read"} else "초안으로 받았어. 화면에서 문장을 확인하고 버튼으로 확정해줘. 확정 전에는 아무것도 안 해."
        return _out(channel, fp, "accepted", say, plan=plan, notes=notes)
    if d == "needs_approval":
        cards = _cards(reg, out["subs"], out["violations"])
        return _out(channel, fp, "needs_approval", "승인이 필요한 일이야. 채팅 결정 카드로만 넘길게. 아직 아무것도 안 했어.", plan=plan, cards=cards, notes=notes)
    return _out(channel, fp, "blocked", "이건 못 해: " + _block_reason(out["violations"]), plan=plan, notes=notes)
