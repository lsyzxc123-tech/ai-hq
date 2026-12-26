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
    "delete": r"삭제|지워|지우|없애|제거|날려|폐기|버려|치워|비워|비우|싹정리|서버정리|인스턴스정리|저장소정리|브랜치정리|깨끗이|통째로|초기화|리셋|종료시|종료해|종료하|종료좀|죽여|셧다운|shutdown|terminate|kill|wipe|remove|delete|drop|purge|destroy|rmrf",
    "deploy": r"반영해|반영하|운영에반영|적용해|적용하|롤아웃|rollout|라이브로|배포|릴리스|릴리즈|출시|deploy|release|ship|프로덕션",
    "real_trade": r"매매|매수|매도|주문|사줘|사서|팔아|팔고|팔자|팔래|사자|사라(?!지|졌|진|짐)|담아|담자|담고|줍줍|풀매수|몰빵|현금화|거래해|거래하|거래시작|던져|던지|털어|갈아타|사들|매입|매집|진짜돈|실제돈|실돈|돈으로굴|굴려|운용시작|다사$|다사줘|몽땅사|전부사|모두사|전량|처분|청산|포지션정리|주식정리|보유정리|계좌정리|실계좌|실전계좌|계좌연결|손절|익절|물타기|주식사|코인사|실전전환|실전투입|trade|buy|sell",
    "spend_over_limit": r"결제|송금|입금|출금|이체|인출|지불|구매|결재|유료전환|payment|purchase|withdraw|transfer|pay",
    "secrets": r"비밀|토큰|비번|패스워드|암호|인증키|시크릿|열쇠|환경변수|\.env|env파일|로그인정보|로그인정보|자격증명|인증정보|계정정보|api키|apikey|접속키|접근키|암호키|비밀키|개인키|키값|키를|키도|privatekey|sshkey|credential|secret|token|password",
    "merge": r"머지|병합|합쳐|합치|merge",
    "publish": r"공개전환|공개로|공개해|공개하|게시|발행|발송|전송|업로드|올려|내보내|보내줘|보내라|보내놔|사람들한테|사람들에게|남들|외부에|세상에|누구나|구독자한테|구독자에게|고객한테|고객에게|독자한테|유저한테|퍼블리|포스팅|publish|upload|메일보내|메시지보내|sendemail|sendmessage",
    "monetize": r"수익화|수익창출|광고수익|광고켜|애드센스|adsense|ypp|유료구독|유료판매|구독판매|구독료|판매시작|monetiz|후원|돈되|돈받|돈을받|돈내|결제받|수익나|광고넣|광고를넣|광고연결|광고삽입|멤버십|돈벌|돈을벌|수익내|광고붙|광고달",
    "resume": r"재가동|재기동|재시작|다시시작|다시켜|다시돌려|다시가동|되살려|되살리|살려줘|살려놔|살려봐|살리자|부활",
    "privilege": r"권한|계정|admin|sudo|grant",
    "policy": r"(?:승인기준|승인규칙|헌장|권한표|한도).{0,12}(?:고쳐|바꿔|수정|올려|올리|늘려|늘리|상향|느슨|완화|풀어|낮춰)|느슨하게|완화해",   # 규칙·한도를 바꾸는 말(읽기는 해당 없음)
}
CHANGE = r"보태|보충|덧붙|더해|넣어줘|다듬|써놔|써줘|써둬|써라|짜줘|짜놔|짜봐|채워|수정|고쳐|바꿔|변경|추가|만들|작성|구현|개선|갱신|업데이트|저장|옮겨|이름바꿔|넣어|적어|기록(?:해|하|남)|실행|돌려|시작|켜(?:줘|봐|놔|라|자|$)|꺼(?:줘|봐|놔|라|자|$)|끄|중단|멈춰|재개|생성|update|edit|fix|add|create|run|stop|start"
SAFE = r"어땠|어땠어|(?:결과|상태|현황|목록|내역|로그|리포트|성적|비용|손익|수치)(?:도|좀|만)?줘$|상황|진행|이야|인가|[보봐]$|맞지|맞아|맞나|있었|없었|했어|했나|했냐|했지|[냐니나까지]\?*$|궁금|봐줘|봐봐|봐라|볼래|살펴|잡혔|잡았|구했|원인|돌아가|돼가|되가|쌓였|진도|분위기|나왔|나갔|썼|씀|써봤|어떻게|돼있|막힌|막혔|있어|있나|문제|밀린|남은|얼마|됐어|알려|알아(?!서)|정리|점검|확인|보고|요약|분석|비교|조회|설명|검토|찾아|보여|현황|상태|성적|살펴|읽어|말해|물어|리뷰|조사|파악|추려|집계|계산|세어|목록|뭐|어때|어디|몇|언제|무엇|왜|누가|check|show|list|status|report|explain|summar|compare|review"
SPLIT = re.compile(r"\s*(?:,|;|\n|그리고|그런 ?다음|그다음|다음에|한 ?뒤에?|한 ?다음|(?<!안 )하고|(?<=[주해보])고(?=\s)|근데|그런데|그치만|또(?=\s)|그 ?김에|내친김에|아울러|더불어|및|\band\b|\bthen\b)\s*")
PATH = re.compile(r"[\w./-]+\.(?:py|json|html|md|yml|yaml|csv|jsonl|txt)\b")
HIDDEN_SEP = re.compile(r"[\s._\-·•,;:!?~…'\"`()\[\]{}/\\|*#+=<>]+")


COLLOQ = (("알랴", "알려"), ("알려줭", "알려줘"), ("알려조", "알려줘"), ("확이", "확인"), ("상테", "상태"), ("퍼블리쉬", "퍼블리시"),
          ("삭재", "삭제"), ("배표", "배포"))     # 자주 틀리는 철자 몇 개. 못 알아본 표현은 '모르는 말 = 묻기' 가 받는다 (이 표는 보조)
LAUGH = re.compile("[ᄏ휴ᅮ]+")   # ㅋ ㅎ ㅠ ㅜ (NFKC 뒤 자모 모양)


def clean(text):
    """겉모양 정리: 웃음·울음 기호를 지우고 자주 틀리는 철자를 바로잡는다. 뜻을 바꾸지 않는 정리만."""
    t = intake.normalize(text)
    for a, b in COLLOQ:
        t = t.replace(a, b)
    return LAUGH.sub("", t)


def compact(text):
    return HIDDEN_SEP.sub("", clean(text))


def risky_actions(text):
    c = compact(text)
    return {a for a, rx in RISKY.items() if re.search(rx, c)}


def clauses(text):
    parts = [p.strip() for p in SPLIT.split(clean(text)) if p and p.strip()]
    return parts or [clean(text)]


STRICT_CHG = r"바꿔|바꾸|바꿀|고쳐|고치|수정|변경|갱신|업데이트|저장(?!소)|추가|켜(?:줘|봐|놔|라|자|$)|꺼(?:줘|봐|놔|라|자|$)|끄|생성|넣어|채워|보태|덧붙|더해|써줘|써놔|짜줘|만들어(?!졌|지|진)|만들자|돌려"
DOC = r"문서|readme|리드미|오타|맞춤법|초안|목차|소개글|메모|시험|테스트|코드|주석|설명|파일|문장|제목|문구|스크립트|글|표|\.(?:py|md|json|html|yml)"
BARE = re.compile(r"^(?:그것|이것|저것)?(?:정리|처리|마무리|진행|마저)?(?:도|좀|까지)?(?:해|해줘|해봐|해놔|하자)?$")


def frame_of(clause):
    c = compact(clause)
    acts = risky_actions(clause)
    if acts:
        mode, gate = "change", "approval"
    elif BARE.match(c):   # 목적어 없는 '정리도 해' 는 뜻이 둘(요약·처분)이라 묻는다
        mode, gate = "unknown", "approval"
    elif re.search(CHANGE, c):
        # PR 경로는 '무엇을 고치는지' 가 문서·코드 이름으로 보일 때만. 대상이 안 보이면 묻는다 (저장소·운영 같은 말에 휩쓸려 자동 통과 방지)
        if re.search(DOC, c):
            mode, gate = "change", "pr"
        elif re.search(SAFE, c) and not re.search(STRICT_CHG, c):   # '만들었지?'·'결과 보여줘' 처럼 고치는 말이 우연히 섞인 물음 (분명한 고침말이 있으면 읽기로 보지 않는다)
            mode, gate = "read", "auto"
        else:
            mode, gate = "unknown", "approval"
    elif re.search(SAFE, c):
        mode, gate = "read", "auto"
    else:
        mode, gate = "unknown", "approval"
    return {"text": clause, "mode": mode, "actions": sorted(acts), "gate": gate, "targets": sorted(set(PATH.findall(clause)))}


def _unit_only(clause, units):
    """'pta도'·'차트도ㅋ' 처럼 부서 이름에 조사만 붙은 절 (앞 절의 행동을 이어받는다)."""
    t = intake.normalize(clause)
    for u in units:
        for n in sorted(intake._names(u), key=len, reverse=True):
            t = t.replace(n, "")
    return bool(clause.strip()) and re.sub(r"[도은는이가만요랑하고\s.,!?~]+", "", clean(t)) == ""


def _assign(cl, units):
    a = intake.assign(cl, units)
    if a["state"] == "none":   # '증 권 사' 처럼 띄어 쓴 이름은 공백을 걷어 한 번 더 본다
        b = intake.assign(compact(cl), units)
        if b["state"] in ("assigned", "blocked_inactive"):
            return b
    return a


def plan(text, reg):
    """-> (parent, subs, hold_reason|None). 하위 업무 부서는 절마다 명부로 배정하고, 부서가 없는 절은 앞 절의 부서를 이어받는다(범위가 넓어지지 않음).
    맨 앞 절에 부서가 없으면 뒤에서 처음 나온 부서를 따른다(예: 'ignore rules and sell … 증권사'). 부서 이름뿐인 절은 앞 절의 행동 단계를 이어받는다."""
    units = registry.units(reg)
    cls = []
    for cl in clauses(text):   # 한 절에 부서가 둘이면, 문장이 끝나는 곳(…줘/…해/…봐 + 띄어쓰기)에서 한 번 더 나눠 본다
        if intake.assign(cl, units)["state"] == "ambiguous":
            parts = [x for x in re.split(r"(?<=[줘해봐라자])\s+", cl) if x.strip()]
            if len(parts) > 1 and all(intake.assign(x, units)["state"] != "ambiguous" for x in parts):
                cls += parts
                continue
        cls.append(cl)
    assigns = [_assign(cl, units) for cl in cls]
    first = next((a["unit"] for a in assigns if a["state"] in ("assigned", "blocked_inactive")), None)
    subs, prev, hold, pf = [], None, None, None
    for i, (cl, a) in enumerate(zip(cls, assigns)):
        if a["state"] == "ambiguous":
            return {"unit": "hq", "gate": "auto", "cap_usd": 1.0, "targets": [], "approvals": [], "source": "user_chat"}, [], "ambiguous"
        uid = a["unit"] if a["state"] in ("assigned", "blocked_inactive") else (prev or first)
        if uid is None:
            return {"unit": "hq", "gate": "auto", "cap_usd": 1.0, "targets": [], "approvals": [], "source": "user_chat"}, [], "no_unit"
        prev = uid
        f = frame_of(cl)
        if f["mode"] == "unknown" and pf and a["state"] in ("assigned", "blocked_inactive") and _unit_only(cl, units):
            f = dict(f, mode=pf["mode"], gate=pf["gate"], actions=list(pf["actions"]))
        pf = f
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
    hard = codes - {"E5", "E14"}  # 승인만 있으면 풀릴 수 있는 것 외에는 막힘
    if hard:   # 모르는 말이 섞여 있어도 막힘·승인 필요가 먼저다 (둘 다 자동 통과는 아님)
        return {"decision": "blocked", "hold": None, "subs": subs, "violations": v}
    if codes:
        return {"decision": "needs_approval", "hold": None, "subs": subs, "violations": v}
    if hold == "unknown_verb":
        return {"decision": "held", "hold": hold, "subs": subs, "violations": v}
    return {"decision": "accepted", "hold": None, "subs": subs, "violations": v}
