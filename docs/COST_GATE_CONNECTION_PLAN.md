# 비용 게이트 연결 계획 (2026-12-11, 초안 · 연결 0 · 실제 유료 호출 0)

기준: `hq_cost/costgate.py`(#213). 호출 규약은 이것 하나(Venture 모양은 `hq_cost/adapter.py`).
공통 규칙: 키는 게이트가 있는 A1 실행 계정에만 · 호출당 $1 · 월 $50 · 초기 동시 1 · 승인(금액·횟수·만료) 필수 · 게이트 없음/장애 = 호출 안 함.

## 1. #213 머지와 운영 배포 승인 분리
| 단계 | 내용 | 효과 | 필요한 승인 |
|---|---|---|---|
| M1 모듈 머지 | `hq_cost/`·시험·문서만 main 에 들어감. 어디서도 import 안 함 | 운영 변화 0, 비용 0 | A등급 조건부 자동 머지 7조건 충족 시(별도 검토 세션 필요). 비용 관련이라 **S 해당 여부는 코디네이터 판정** — 애매하면 상위 |
| D1 A1 준비 | 계정 분리(`hqcost` 장부 소유 / `hqrun` 호출 / 감시 읽기 전용), 디렉터리 0700, 장부 생성 | 서버 변경 | **별도 사용자 승인** (서버 변경) |
| D2 승인 기록 | 사람이 `grant` (id·금액·횟수·만료·증거) | 허용 한도 생김 | 사용자 결정 카드마다 |
| D3 경로 연결 | 경로 1개씩 아래 순서로, 경로마다 PR 1개 | 해당 경로만 변화 | 경로마다 별도 승인(S) |
| D4 키 이전·제거 | 키를 A1 에만 두고 Actions·저장소 시크릿 제거 | 키 노출면 축소 | 사용자(키는 사용자만) |
머지(M1)는 D1~D4 어느 것도 허용하지 않는다. 각 단계는 독립으로 되돌릴 수 있다(M1=revert, D2=revoke, D3=PR revert).

## 2. 경로별 연결 계획 (우선순위순)
| # | 경로 | 지금 | 연결 방식 | 시험 | 비고 |
|---|---|---|---|---|---|
| 1 | securities `replay/decide.py` 배치 | 일·월 상한 우회, 별도 CSV | 제출 전 `reserve`(최악 비용=worst_cost, 배치라 단가 50%여도 **정가로 예약**), 제출 직후 `mark_sent`, 수거 때 `commit(합계)`; 제출 후 상태 저장 전 크래시는 PENDING | 합성 배치 응답 | 아래 3절 |
| 2 | chart `ask_tool`/`ask_ai`/`call_claude` | 금액 상한 없음, 재시도 중첩 | `Anthropic(max_retries=0)`, 시도마다 `attempt_id`, 호출 1곳(`call_claude`)만 감쌈 | 합성 클라이언트 | 아래 4절 |
| 3 | earnings 4개 클라이언트 | 성공만 기록 | 공통 `call` 래퍼 1개로 모아 `guarded_call` | #14·#15·#17 시험 재사용 | `runbudget` 는 입력 검증용으로 유지 |
| 4 | PTA `claude_api.complete` | 호출 뒤 기록, 상한 $50 | `budget.check` 앞에 `reserve`, `budget.record` 뒤에 `commit`; 장부는 이중 기록 기간 둠 | 합성(기존 TrialCap 시험 유지) | 유일 import 지점이라 가장 쉬움 |
| 5 | securities `llm.py` | 횟수 상한만 | `guarded_call` 로 교체, 횟수 상한은 유지 | 합성 | |
| 6 | Venture `analyst.py` | 장부·상한 없음 | 패치 0001 개정(`UnitGate.call`, C-18) | 패치 시험 | 서버 변경은 별도 승인 |
공통 완료 조건: 해당 경로의 합성 시험 + "게이트 미연결 → 호출 0" 시험 + 비용 장부 대조(잔차 ±$0.25).

## 3. replay/decide.py 조사 결과 (코드 읽기, 실행 없음)
- 유료 호출 3곳: `preflight`(messages.create 16토큰), `worst_cost`(count_tokens, 무료), `submit`(batches.create). 게이트 없음.
- 좋은 점: 제출 전 최악 비용(`count_tokens`×글자 비례 ×1.10 + 출력 max_tokens 전부)과 `spent()+worst > COST_CAP_USD` 확인, 재제출 1회 제한.
- 결함(1번은 합성 재현 완료: `audit/cost-night-1211/synth_replay_double_submit.py`, 가짜 클라이언트로 `batches.create` 2회 호출 확인 · 나머지는 코드 읽기):
  1. `batches.create` 직후 `write_json(STATE)` 전에 프로세스가 죽으면 배치는 만들어졌는데 `st["batches"]` 가 비어 있어 **다음 실행이 같은 배치를 다시 제출**할 수 있음(중복 과금 가능). 첫 배치는 기록이 없어 수거도 `spent()` 계산도 안 되므로 상한 $1 을 최악 약 2배 넘길 수 있음(실제 청구 UNKNOWN).
  2. `spent()` 는 수거된 결과만 합산. 제출했지만 아직 수거 안 된 배치의 최악 비용은 다음 제출의 상한 계산에 안 들어감(재제출은 수거 후라 현재 흐름에선 영향 작음).
  3. `collect()` 가 중간에 죽고 다시 돌면 `log_usage` 가 같은 결과를 두 번 기록(과대 계상, 안전한 방향) — 중복 방지 키 없음. **합성 재현 완료**(`audit/cost-night-1211/synth_replay_collect_crash.py`: 결과 3건 → 사용량 행 5개, spent $0.0050 vs 실제 $0.0030).
  4. `preflight` 의 응답은 성공 시에만 기록, 실패·끊김은 기록 없음(작음: 16토큰).
  5. 배치 단가(`BATCH_PRICE`)는 코드 상수 — 가격표와 다르면 상한이 틀어짐(UNKNOWN).
- 연결 시 필수 변경: 제출 **전에** 상태 파일에 "제출 시도 id" 를 쓰고 그 id 를 게이트 call_id 로 사용 → 크래시 후 재실행은 DuplicateCall 로 막힘.

## 4. chart 중첩 재시도 조사 결과
- 계층: `ask_ai` 2회 × `ask_tool` 3회 × SDK `max_retries=6`.
- 눈에 보이는 청구 호출 최대 6건(2×3, 각 max_tokens 3000). SDK 재시도까지 포함한 HTTP 시도는 최대 18회(한 `ask_ai` 시도 안에서 도구 없는 응답 2번 + 과부하 1번×SDK 7회 = 9, 그것을 2번). 처음 적은 42는 틀린 계산이라 정정. 합성 재현 완료(`audit/cost-night-1211/synth_chart_nested_retries.py`, 소스의 실제 함수 + 가짜 SDK, 실 SDK 동작은 NOT_RUN). SDK 재시도는 429·5xx·연결 오류에서만 일어나며 서버가 처리했는지 알 수 없어 **실청구는 UNKNOWN**.
- `ask_tool` 의 `ValueError`(도구 결과 없음) 재시도는 이미 청구된 응답을 버리고 다시 호출 → 같은 입력 토큰을 반복 청구.
- `ask_ai` 의 문서 주석("재시도 토큰까지 합산")과 달리 실패한 시도의 토큰은 반환 합계에 안 들어감(`USAGE` 에는 들어감).
- `tool_choice` 거부 시 `continue` 가 시도 횟수 1을 소모.
- `cost()` 는 모르는 모델이면 NaN 을 반환하고 `save_usage` 가 그대로 저장(숫자 오염).
- 연결 시 변경: `max_retries=0`, 재시도 한 계층만(총 3회), 시도마다 별도 예약, 모르는 모델은 호출 거절.

## 부록: 2차 검토(C-09~C-15) 이후 구분
- 연결 단위 구분: HTTP 요청 수(chart 최대 18) / 모델 처리 호출 수(청구되는 것으로 보이는 호출 최대 6) / 실제 청구 건수(UNKNOWN, Console 대조 전). 게이트 예약은 요청 1건당 1예약이며 SDK 재시도는 0으로 고정.
- replay D-01 중복 제출(decide.py 가 같은 배치를 두 번 제출할 수 있는 창)과 D-02 이중 기록(collect 중단 후 재실행이 같은 결과를 두 번 기록)은 **별개 결함**으로 관리. D-02 는 `record_items` 멱등으로 모듈에서 막힘, D-01 은 제출 전 `reserve_batch` 예약+제출 id 선기록이 연결 조건.
- 운영 연결 차단 조건: O-1 토큰 수 산출 / O-2 Venture 패치 개정 / O-3 실 SDK 접합 시험 / O-4 단가 재확인 / O-5 장부 소유 계정·실행 계정 분리 / O-6 복원 훈련 / O-7 replay D-01 제출 전 예약 / O-8 chart 중첩 재시도 제거(SDK 0·ask_ai·ask_tool 단일화) / O-9 Console 월 기준 UNKNOWN 해소.
