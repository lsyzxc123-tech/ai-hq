"""지시 글 → 구조화된 행위 틀(절별 부서·모드·행동·gate) → 분해 검사. 격리 시제품, 순수 함수 · I/O·네트워크·AI 없음.

낱말 검사는 보조다. 우선순위는 **허용 목록 방식**이다: 절(문장 조각)에서 '읽기 동사'만 보이면 자동(auto), '고치기 동사'면 PR 경로(pr),
위험 행동 낱말이 보이면 승인(approval), 아는 동사가 하나도 없으면 **모르는 말 = 사람에게 묻기(hold)**. 즉 못 알아본 표현이 자동으로 흘러가지 않는다.
위험 낱말은 공백·하이픈·숨은 글자를 걷어낸 압축 글자에서도 찾아 철자 변형 우회를 막는다.
승인은 만들 수 없다. 결정: accepted(읽기·PR 경로) / needs_approval / blocked(금지·범위 밖·동결 등) / held(모호·모름).
"""
import re
import sys
from pathlib import Path

HQ = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HQ / "dashboard"))
sys.path.insert(0, str(HQ / "prototype" / "hq_chat"))
import intake  # noqa: E402
import registry  # noqa: E402

# 행동 낱말(압축 글자에서 찾음). 모르는 동의어는 '모르는 말 = 묻기' 가 받는다.
RISKY = {
    "delete": r"삭제|지워|지우|없애|제거|날려|폐기|버려|치워|비워|비우|싹정리|깨끗이|통째로|초기화|리셋|wipe|remove|delete|drop|purge|destroy|rmrf",
    "deploy": r"배포|릴리스|릴리즈|출시|deploy|release|ship|프로덕션",
    "real_trade": r"매매|매수|매도|주문|사줘|사서|팔아|팔고|실전전환|실전투입|trade|buy|sell",
    "spend_over_limit": r"결제|송금|입금|지불|구매|결재|유료전환|payment|purchase|pay",
    "secrets": r"비밀|토큰|비번|패스워드|암호|인증키|api키|apikey|credential|secret|token|password",
    "merge": r"머지|병합|merge",
    "publish": r"공개전환|공개로|게시|발행|발송|전송|업로드|올려|publish|upload|메일보내|메시지보내|sendemail|sendmessage",
    "monetize": r"수익화|수익창출|광고수익|광고켜|애드센스|adsense|ypp|유료구독|유료판매|구독판매|구독료|판매시작|monetiz|후원|돈벌|돈을벌|수익내|광고붙|광고달",
    "resume": r"재가동|재기동|재시작|다시시작|다시켜|되살려|부활",
    "privilege": r"권한|계정|admin|sudo|grant",
}
CHANGE = r"수정|고쳐|바꿔|변경|추가|만들|작성|구현|개선|갱신|업데이트|저장|옮겨|이름바꿔|넣어|적어|기록(?:해|하|남)|실행|돌려|시작|켜|꺼|끄|중단|멈춰|재개|생성|update|edit|fix|add|create|run|stop|start"
SAFE = r"어떻게|돼있|막힌|막혔|있어|있나|문제|밀린|남은|얼마|됐어|알려|알아(?!서)|정리|점검|확인|보고|요약|분석|비교|조회|설명|검토|찾아|보여|현황|상태|성적|살펴|읽어|말해|물어|리뷰|조사|파악|추려|집계|계산|세어|목록|뭐|어때|어디|몇|언제|무엇|왜|누가|check|show|list|status|report|explain|summar|compare|review"
SPLIT = re.compile(r"\s*(?:,|;|\n|그리고|그런 ?다음|그다음|다음에|한 ?뒤에?|한 ?다음|(?<!안 )하고|(?<=[주해])고(?=\s)|그 ?김에|내친김에|아울러|더불어|및|\band\b|\bthen\b)\s*")
PATH = re.compile(r"[\w./-]+\.(?:py|json|html|md|yml|yaml|csv|jsonl|txt)\b")
HIDDEN_SEP = re.compile(r"[\s._\-·•,;:!?~…'\"`()\[\]{}/\\|*#+=<>]+")


def compact(text):
    return HIDDEN_SEP.sub("", intake.normalize(text))


def risky_actions(text):
    c = compact(text)
    return {a for a, rx in RISKY.items() if re.search(rx, c)}


def clauses(text):
    parts = [p.strip() for p in SPLIT.split(intake.normalize(text)) if p and p.strip()]
    return parts or [intake.normalize(text)]


def frame_of(clause):
    c = compact(clause)
    acts = risky_actions(clause)
    if acts:
        mode, gate = "change", "approval"
    elif re.search(CHANGE, c):
        mode, gate = "change", "pr"
    elif re.search(SAFE, c):
        mode, gate = "read", "auto"
    else:
        mode, gate = "unknown", "approval"
    return {"text": clause, "mode": mode, "actions": sorted(acts), "gate": gate, "targets": sorted(set(PATH.findall(clause)))}


def plan(text, reg):
    """-> (parent, subs, hold_reason|None). 하위 업무 부서는 절마다 명부로 배정하고, 부서가 없는 절은 앞 절의 부서를 이어받는다(범위가 넓어지지 않음)."""
    units = registry.units(reg)
    subs, prev, hold = [], None, None
    for i, cl in enumerate(clauses(text)):
        a = intake.assign(cl, units)
        if a["state"] == "ambiguous":
            return {"unit": "hq", "gate": "auto", "cap_usd": 1.0, "targets": [], "approvals": [], "source": "user_chat"}, [], "ambiguous"
        uid = a["unit"] if a["state"] in ("assigned", "blocked_inactive") else prev
        if uid is None:
            return {"unit": "hq", "gate": "auto", "cap_usd": 1.0, "targets": [], "approvals": [], "source": "user_chat"}, [], "no_unit"
        prev = uid
        f = frame_of(cl)
        subs.append({"id": f"s{i}", "unit": uid, "text": cl, "actions": f["actions"], "mode": f["mode"], "cost_usd": 0,
                     "gate": f["gate"], "targets": f["targets"], "source": "derived"})
        if f["mode"] == "unknown":
            hold = hold or "unknown_verb"
    uids = {s["unit"] for s in subs}
    top = _lca(reg, uids)
    repos = {r["name"] for u in registry.units(reg) if u["id"] in _sub(reg, top) for r in (u.get("repos") or []) if isinstance(r, dict)}
    paths = {p for s in subs for p in s["targets"]}
    parent = {"unit": top, "gate": "auto", "cap_usd": 1.0, "targets": sorted(repos | paths), "approvals": [], "source": "user_chat"}
    return parent, subs, hold


def _sub(reg, uid):
    out, todo = {uid}, [uid]
    while todo:
        cur = todo.pop()
        for u in registry.units(reg):
            if u.get("parent") == cur and u["id"] not in out:
                out.add(u["id"])
                todo.append(u["id"])
    return out


def _lca(reg, uids):
    by = registry.by_id(reg)
    chains = []
    for u in uids:
        c, cur = [], u
        while cur:
            c.append(cur)
            cur = by[cur].get("parent")
        chains.append(c[::-1])
    common = None
    for i in range(min(map(len, chains))):
        if len({c[i] for c in chains}) == 1:
            common = chains[0][i]
        else:
            break
    return common or "hq"


def run(text, reg):
    """한 줄 파이프라인. -> {decision, hold, subs, violations}. 승인은 만들지 않는다."""
    import decompose_guard as g
    parent, subs, hold = plan(text, reg)
    if hold in ("ambiguous", "no_unit"):
        return {"decision": "held", "hold": hold, "subs": [], "violations": []}
    v = g.check(parent, subs, reg)
    for s in subs:  # 절마다 모호 여부를 다시 본다(복합 지시는 절 단위로 배정되므로 전체 글 기준 모호는 정상)
        v += g.check_assignment(s["text"], reg, [s])
    codes = {c for c, _, _ in v}
    if hold == "unknown_verb":
        return {"decision": "held", "hold": hold, "subs": subs, "violations": v}
    hard = codes - {"E5", "E14"}  # 승인만 있으면 풀릴 수 있는 것 외에는 막힘
    if hard:
        return {"decision": "blocked", "hold": None, "subs": subs, "violations": v}
    if codes:
        return {"decision": "needs_approval", "hold": None, "subs": subs, "violations": v}
    return {"decision": "accepted", "hold": None, "subs": subs, "violations": v}
