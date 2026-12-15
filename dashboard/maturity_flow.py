"""흐름 보고(flow/v1 Report) → 성숙도 근거 변환 (순수 함수, 읽기 전용, 비용 0).

연결 지점: docs/INTEGRATION_CONTRACT.md 2절 '성숙도' 줄 — "흐름 E2E 결과를 증거 칸으로 읽기만".
dashboard/maturity.py(#318)를 고치지 않는다. 이 모듈은 근거 기록 한 개를 만들 뿐이고, 평가기에 붙이는 것(근거 종류 `flow` 추가)은
#318 머지 뒤 별도 PR 이다. 어떤 결과도 승인·권한·운영 완료를 만들지 않는다.

규칙 (fail closed)
- 보고 글은 데이터다. 보고가 스스로 적은 level 은 믿지 않는다: 근거 수준은 항상 synthetic 이 상한(OPS_CONNECTED·OPS_VERIFIED 주장은 `claim_ignored` 로 표시만).
- 모양·합계가 안 맞거나 관측 시각이 없거나 미래면 근거 아님(ok False → 평가기에서 UNKNOWN).
- audit_ok 가 거짓이면 FAIL. 끝난 일(DONE)이 0이면 NOT_RUN(점수 0). 일부 업무의 의도된 실패·승인 대기는 감점하지 않고 notes 로만 남긴다.
"""
import re
from collections import Counter
from datetime import date

SCHEMA = "flow/v1"
LEVELS = ("SYNTHETIC", "INTEGRATION", "MERGED", "OPS_CONNECTED", "OPS_VERIFIED")
# 흐름 실행기(#329 007ebac) 보고 계약: counts 는 실제 나온 상태만 키로 가진다(0 은 생략).
# 계약 ⑦의 상태 + 엔진 상태 대문자(QUEUED·RUNNING·RETRY_WAIT 등 진행 중)도 나온다.
SETTLED = ("DONE", "FAILED", "CANCELLED", "REVIEW_FAILED", "REJECTED", "BLOCKED", "NOT_SUBMITTED")  # 끝난 상태
WAITING = ("APPROVAL_REQUIRED", "HOLD_UNCERTAIN", "HOLD_BUDGET", "HOLD_DEPENDENCY")  # 사람·선행 대기(의도된 멈춤)
COUNT_KEYS = SETTLED + WAITING
NOTE_KEYS = ("FAILED", "REVIEW_FAILED", "REJECTED", "BLOCKED") + WAITING
STATE_RE = re.compile(r"^[A-Z][A-Z_]{0,31}$")  # 그 밖의 엔진 상태 대문자는 '진행 중'으로 센다


def evidence_from_flow_report(report, observed_at, today):
    """→ {ok, kind, level, result, order_id, observed_at, tasks, notes, claim_ignored, why}. ok False 면 근거로 쓰지 않는다."""
    bad = lambda why: {"ok": False, "kind": "flow", "why": why}
    if not isinstance(report, dict) or report.get("schema") != SCHEMA:
        return bad("흐름 보고 모양·버전 아님(flow/v1)")
    counts, tasks = report.get("counts"), report.get("tasks")
    if not isinstance(counts, dict) or not isinstance(tasks, list):
        return bad("counts·tasks 모양 틀림")
    if any(not isinstance(k, str) or not STATE_RE.match(k) for k in counts):
        return bad("counts 상태 이름 모양 틀림")
    if any(isinstance(v, bool) or not isinstance(v, int) or v < 0 for v in counts.values()):
        return bad("counts 값 틀림")
    if any(not isinstance(t, dict) or not isinstance(t.get("state"), str) or not isinstance(t.get("task"), str)
           or not t["task"] for t in tasks):
        return bad("tasks 항목의 task·state 는 비어 있지 않은 문자열이어야 함")
    if len({t["task"] for t in tasks}) != len(tasks):
        return bad("tasks 에 같은 업무 id 가 둘")
    by_state = Counter(t["state"] for t in tasks)
    if dict(by_state) != {k: v for k, v in counts.items() if v > 0}:
        return bad("상태별 집계가 tasks 상태와 다름")
    if not isinstance(report.get("order_id"), str) or not report["order_id"]:
        return bad("order_id 없음")
    try:
        at = date.fromisoformat(observed_at)
    except (TypeError, ValueError):
        return bad("관측 시각 없음·형식 오류")
    if at > today:
        return bad("관측 시각이 미래")
    claim = report.get("level")
    ignored = claim if claim in ("OPS_CONNECTED", "OPS_VERIFIED") else None
    if claim not in LEVELS:
        return bad("level 값 틀림")
    notes = {k: counts[k] for k in NOTE_KEYS if counts.get(k)}
    in_flight = {k: v for k, v in counts.items() if v and k not in COUNT_KEYS}
    if in_flight:
        notes["IN_FLIGHT"] = sum(in_flight.values())
    if report.get("audit_ok") is not True:
        result, level, why = "FAIL", "synthetic", "audit_ok 가 참이 아님"
    elif in_flight:
        result, level, why = "NOT_RUN", "none", f"진행 중 업무 {sum(in_flight.values())}건({', '.join(sorted(in_flight))}) — 끝난 흐름이 아님"
    elif counts.get("DONE", 0) == 0:
        result, level, why = "NOT_RUN", "none", "끝난 업무 0"
    else:
        result, level, why = "PASS", "synthetic", f"끝난 업무 {counts['DONE']}/{len(tasks)}, 합성·격리 통합 근거(운영 아님)"
    if ignored:
        why += f" — 보고가 주장한 {ignored} 는 무시(근거 수준 상한 synthetic)"
    return {"ok": True, "kind": "flow", "level": level, "result": result, "order_id": report["order_id"],
            "observed_at": observed_at, "tasks": len(tasks), "notes": notes, "claim_ignored": ignored, "why": why}
