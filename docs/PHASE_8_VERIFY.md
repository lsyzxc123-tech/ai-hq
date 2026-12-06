# Phase 8 합성 전체 검증 (Claude, 2026-12-07)

사용자 12-07 지시 "Phase 7 독립 검토 및 Phase 8 검증 방향". 범위: **합성 검증만**. 실제 서버 배포·모델 호출·외부 연결·비용·권한 확대는 미승인이고, 운영 전환도 미승인이다.

## 1. 관문 증거 (단일 원본 = registry/stages.json)
- 관문마다 `evidence`(증거 기록 목록)·`checks`(담당 검증 항목)·`required_by`(그 관문이 닫혀야 시작할 수 있는 운영 전환 단계).
- 증거 기록 칸: `level`(synthetic 합성 / real 실제 / approval 사용자 승인) · `result`(PASS/FAIL/NOT_RUN) · `commit` · `env` · `method` · `basis` · `verifier` · `recheck`.
- 판정 `dashboard/gates.py` (읽기만):
  - NOT_RUN 은 PASS 가 아님. FAIL 이 하나라도 있으면 그 수준은 FAIL.
  - 합성과 실제는 따로 셈. **합성 PASS 만으로는 관문을 못 닫음**: approval 관문은 승인 기록, blocker·verify 관문은 실제 PASS 필요. 증거 없이 `closed` 면 시험 실패.
  - 합성 기록의 commit = `HEAD`: CI(Linux·Windows)가 매 커밋 다시 돌림. method 는 실제로 있는 시험 파일·클래스·메서드여야 함(없으면 오류).
  - 실제 기록의 commit = 40자 SHA, env = 실제 호스트 이름. recheck 경로가 그 커밋 뒤 바뀌면 RECHECK(재검증 필요)로 PASS 에서 뺌.
- 대시보드 '개발 단계' 칸이 관문별 [합성 · 실제] 상태와 운영 전환 단계를 보여 줌 (publish.py → gates.py).

## 2. 추가 검증 8개 → 기존 관문 배치 (중복 관문 대신 3개만 새로)
| 검증 | 관문 | 합성 시험 (tests/test_hq_phase8.py) | 합성 |
|---|---|---|---|
| V1 실행 경로 우회 차단 | G-P3-PRECALL·G-P4-SINGLE·G-P2-KEYS | `V1ExecutionPaths`: 공개 진입점 전부 분류(새 진입점은 분류 없으면 실패), 서명 없는 경로 거부, 위조 서명·미등록 실행기 거부, 비용 초과 보고 → 동결, 다른 부서 이름 요청 거부 | PASS |
| V2 키 교체·권한 회수 | G-P2-KEYS | `V2KeyRotation`: 권한 회수·주체 비활성 → 거부, 키 교체 뒤 옛 서명 거부, nonce 재사용 거부 | PASS |
| V3 배포본 무결성 | **G-P8-INTEGRITY** (새) | `V3Integrity`: `hq_core/integrity.py` 실행 파일 지문, 바뀜·추가·빠짐 탐지 | PASS |
| V4 장시간·동시·독점 | G-HOST·G-P3-PRECALL | `V4LongRunFairness`: 한 부서 대기열이 다른 부서를 굶기지 않음, 실행기 2개로 120건 — 작업·예산·감사 보존. 동시 프로세스는 test_hq_processes | PASS |
| V5 긴급 중단·복구·정산 | G-1B-SIDEFX·G-1B-RESTORE·G-P2-RESTORE | `V5EmergencyStop`: 중단 → 새 작업 없음·연장 거부 → 임대 만료 작업은 다시 안 돎(blocked), 귀책 UNKNOWN, 비용 모름 동결 → 본사 정산 → 해제 → 재개, 감사 사슬 정상 | PASS (복원 절차 자체는 G-1B-RESTORE 실제) |
| V6 유출 방지 | **G-P8-LEAK** (새) | `V6LeakPrevention`: 추적 파일 전체에서 자격 증명 형식 0, 게시 전 토큰 칸 차단, .gitignore 에 .env·키·DB 파일. numleak | PASS (실제 호스트 로그·백업은 실제 수준) |
| V7 감시 장애·알림 | **G-P8-ALERT** (새) | `V7Watchdog`: alerts.py 는 자료가 없으면 경고도 없음(조용한 실패) → `dashboard/watchdog.py` 가 자료 없음·못 읽음·14시간 넘게 안 바뀜·미래 시각 탐지 | PASS. 예약 연결·채팅 전달 확인은 NOT_RUN(실제) |
| V8 기억 오염·평가 조작·부서 대조 | G-P7-STORE | `V8MemoryIntegrity` + test_hq_memory_verify | PASS |

## 3. Phase 7 후속 (사용자 지시)
- **평가 표본·기간 사전 고정**: `register_plan(proposal, unit, baseline, trial, registered_at)` — 시험 기간 시작 뒤 등록은 거부. `run_registered()` 는 그 부서·기간의 **모든** Hub 실행 결과를 씀(고르기 불가), 기간이 끝나야 계산.
- 근거 평가는 사전 등록 평가만 인정 (`hub_verifier` 가 Hub 기록으로 다시 계산해 같은 digest·improved 일 때만). 자유 입력 `evaluate()` 결과는 근거 아님.
- **개선 효과 = 품질·위험·비용**: 고정 규칙 `RULE2` — 성공률 +50‰, 부서 귀책·위험 유형(CONTROL·UNIT·UNKNOWN) 실패 비율이 늘지 않음, 비용 모름이면 판정 보류, 성공당 비용 증가 없음.
- **근거 부서 대조**: 부서 교훈은 자기 부서의 실행 결과·작업·평가만 근거로 (`verify.unit_of`).
- **근거 존재 ≠ 주장 타당성**: `review_claim()` — 작성자가 아닌 본사 승인자가 supported/disputed. disputed 는 안 내줌, 미검토는 `claim_status: unreviewed` 로 표시.
- **근거 보존·재현성**: Hub 실행 결과 보존을 24시간 → 90일(`OUTCOME_RETENTION_MS`)로. 귀책 판단은 그대로 최근 10분만 읽음. 근거 기록보다 오래 사는 교훈은 거부.
- **기억은 판단 자료**: memory.py 에 서명·관리 명령·DB 쓰기·승인·중단 호출이 없음을 시험으로 고정 → 권한·정책 자동 변경 근거가 될 수 없음.
- 남은 것(G-P7-STORE, 실제): 계획 등록 시각을 서명·감사 사슬에 묶기(지금은 호출자 값), 교훈 저장소 영속화.

## 4. 이번에 찾아 고친 것
- 실행 결과 24시간 삭제 → 교훈 근거·평가 재현이 하루 뒤 사라짐 → 90일 보존.
- 한 부서의 대기열이 실행기를 독점(먼저 넣은 순서만 봄) → Hub 공평 분배: 대기 작업이 있는 부서 중 가장 오래 못 받은 부서부터(작업 보존: 그 부서 작업이 못 돌면 원래 순서). 비용은 최근 5,000 기록만 읽어 일정.
- 감시 자료가 멈추면 경고도 멈춤 → watchdog (alerts.py 는 A2 고정이라 안 건드림).

## 5. 점진적 운영 전환 (registry/stages.json `cutover`)
| 단계 | 내용 | 시작 조건 |
|---|---|---|
| C1 합성 통합 검증 | 지금. 검증 8개 합성 PASS, 합성 FAIL 0 | 사용자 지시(12-07) |
| C2 실제 호스트 격리 검증 | 실제 호스트, 실데이터·실모델·외부 연결 없음 | C1 끝 + required_by C2 관문(G-P2-KEYS·G-P2-MIGRATE·G-P8-INTEGRITY·G-P8-LEAK) 실제 PASS + 사용자 승인 |
| C3 제한적 시범 운영 | 한 부서·낮은 한도·실제 연결 일부 | C2 끝 + required_by C3 관문 전부 닫힘 + 사용자 승인 |
| C4 최종 운영 전환 | 필수 관문 전부 PASS·미해결 차단 0 | C3 끝 + 나머지 관문 + G-P8 승인 |
- 자율 루프 관문(G-A2-JUDGE·G-A3·G-A3-TOCTOU·G-A4-SIGN)은 자기 단계 순서를 따로 유지(A2 기준선·A3/A4 승인 조건 그대로). 성장 트랙 P9~14 는 계획만.
- 확인: `python dashboard/gates.py` (C2~C4 는 실제 증거·승인이 없어 '대기' 로만 나옴 — 시험으로 고정).

## 6. 하지 않은 것
실제 호스트·모델·계정·알림 전달 시험, 운영 전환, 예약 변경, A2 고정 파일 변경(alerts.py 는 읽기만).
