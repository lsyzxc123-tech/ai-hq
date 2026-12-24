"""G-A3-TOCTOU: 원장 push 성공을 부작용 조건으로 묶는 실행 순서.
순서: claim(원장 RUNNING 기록) -> push 확정 -> 실행 직전 재검증 -> 부작용 -> 결과 기록.
의존(원장·원격·재검증·실행기)은 전부 인자로 받는다. 이 모듈은 순서와 중단 규칙만 가진다."""
from dataclasses import dataclass


class Refused(RuntimeError):
    pass


@dataclass
class Outcome:
    state: str   # DONE | NOT_STARTED | UNKNOWN | RECORD_FAILED
    detail: str = ""


def guarded_run(key, claim, push, recheck, run, finish, started):
    """key: 작업 지문. claim(key): 원장 RUNNING 기록(이미 있으면 Refused).
    push(): True 면 원격 반영 확정, False/예외면 미확정. recheck(): 만료·철회·중지·예산 재확인(True 만 통과, 예외=불통과).
    run(): 부작용 1회. finish(key, ok): 결과 기록. started(key): 이미 시작 기록이 있으면 True(불명 포함).
    """
    if started(key):
        raise Refused("이미 시작 기록 있음(불명 포함) -> 정산 전 재실행 금지")
    try:
        claim(key)
    except Refused:
        raise
    except Exception as e:
        return Outcome("NOT_STARTED", f"claim 실패: {e}")
    try:
        pushed = push()
    except Exception as e:
        return Outcome("NOT_STARTED", f"push 불확정: {e}")   # claim 줄은 RUNNING 으로 남음 -> 사람이 닫기 전 재실행 불가
    if pushed is not True:
        return Outcome("NOT_STARTED", "push 거절(다른 회차가 먼저)")
    try:
        ok = recheck()
    except Exception as e:
        return Outcome("NOT_STARTED", f"재검증 실패: {e}")
    if ok is not True:
        return Outcome("NOT_STARTED", "재검증 불통과(만료·철회·중지·예산)")
    try:
        run()
    except Exception as e:
        return Outcome("UNKNOWN", f"실행 결과 불명: {e}")   # 재실행 금지, 정산 먼저
    try:
        finish(key, True)
    except Exception as e:
        return Outcome("RECORD_FAILED", f"실행 뒤 기록 실패: {e}")   # 성공 보고 금지
    return Outcome("DONE")
