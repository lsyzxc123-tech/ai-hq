# HQ 비용 게이트 설계 (초안, 2026-12-11 KST, 사용자 12-11 지시 3절 P1)

상태: **합성 시험까지 끝, 어디에도 연결 안 함.** 모듈 `hq_cost/costgate.py`, 시험 `tests/test_costgate.py`. 운영 연결은 동결·승인 뒤. 추가 비용 $0, 유료 호출 0.
`hq_core/` 밖에 둔 이유: `hq_core/*.py` 는 검증된 런타임 지문(`integrity.manifest`) 범위라 승인 없이 지문을 바꾸지 않으려는 것.

## 1. 먼저 조사한 것과 겹치는 정도
| 이미 있는 것 | 하는 일 | 이 게이트와의 관계 |
|---|---|---|
| PTA `core/trialcap.py` (TrialCap) | 시험 1건의 $ 상한. 예약(RESERVED)→확정(COMMITTED)→미확정(PENDING)→해제(RELEASED), 락 안 예약, SDK 재시도 0 | **같은 상태 이름·의미를 이어받음.** 단 메모리 안에서만 살고 프로세스가 죽으면 사라지며, 다른 프로세스와 못 나눔. 게이트가 이를 영속·전역으로 넓힌 상위 호환. 연결 때 TrialCap 은 게이트 위의 얇은 껍데기로 바꿀 수 있음(새 구현 아님) |
| PTA draft #56 (장애 모의시험 + 수정 2건) | 호출 중 끊김 → HOLD 기록, 거절된 plan 의 video_id 재사용 방지 | **겹치지 않음.** #56 은 PTA 안의 실행 흐름 수정. 게이트는 돈 장부. #56 이 "과금 불명 호출을 UNKNOWN/PENDING 으로 남길지"를 검토 사항 3으로 남겼는데 이 게이트가 그 답. #56 의 머지 전 검토 1(영상 단위 상한이 시도마다 리셋)은 게이트의 전역·월 상한이 막아 줌 |
| ai-hq Hub `reservations`·`unit_budgets` (policy.py) | 작업(job) 단위 정수 비용 예약, 모르면 `unknown` + 부서 동결 + 사람이 `reconcile` | **의미를 그대로 따름**(settled=COMMITTED, unknown=PENDING, 사람만 정산). 다만 Hub 는 job 큐 안에서만 돌아 엔진 스크립트의 API 호출 한 번 한 번을 못 감쌈. 게이트는 호출 단위 |
| ai-hq `dashboard/cost_rollup.py` | 장부들을 읽어 합산·Console 대조 (읽기 전용) | 게이트 `report()` 가 같은 월·UTC 기준. 롤업이 나중에 게이트 DB 를 한 장부로 읽을 수 있음 (연결은 동결) |
| chart-engine #14 · earnings-engine #14 | 예산 **입력 형식** 검사 | 다른 층(입력 검증). 게이트는 입력이 맞아도 동시·중단·재시도에서 새는 것을 막음. #14 위에 보강 PR chart #15·earnings #17 |

## 2. 요구 15개 ↔ 구현 ↔ 시험
| # | 요구 | 구현 | 시험 (tests/test_costgate.py) |
|---|---|---|---|
| 1 | 호출 전 최대 예상 비용 예약 | `reserve()` 가 올림한 micro-USD 로 먼저 잡음 | Reservation.test_1 |
| 2 | SQLite 영속 | 파일 DB, WAL, `synchronous=FULL`, 열 때 `quick_check` | Crash.test_7, FailClosed.* |
| 3 | 원자적 트랜잭션 | 모든 쓰기 `BEGIN IMMEDIATE`, 합계는 DB 안에서 계산 | Concurrency.test_3 (스레드 12개 동시) + 변이 시험 |
| 4 | 전역 동시 호출 통제 | RESERVED 행 수 ≤ `max_inflight`(기본 3), 모든 프로젝트 합산, 넘으면 `Busy` | Concurrency.test_4 |
| 5 | 호출별 고유 ID·중복 실행 방지 | `call_id` 기본키. 같은 id 는 어떤 상태든 `DuplicateCall`. 동시 8개가 같은 id 를 내면 1번만 전송 | Concurrency.test_5 |
| 6 | 실제 비용 확정·차액 반환 | `commit(actual)`: 실제액(올림)으로 바뀌고 남는 예약은 월 합계에서 빠짐. 초과면 실제액으로 잡고 `overrun` 표시 | Reservation.test_1, overrun |
| 7 | 비정상 종료 시 예약 보존 | 프로세스를 실제로 `os._exit` 로 죽여도 행 유지 | Crash.test_7 |
| 8 | 미확정 자동 해제 금지 | lease(30분) 지난 RESERVED → **PENDING**(전액 유지). 400일 뒤에도 그대로. 해제는 `release_unsent`(보내기 전만)나 사람 `reconcile` 뿐 | Crash.test_8, test_expired…, reconcile 시험 |
| 9 | NaN·Infinity·음수 차단 | `to_micro`: bool·str·NaN·inf·음수·0·너무 큰 값 거절. 시계·id·증거 문자열도 검사 | Numbers.* (나쁜 입력 18종 + 확정값·식별자·올림) |
| 10 | SDK 재시도 비용 추적 | SDK `max_retries>0` 이거나 읽을 수 없으면 거절. 재시도는 `run_with_retries` 가 하며 **시도마다 별도 예약·확정** (`id#a1`…). 실패한 시도는 PENDING 으로 남음 | Retries.* |
| 11 | 모든 프로젝트 합산 | 한 DB·한 월 상한. 프로젝트별 상한은 선택 | Caps.test_10, project_cap |
| 12 | 예약 실패 시 API 호출 차단 | `guarded_call` 은 `reserve`·`mark_sent` 둘 다 성공해야 `send()` 호출. 모든 SQLite 오류는 `CostBlocked` | FailClosed.test_reserve…, Protocol.* |
| 13 | 중앙 원장 연결 실패 시 Fail Closed | 파일 없음(빈 장부로 시작 안 함)·손상·잘림·스키마 불일치·잠김·디스크 가득·시계 역행(5분 초과)·닫힌 연결 모두 차단하고 전송 0 | FailClosed.* (9종) |
| 14 | 월 $50 상한 유지 | 코드 상수 상한 5천만 micro. 설정은 낮추기만 가능, DB 에 저장된 값이 더 낮으면 그것을 따름. 호출당 상한 $1(넘으면 사람 결정) | Caps.test_13 |
| 15 | 월 전환·장기 미확정 | 월은 예약 시각의 UTC 달. 달이 바뀐 뒤 확정돼도 원래 달에 기록. 이전 달 미확정은 `report()` 의 `unresolved_from_earlier_months` 에 표시. PENDING 이 7일 넘으면 그 프로젝트만 새 예약 차단(사람 정산 때까지) | TimeAndMonths.* (가상 시간 30일 포함) |

시험 결과: 50개 PASS, ResourceWarning 0, 본사 전체 1362개 PASS. 변이 시험 7종(트랜잭션을 IMMEDIATE→일반, 고아→해제, 상한 검사 제거, 동시 한도 제거, 중복 허용, NaN 허용, 숨은 재시도 허용)에서 시험이 각각 실패함을 확인.

## 3. 못 푸는 것 (정직하게)
1. **러너가 휘발되는 곳에서는 게이트 DB 가 같이 사라진다.** SQLite 는 같은 호스트 로컬 디스크 전제(헌장 7: 네트워크 공유 SQLite 금지). GitHub Actions 러너에서 돌리는 엔진은 러너가 강제 종료되면 예약 행도 사라진다 — PTA 가 이미 겪는 문제(#56 실측 5)와 같다. 이 모듈이 막는 것은 "프로세스가 죽어도 디스크가 남는 곳"(A1·Micro·개발 호스트)과 "같은 호스트의 동시 호출"까지다.
2. **전송 후 실제 청구는 이 모듈이 모른다.** 숨은 재시도·폴백 모델·타임아웃된 요청이 실제로 청구되는지는 실호출 없이 확인 불가(UNKNOWN). 그래서 모르면 PENDING 으로 전액 보존하고 Console 로 사람이 정산함.
3. **장부 기준 상한이다.** Console 과 장부의 잔차(약 $0.92, 원인 미확정 상태 그대로 보존)는 게이트가 줄여 주지 않는다. 월 $50 은 장부 기준이라 Console 에서는 그보다 약간 먼저 닿을 수 있음.

## 4. 배치 선택지 (사용자 결정)
| 안 | 내용 | 장점 | 단점 |
|---|---|---|---|
| A | A1 에 게이트 서비스를 두고 엔진이 HTTPS 로 예약 요청 | 러너가 죽어도 예약이 남음 | 새 서비스·열린 포트·인증 필요(보안 검토 S), 지금 신규 서버 금지 |
| B | 러너 안 게이트 + 호출 전 예약 행을 상태 브랜치에 push(write-ahead) | 새 서비스 없음, PTA 상태 저장 방식과 같은 길 | 호출마다 push 1번, 같은 동시성 그룹 전제, 엔진마다 작업 |
| C | 유료 호출을 A1 에서 직접 실행(A1=중앙 실행 방향과 같음) | 로컬 SQLite 가 그대로 안전, 구조가 가장 단순 | A1 이전 작업(C2 확정 뒤) |
**추천: C.** 사용자가 정한 A1 중앙 실행 방향과 같고 새 서비스가 필요 없다. 그 전에는 코드 변경 없이 PTA 에 `PENDING` 표식 패치(감사 보고서 7절)와 #56 수정만 검토.

## 5. 연결 계획 (동결 해제·승인 뒤, 지금은 안 함)
- PTA `claude_api.complete()`: `budget.check`+`stream`+`budget.record` 를 `guarded_call` 로 교체. 기존 장부 `cost_ledger` 에는 확정 시 한 줄씩 그대로 기록(롤업·health 유지). 클라이언트는 `max_retries=0`, 재시도는 `run_with_retries`.
- TrialCap: 게이트 위 껍데기로 단순화.
- earnings·chart·증권사 엔진: `send`/`cost_of` 두 함수만 넘기면 됨(엔진 코드는 공개 저장소라 값 없이 이름만).
- 롤업: `Gate.report()` 를 장부 하나로 읽기.
- 이 순서대로 각각 별도 PR·시험·승인(S등급). 한꺼번에 켜지 않음.

## 6. 정할 값 (제안값, 사용자 결정)
| 값 | 제안 | 이유 |
|---|---|---|
| 호출당 상한 | $1 | 비용 규칙 "1회 $1" 과 같게 |
| 동시 호출 | 3 | 현재 사용처(PTA 직렬, backfill 스레드 4)보다 보수적. 4가 필요한 곳은 값만 올림 |
| lease | 30분 | PTA 한 호출은 몇 분. 하트비트로 연장 |
| 미확정 정체 한도 | 7일 | 임의 제안(근거 없음). 달이 바뀌기 전에 정산하도록 한 주 단위 |
| 보내기 전 확정 실패(4xx 등)를 해제할지 | 기본 안 함(전부 PENDING) | "자동 해제 금지" 지시. 필요하면 상태코드 목록을 사용자가 정해 `unbilled` 로 넘김 |

## 7. 이 문서가 보장하지 않는 것
- 합성 PASS 는 운영 PASS 가 아님(실호출·실제 러너·실제 청구 대조 NOT_RUN).
- 게이트가 켜지기 전까지 기존 경로의 빈틈은 그대로(감사 보고서 `audit/비용통제_야간_2026-12-11.md`).
