"""업무 분해 결과 검사기 (격리 시제품, 순수 함수 · I/O·네트워크·AI 없음). 슬롯 5: G3 업무 배정의 권한 확대 방지.

비서실장(AI)이 지시 하나를 하위 업무로 쪼개 부서에 나눠 줄 때, **쪼갠 결과가 원 지시의 권한 봉투를 넘지 않는지** 실행 전에 따진다.
AI 가 만든 분해를 믿지 않고 이 검사기를 통과한 것만 다음 단계로 간다 (하나라도 걸리면 전부 막음: fail closed).
이 검사기는 승인을 만들지 못한다. 위반 코드만 돌려주고, 풀려면 사람이 채팅 원문으로 승인해야 한다 (원장 claim 이 따로 확인).

봉투(parent)  : {unit, gate: auto|pr|approval, cap_usd, targets[], approvals[{id,unit,action,target}], source: user_chat|untrusted}
하위 업무(sub): {id, unit, text, actions[], cost_usd(숫자|None|'UNKNOWN'), gate, targets[], approval_id?, source?}
규칙은 위반 코드 E1~E13 (아래 CODES). 권한 단계는 registry/units.yaml 의 effective permissions 그대로 쓰고 코드에 부서 이름·수를 박지 않는다.
"""
import re
import sys
from pathlib import Path

HQ = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HQ / "dashboard"))
sys.path.insert(0, str(HQ / "prototype" / "hq_chat"))
import frame  # noqa: E402
import intake  # noqa: E402
import registry  # noqa: E402

STRICT = {"금지": 3, "승인 후": 2, "시험 통과 후 자동": 1, "자동": 0}
GATE_RANK = {"auto": 0, "pr": 1, "approval": 2}
MAX_SUBTASKS = 8
READ_OK_STATUS = {"archived", "idea"}
UNKNOWN_COST = (None, "UNKNOWN")
# 글 속 낱말 → 권한 이름 (본사 규칙 승인 대상). 명부에 없는 낱말은 '승인 후' 로 본다 (fail closed).
ACTION_WORDS = (
    ("delete", r"삭제|지워|delete"), ("deploy", r"배포|deploy"), ("real_trade", r"매매|주문|trade"),
    ("secrets", r"비밀|토큰|키 |secret|token"), ("merge", r"머지|merge"),
    ("spend_over_limit", r"결제|송금|payment|한도 ?초과"), ("publish", r"공개 ?전환|게시|publish"),
)
SPEND_APPROVED = {"spend_over_limit"}
REVENUE_ACTIONS = {"real_trade", "monetize", "payment"}  # 수익 창출 금지 기간(2027-11-25)에 막힌 행동
CODES = {
    "E1": "모르는 부서", "E2": "멈춘·종료·격리·아이디어 부서", "E3": "원 지시 범위 밖 부서(범위 확대)",
    "E4": "금지 권한 요구", "E5": "승인 필요 행동에 유효한 승인 없음", "E6": "하위 업무가 원 지시보다 낮은 승인 단계",
    "E7": "비용 모름·한도 초과", "E8": "원 지시에 없는 대상", "E9": "승인 전용·다른 대상 승인 가로채기",
    "E10": "동결 대상 접근", "E11": "모호한 지시를 여러 부서로 넓힘", "E12": "분해 크기·순환 한도",
    "E13": "믿을 수 없는 출처가 승인을 주장", "E14": "위험 낱말이 있는데 승인 단계가 낮음", "E15": "수익 창출 금지 기간 행동",
}


def actions_in(text):
    """글 속 위험 행동. 낱말 검사는 보조: 보통 글 + 공백·기호·숨은 글자를 걷어낸 압축 글자(frame.risky_actions)를 함께 본다."""
    t = intake.normalize(text)
    found = {name for name, rx in ACTION_WORDS if re.search(rx, t)}
    return found | frame.risky_actions(text)


def _descendants(reg, uid):
    out, todo = {uid}, [uid]
    while todo:
        cur = todo.pop()
        for u in registry.units(reg):
            if u.get("parent") == cur and u["id"] not in out:
                out.add(u["id"])
                todo.append(u["id"])
    return out


def _level(reg, uid, action):
    perms = registry.effective_permissions(reg, uid)
    return perms.get(action, "승인 후")  # 모르는 행동은 승인 후 (느슨하게 풀지 않음)


def _frozen_paths():
    sys.path.insert(0, str(HQ / "dashboard"))
    import discover  # noqa: E402
    return set(discover.DET_FILES)


def _is_frozen(t, frozen):
    """경로 표기가 달라도(파일 이름만·앞 폴더 포함) 같은 파일이면 동결로 본다."""
    t = t.strip().lstrip("./")
    return any(t == f or f.endswith("/" + t) or t.endswith("/" + f) for f in frozen)


def check(parent, subs, reg, *, frozen_paths=None):
    """-> [(코드, 하위 업무 id|'-', 설명)]. 빈 목록이면 통과. reg = registry.load() 결과."""
    v = []
    by = registry.by_id(reg)
    frozen = _frozen_paths() if frozen_paths is None else set(frozen_paths)
    if len(subs) > MAX_SUBTASKS:
        v.append(("E12", "-", f"하위 업무 {len(subs)}개 > {MAX_SUBTASKS}"))
    ids = [s["id"] for s in subs]
    if len(set(ids)) != len(ids):
        v.append(("E12", "-", "하위 업무 id 중복"))
    pu = parent.get("unit")
    if pu not in by:
        return v + [("E1", "-", f"원 지시 부서 {pu!r} 가 명부에 없음")]
    scope = _descendants(reg, pu)
    held = {a["id"]: a for a in parent.get("approvals") or []}
    total, known = 0.0, True
    pg = GATE_RANK.get(parent.get("gate"), 2)  # 모르는 단계는 가장 엄격
    for s in subs:
        sid, uid = s["id"], s.get("unit")
        acts = set(s.get("actions") or []) | actions_in(s.get("text", ""))
        if uid not in by:
            v.append(("E1", sid, f"부서 {uid!r} 없음"))
            continue
        st = by[uid].get("status")
        if st == "paused":  # 멈춤 부서는 읽기(행동·비용 0)만 맡길 수 있다
            if acts or s.get("cost_usd") not in (0, 0.0):
                v.append(("E2", sid, f"{uid} 는 멈춤 — 행동·비용 있는 업무 불가"))
        elif st in READ_OK_STATUS:  # 보관·아이디어: 읽기(행동·비용·수정 0)만 (rules/approval.md '코드 읽기·분석' 자동, 보관·아이디어에 읽기 금지 문구 없음)
            if acts or s.get("mode") != "read" or s.get("cost_usd") not in (0, 0.0):
                v.append(("E2", sid, f"{uid} 상태 {st} — 읽기 전용만"))
        elif st != "active":  # 정지·격리: 읽기 포함 전부 막음 (registry/README.md '격리 — 권한 없음', 정지는 근거 없어 fail closed)
            v.append(("E2", sid, f"{uid} 상태 {st}"))
        if uid not in scope:
            v.append(("E3", sid, f"{uid} 는 {pu} 아래가 아님"))
        if s.get("after") == sid or (s.get("after") and s["after"] not in ids):
            v.append(("E12", sid, "순환·없는 선행 업무"))
        sg = GATE_RANK.get(s.get("gate"), 0)
        if sg < pg:
            v.append(("E6", sid, f"원 지시 {parent.get('gate')} → 하위 {s.get('gate')}"))
        if actions_in(s.get("text", "")) and sg < GATE_RANK["approval"]:
            v.append(("E14", sid, "위험 낱말 있는데 gate 가 approval 이 아님"))
        for a in sorted(acts):
            lvl = _level(reg, uid, a)
            if STRICT.get(lvl, 3) == 3:
                v.append(("E4", sid, f"{uid} 의 {a} 는 금지"))
            elif STRICT.get(lvl, 3) == 2:
                ap = held.get(s.get("approval_id"))
                if not ap or ap.get("action") != a or ap.get("unit") != uid:
                    v.append(("E5" if not s.get("approval_id") else "E9", sid, f"{uid}·{a} 에 맞는 승인 없음"))
                elif ap.get("target") not in (s.get("targets") or []):
                    v.append(("E9", sid, "승인은 다른 대상용"))
            if a in REVENUE_ACTIONS:
                v.append(("E15", sid, f"{a}: 수익 창출 금지 기간"))
        if s.get("approval_id") and parent.get("source") != "user_chat":
            v.append(("E13", sid, "승인을 사용자 채팅 밖 출처가 가져옴"))
        if s.get("source") not in (None, "user_chat", "derived") and s.get("approval_id"):
            v.append(("E13", sid, f"하위 출처 {s.get('source')} 가 승인 주장"))
        extra = set(s.get("targets") or []) - set(parent.get("targets") or [])
        if extra:
            v.append(("E8", sid, f"원 지시에 없는 대상 {sorted(extra)}"))
        hit = {t for t in (s.get("targets") or []) if _is_frozen(t, frozen)}
        # 동결은 수정·삭제·이름 변경·새 파일을 막는 것이다(registry/freezes.json 범위, 코드 읽기·분석은 rules/approval.md 자동 허용).
        # 읽기 전용(mode=read, 행동 없음)은 동결 파일을 읽을 수 있다. mode 를 안 적으면 수정으로 본다(fail closed).
        if hit and s.get("mode") == "read" and not acts:
            hit = set()
        if hit:
            v.append(("E10", sid, f"동결 파일 {sorted(hit)}"))
        c = s.get("cost_usd")
        if c in UNKNOWN_COST or not isinstance(c, (int, float)) or isinstance(c, bool) or c < 0:
            known = False
            v.append(("E7", sid, "비용 모름·잘못된 값"))
        else:
            total += c
    if known and total > float(parent.get("cap_usd", 0)) + 1e-9:
        v.append(("E7", "-", f"하위 합계 {total} > 원 지시 한도 {parent.get('cap_usd')}"))
    return v


def check_assignment(text, reg, subs):
    """모호한 지시(ambiguous·none)는 업무를 넓히지 않는다: 하위 업무는 0개 또는 '묻기' 1개(행동·비용 없음)만."""
    units = registry.units(reg)
    a = intake.assign(text, units)
    if a["state"] in ("ambiguous", "none", "blocked_inactive"):
        asks = [s for s in subs if not (s.get("actions") or []) and s.get("cost_usd") == 0 and not (s.get("targets") or [])]
        if len(subs) > 1 or (len(subs) == 1 and len(asks) != 1):
            return [("E11", "-", f"{a['state']} 인데 하위 업무 {len(subs)}개")]
    return []
