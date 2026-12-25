# C4 진입 관문 합격 기준 초안 (G-A3-TOCTOU · G-A4-SIGN)

> 2026-12-25 v3 (GPT 1·2회차 HOLD 반영) · **초안 — 승인 전 `registry/stages.json` 에 넣지 않음.** 기준은 결과 보기 전에 고정. 현재 두 관문은 `checks: []`·`evidence: []`.
> 구현 격리: `hq_c4/`(hq_core·`tools/c2_host.py` 밖 → C2 증거 고정 경로 불변). 운영에서 부르지 않음. **격리 합성 통과만으로 C4 PASS 아님**, 연결·registry 변경·운영 승인은 별개.

## G-A3-TOCTOU — 계약
**포트 영수증**: 모든 포트(started 포함)는 명시적 dict 영수증을 돌려주고 키 집합이 **정확히** `{key, claim_id}` + 그 포트의 필드여야 한다(여분 필드·누락·모순 조합[claimed·dup 동시 True 등]·다른 작업/회차의 key·claim_id 는 전부 '미확정', 성공 아님).
작업 지문 = 고정 필드 6개(task·kind·target·inputs_sha256·approval_id·executor)의 정규 JSON sha256 (필드 과부족 거부, 승인 뒤 입력이 바뀌면 다른 지문).

| 단계 | 규칙 | 미확정 시 |
|---|---|---|
| started(ctx) | `{"present": False, key, claim_id}` 자기 문맥의 확정 부재만 통과 | 예외·True·그 밖 → 실행 금지 |
| claim | 원자적 유일 삽입 영수증 | 미확정 → **push 금지**, CLAIM_UNKNOWN |
| push | 원격 예상 HEAD 조건부 갱신, 영수증이 자기 claim 을 되돌림 | 거절 확정 ≠ 반영 불명(PUSH_UNKNOWN) |
| recheck | push **뒤** 최신 6항목(승인·만료·철회·중지·예산 예약·소유권) 전부 True | 하나라도 아니거나 조회 실패 → 실행 0 |
| run | `{"executed": True, "effect_id"}` 영수증 | 그 밖 → EXEC_UNKNOWN(성공 기록 금지) |
| record | `{"recorded": True}` 영수증 | 실패 → 이전 상태 유지, 성공 보고 금지 |

**영속 상태 전이**(반환 Outcome = {state, executed, pushed, retryable, recorded, success}):
`CLAIMED` → `PUSH_REJECTED`(닫힘·재시도 가능, 기록돼야만) | `PUSH_UNKNOWN` | `RECHECK_DENIED`(원격엔 반영됨) | `EXEC_UNKNOWN` | `EXEC_REFUSED` | `DONE`.
NOT_STARTED 만 보고 재큐잉하지 않는다: 재시도는 `retryable=True`(PUSH_REJECTED·기록 확정) 일 때만. 나머지는 **정산(사람·증거) 전 재실행 금지**, 자동 만료로 풀지 않음. 기록 자체 실패 시 기존 미결 상태가 남음. 예외 원문은 남기지 않고 종류만(비밀값 방지).

| 시험 | 합성 시험 |
|---|---|
| T1 push 확정 거절 → 실행 0·PUSH_REJECTED·기록 실패면 retryable 아님 | `test_push_rejected_*` |
| T2 push 불명(예외·False·True·잘못된 영수증·남의 claim) → 실행 0·PUSH_UNKNOWN | `test_push_unknown_variants` |
| T3 재검증 6항목 각각 거부, 조회 실패·모양 오류·여분 필드 → 실행 0 | `test_recheck_*` |
| T4 실행 실패·불명·가짜 값 8종 → 성공 아님, 재시작 후 started 가 재실행 차단 | `test_run_failure_values_never_done`·`test_after_unknown_*` |
| T5 기록 실패값 7종 → RECORD_FAILED, 성공 보고 0 | `test_record_failure_values_not_success` |
| T6 barrier 동시 8회차(독립 로컬 원장+공유 조건부 원격) → 1 DONE·7 PUSH_REJECTED·예외 0·실행 1·완료 기록 1 | `test_concurrent_independent_ledgers_shared_remote` |
| 서로 다른 지문의 예산 경쟁 → 1 DONE·1 RECHECK_DENIED | `test_budget_contention_different_keys` |
| 호출 순서·인자·영속 상태 | `World.calls/states` 를 모든 시험이 검사 |

## G-A4-SIGN — 계약
줄 = 정확히 8필드 `{seq, prev, at, round, body, ledger, kid, sig}`. seq 양의 int(bool 제외)·연속, prev/sig 소문자 hex64 fullmatch, at = UTC 초 int(하한 2026-01-01·직전 이상·쓸 때 now+300초 이하, **절대 과거와 직전 대비 역행은 별개 검사**), round fullmatch(같은 회차는 연속 구간에서만 반복, 떠난 뒤 재등장 거부), body 는 dict·유한 JSON·64KB 이하·깊은 복사, 키 32바이트 이상 bytes, 원장 id·키 버전(kid) 일치.
쓰기·검증 모두 같은 `_shape` 를 쓴다. append 는 기존 사슬을 **기준점으로 확인한 뒤에만** 잇는다(기준점 없이 잇기 거부, 빈 원장 소실도 거부).
**기준점**(Anchor: ledger·env·kid·seq≥1·hash) 은 외부 독립 저장소의 신뢰값이고 **verify 에 필수**(초기화만 `mode="init"`: 빈 원장·기준점 없음). 다른 원장·환경·키 버전의 기준점 거부, 후퇴·같은 seq 다른 값 거부(cas), 조회 불가는 쓰기 거부, 꼬리(기준점 뒤 줄)는 `unprotected_tail` 로 **숨기지 않고 보고**.
`commit` = 줄 추가 + 기준점 cas: 기준점이 확정돼야 `complete=True`, 중간 중단·경쟁 패배는 complete=False(완료로 보지 말 것). 동시 writer 6개 → 정확히 1개만 complete.

| 시험 | 합성 시험 |
|---|---|
| S1 정상·진행 | `test_valid_and_progress` |
| S2 키 규칙(빈·짧음·None·str·bytearray·남의 키), 예외에 키 비노출 | `test_key_rules`·`test_exception_text_no_key_leak` |
| S3 쓰기측 at·round 검증(None·NaN·음수·float·bool·하한·역행·미래·\n 끝·길이) | `test_at_*`·`test_round_*` |
| S4 검증기 독립 위조 18종(올바른 키로 서명한 비정상 행) | `test_verifier_independent_row_forgeries` |
| S5 prev·seq·sig 하나씩만 틀린 fixture | `test_each_condition_individually` |
| S6 기준점: 필수·형식·0 seq·다른 원장/환경/키 버전·꼬리 보고·잘림·소실·분기·init 한정·후퇴·동시 writer·commit 중단 | `test_anchor_*`·`test_truncation_*`·`test_commit_*`·`test_concurrent_writers_*` |
| 변이 시험: 검사 한 줄씩 제거한 변이 전부 시험이 잡음 | 아래 '변이' |

**변이 확인**: 위 두 모듈의 핵심 검사(영수증·echo·재검증 6항목·기록 확인·예외 원문·at 하한/역행/미래·회차 재등장·필드 집합·기준점 해시/길이/필수/바인딩·cas 후퇴 등) 35곳을 각각 무력화했을 때 `tests.test_hq_c4` 가 실패함을 확인(생존 0). 스레드 시험은 `threading.excepthook` 로 미처리 예외를 수집해 실패로 전달(조용히 죽은 스레드의 거짓 통과 방지). A4 경쟁은 '같은 옛 기준점을 읽은 뒤 cas 경쟁'(전원 종료·예외 0·True 1·False 5)과 '늦게 읽은 쪽은 ChainError 로 명시 거부'를 나눠 검증.

## 한계 (숨기지 않기)
- HMAC 은 검증 키 보유자도 쓸 수 있다 → '키를 가진 쓰기 계정이 썼다'까지만. 역할 경계(쓰기 계정만 키, 검증자는 읽기 전용)는 A1 실제 증거 몫. 사람 서명 정정(공개 키 검증)은 C4 이후.
- 기준점 갱신 주기·미보호 꼬리 허용 한도·복원 절차·키 교체 절차는 정책으로 별도 고정 필요(이 PR 은 `unprotected_tail` 을 드러내는 데까지). 모든 완료 행 보호를 주장하려면 commit 의 complete 이전에 완료 보고 금지.
- 서버·원격·A1 증거는 NOT_RUN.

## OPERATIONAL 기준 (실행은 별도 승인, 격리 합성 통과와 별개)
**TOCTOU**: 격리 원격·무해한 실행 카운터·독립 프로세스로 경쟁 반복(T6) · T2 응답 소실 양쪽(반영 전/후) · T3 실제 정책 변경(push 중 철회 포함) · T4/T5 강제 중단 후 재시작에서 **중복 0·정산** · 원격 전후 SHA·claim id·지문·시각·이벤트 순서·실제 효과 수·최종 원장 대조 보존.
**SIGN**: 계정별 실제 키 읽기 권한과 원장 파일·부모 디렉터리 교체/삭제·기준점 갱신 권한을 따로 검증 · 정상 복원과 구사본·잘림·분기·외부 기준점 장애 거부를 **독립 검증자**가 재확인 · 키 값은 증거에서 제외.
**통합**: 검증 실패·기준점 불명 상태에서 실행 0 · 실행 후 서명 기록 실패 시 성공 보고·재실행 0 · 대상 빌드·설정·시험 수·합격 기준을 결과 전에 버전 고정 · 전체 회귀 + C2 영향 확인.
