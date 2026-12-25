"""G-A3-TOCTOU: 원장 push 성공을 부작용 조건으로 묶는 실행 순서 (격리 합성 구현).

순서: started 조회 -> claim(원자적 유일 삽입) -> push(원격 조건부 반영) -> 재검증 -> 부작용 1회 -> 결과 기록.
이 모듈은 순서·중단 규칙·상태 전이만 가진다. 원장·원격·재검증·실행기는 포트(인자)로 받고, 모든 포트는
**명시적 영수증(dict)** 을 돌려줘야 한다. 예외·None·False·모양이 다른 값은 전부 '미확정'이며 성공으로 안 본다.

영속 원장 상태(포트 record 로 남김, 전이는 한 방향):
  CLAIMED        claim 확정, 아직 push 전
  PUSH_REJECTED  원격이 확정 거절(다른 회차가 먼저) -> 실행 0, 닫힘, 같은 지문 새 시도 허용
  PUSH_UNKNOWN   push 응답 소실·예외·모양 오류 -> 원격 반영 불명, 정산 전 재실행 금지
  RECHECK_DENIED push 뒤 재검증 불통과·조회 실패 -> 실행 0 이지만 원격엔 반영됨, 사람이 정산해야 닫힘
  EXEC_UNKNOWN   실행 결과 불명 -> 정산 전 재실행 금지, 성공 기록 금지
  EXEC_REFUSED   실행기가 명시적으로 안 했다고 답함 -> 정산 후에만 재시도
  DONE           실행 영수증 + 기록 확정
기록(record) 자체가 실패하면 이전 상태가 그대로 남는다(= 미결 유지). 자동 만료만으로 열린 상태를 풀지 않는다.
예외 원문은 남기지 않고 예외 종류만 남긴다(비밀값이 섞이지 않게).
"""
import hashlib
import json
import re
from dataclasses import dataclass

KEY_RE = re.compile(r"[0-9a-f]{64}")
ID_RE = re.compile(r"[A-Za-z0-9_.:-]{8,64}")
RECHECK_FIELDS = ("approval", "expiry", "revoked_absent", "not_stopped", "budget_reserved", "owner")
FP_FIELDS = ("task", "kind", "target", "inputs_sha256", "approval_id", "executor")


class Refused(RuntimeError):
    pass


def fingerprint(**fields):
    """작업 지문 = 고정 필드 집합의 정규 JSON sha256. 필드가 모자라거나 남으면 거부(승인 뒤 지문이 바뀌면 다른 작업)."""
    if set(fields) != set(FP_FIELDS) or not all(isinstance(v, str) and v for v in fields.values()):
        raise ValueError("지문 필드 불일치: 정확히 %s" % (FP_FIELDS,))
    return hashlib.sha256(json.dumps({k: fields[k] for k in FP_FIELDS}, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True)
class Outcome:
    state: str              # 영속 원장 상태 이름(위 표) 또는 CLAIM_UNKNOWN
    executed: object        # True | False | "UNKNOWN"
    pushed: object          # True | False | "UNKNOWN"
    retryable: bool         # 사람 정산 없이 같은 지문을 새 시도로 다시 큐에 넣어도 되는가
    recorded: bool          # state 가 영속 원장에 실제로 적혔는가(False 면 이전 상태가 남음)
    success: bool = False   # DONE 이고 기록 확정일 때만 True
    detail: str = ""


def _rx(x, ctx, extra=(), **want):
    """엄격 영수증: 키 집합이 정확히 {key, claim_id} + want + extra 이고, key·claim_id 가 ctx 와 같고, want 값은 값·자료형이 같아야 함.
    여분 필드·누락·모순은 전부 불일치(=미확정)."""
    if not isinstance(x, dict) or set(x) != {"key", "claim_id"} | set(want) | set(extra):
        return False
    if x["key"] != ctx["key"] or x["claim_id"] != ctx["claim_id"]:
        return False
    return all(x[k] == v and type(x[k]) is type(v) for k, v in want.items())


def guarded_run(key, claim_id, ports):
    """ports: 객체. 필요한 메서드(전부 ctx={'key','claim_id'} 를 받음, 영수증은 key·claim_id 를 되돌려야 함):
      started(ctx)        -> {"present": False, key, claim_id}  확정 부재만 통과(다른 작업·회차의 부재는 불통과). 예외·그 밖은 차단
      claim(ctx)          -> {"claimed": True, key, claim_id}  원자적 유일 삽입. 이미 있으면 {"claimed": False, "dup": True, key, claim_id}
                             (claimed·dup 동시 True 같은 모순·여분 필드는 CLAIM_UNKNOWN)
      push(ctx)           -> {"pushed": True|False, key, claim_id}  원격 예상 HEAD 조건부 갱신 결과(True=반영, False=확정 거절)
      recheck(ctx)        -> {key, claim_id, "checks": {approval,expiry,revoked_absent,not_stopped,budget_reserved,owner: True}}  push 뒤 최신 값
      run(ctx)            -> {"executed": True, "effect_id": str, key, claim_id}  | {"executed": False, key, claim_id}
      record(ctx, state, detail) -> {"recorded": True, key, claim_id}   영속 상태 전이(같은 ctx 에 대해)
    모든 영수증은 키 집합이 정확히 위와 같아야 한다(여분 필드·누락=미확정).
    """
    if not isinstance(key, str) or not KEY_RE.fullmatch(key) or not isinstance(claim_id, str) or not ID_RE.fullmatch(claim_id):
        raise ValueError("key(sha256 hex)·claim_id 형식 오류")
    ctx = {"key": key, "claim_id": claim_id}

    def rec(state, executed, pushed, retryable, detail="", success=False):
        try:
            r = ports.record(dict(ctx), state, detail)
            ok = _rx(r, ctx, recorded=True)
        except Exception:
            ok = False
        return Outcome(state if ok else (state + "(기록 못 함)"), executed, pushed, retryable and ok, ok, success and ok, detail)

    try:
        s = ports.started(dict(ctx))
    except Exception as e:
        raise Refused("started 조회 불확정 -> 실행 금지(%s)" % type(e).__name__)
    if not _rx(s, ctx, present=False):
        raise Refused("이미 시작 기록 있음 또는 확정 부재 아님 -> 정산 전 재실행 금지")
    try:
        c = ports.claim(dict(ctx))
    except Exception as e:
        return Outcome("CLAIM_UNKNOWN", False, False, False, False, False, "claim 예외 %s" % type(e).__name__)
    if _rx(c, ctx, claimed=False, dup=True):
        raise Refused("claim 중복(다른 회차가 같은 지문을 이미 가짐)")
    if not _rx(c, ctx, claimed=True):
        return Outcome("CLAIM_UNKNOWN", False, False, False, False, False, "claim 영수증 불확정 -> push 안 함")
    try:
        p = ports.push(dict(ctx))
    except Exception as e:
        return rec("PUSH_UNKNOWN", False, "UNKNOWN", False, "push 예외 %s" % type(e).__name__)
    if _rx(p, ctx, pushed=False):
        return rec("PUSH_REJECTED", False, False, True, "원격 확정 거절")
    if not _rx(p, ctx, pushed=True):
        return rec("PUSH_UNKNOWN", False, "UNKNOWN", False, "push 영수증 불확정")
    try:
        r = ports.recheck(dict(ctx))
        checks = r.get("checks") if isinstance(r, dict) else None
        ok = _rx(r, ctx, extra=("checks",)) and isinstance(checks, dict) and set(checks) == set(RECHECK_FIELDS) and all(checks[k] is True for k in RECHECK_FIELDS)
    except Exception:
        ok = False
    if not ok:
        return rec("RECHECK_DENIED", False, True, False, "재검증 불통과·조회 실패")
    try:
        x = ports.run(dict(ctx))
    except Exception as e:
        return rec("EXEC_UNKNOWN", "UNKNOWN", True, False, "실행 예외 %s" % type(e).__name__)
    if _rx(x, ctx, executed=False):
        return rec("EXEC_REFUSED", False, True, False, "실행기가 실행 안 함")
    if not (_rx(x, ctx, extra=("effect_id",), executed=True) and isinstance(x["effect_id"], str) and x["effect_id"]):
        return rec("EXEC_UNKNOWN", "UNKNOWN", True, False, "실행 영수증 불확정")
    out = rec("DONE", True, True, False, "effect=%s" % x["effect_id"], success=True)
    if not out.recorded:
        return Outcome("RECORD_FAILED", True, True, False, False, False, "실행됨, 기록 못 함 -> 성공 보고 금지·재실행 금지")
    return out
