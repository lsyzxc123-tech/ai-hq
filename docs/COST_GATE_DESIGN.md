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
- PTA `claude_api.complete()`: `budget.check`+`stream`+`budget.record` 를 `guarded_call` 로 교체. **게이트는 스트리밍을 거부(부록 G)하므로 연결 때 `messages.create` 로 바꿔야 함**(이미지 입력도 지금 상한 계산이 거부 → PTA 연결은 별도 설계·검토). 기존 장부 `cost_ledger` 에는 확정 시 한 줄씩 그대로 기록(롤업·health 유지). 클라이언트는 `max_retries=0`, 재시도는 `run_with_retries`.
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

---

## 부록 (2026-12-11 후속): 독립 검토 · 승인 강제 · A1 배치 · UTC 기준

### A. #213 독립 검토에서 고친 것 / 남긴 것
| # | 지적 | 처리 |
|---|---|---|
| 1 | 동시 실행 기본값 3 | **1 로 변경** (`DEFAULT_MAX_INFLIGHT=1`, 시험 2개, 변이 시험 통과) |
| 2 | 승인 없이도 예약 가능 | `require_approval=True` 기본. 승인 id 없으면 거절 |
| 3 | 추정액을 호출자가 손으로 입력 | `worst_case_usd(입력토큰, 최대출력, 단가)` 보조 함수 추가. 단가표는 호출자 책임 |
| 4 | 무결성 없는 DB 파일 권한 | 새로 만들 때 0600 시도 (Windows 에선 효과 제한) |
| 5 | 상류 거절로 풀린 호출이 보이지 않음 | `report()` 에 `released_as_rejected` 별도 줄 |
| 6 | 호출 규약이 둘 (Venture 패치 `reserve(unit,model,max_usd)`/`commit(token, actual)`) | **#213 계약 하나만 유지**, 얇은 `hq_cost/adapter.py` `UnitGate` 로 Venture 모양 수용. C-18 뒤 `UnitGate.call(unit, model, input_tokens, max_output_tokens, send)` 하나(예약·전송 컨텍스트·SDK 응답 정산을 한 번에). 옛 `reserve/commit` 은 거부 |
| 7 | 남김: 모델명·단가 검증 없음 (`model` 은 식별자일 뿐) | 단가표 대조는 연결 때 호출자 쪽. 미확인 모델은 호출 거절하도록 Venture 패치가 이미 처리 |
| 8 | 남김: 시계는 같은 호스트 시계 | 5분 이상 되감김 거절만. 앞당김은 탐지 못 함 (월 경계 오귀속 가능) |
| 9 | 남김: 월 한도는 예약 시각 UTC 월 | 아래 D |
| 10 | 남김: PENDING 은 사람만 정산 | 의도. 장기 PENDING 은 해당 프로젝트 차단 |

### B. 승인당 금액·횟수·만료 (강제)
- 승인 = 사용자가 결정 카드/메시지로 준 한도. `grant(id, project, 금액, 횟수, 만료, actor, evidence)` 로 **사람이** 기록한다. 게이트는 만들지도 늘리지도 않는다.
- 호출마다 `approval` id 필수. 거절 사유: 모름·취소됨·다른 프로젝트·만료·횟수 소진·금액 초과.
- 금액 = 승인에 묶인 호출의 (확정액 + 미확정·예약 전액). 풀린 호출(RELEASED)만 횟수·금액에서 빠진다. 재시도도 호출 1회로 센다.
- 만료는 최대 30일, **자동 갱신 없음**, 제자리 수정 없음(새 id 발급). 침묵=승인 아님.
- 승인이 있어도 호출당 $1 · 월 $50 · 프로젝트 상한 · 동시 1 이 먼저 적용된다.
- CLI: `python -m hq_cost.costgate grant|revoke|report|reconcile`.

### C. 배치안 C (A1 에서 직접 실행) 구체화
전제(기억 기준, A1 접속 전이라 NOT_RUN): ai-media-a1-small 1 OCPU/6GB/100GB, 22 포트 외부 노출 0, 개인 키는 사용자 휴대폰, PC 접속은 귀가 후.
| 항목 | 정함 |
|---|---|
| 장부 위치 | A1 로컬 디스크 `/var/lib/hq-cost/cost.sqlite` (WAL 이라 로컬 ext4 만, NFS·오브젝트 스토리지 금지). 소유 전용 사용자 `hqcost`, 디렉터리 0700 |
| 유료 호출 실행 주체 | A1 의 systemd 서비스 1개 사용자(`hqrun`)만. 동시 1. Actions·엔진 저장소는 유료 호출 단계를 **A1 작업 요청(dispatch 만)** 으로 바꾸고 키를 보유하지 않음 |
| 키 | `ANTHROPIC_API_KEY` 는 A1 의 `hqrun` 전용 환경 파일(0600)에만. 저장소·Actions 시크릿은 연결 확인 뒤 제거(사용자 승인 사항). 키 존재·교체는 사용자만 |
| 승인 | 사용자가 결정 카드로 준 한도를 사람이 `grant` 로 기록(증거에 카드 id). 월 $50 상한 유지 |
| 감시 | 결정론 감시(코드, 모델 호출 없음) 1개: `report` 로 PENDING·잔액·만료 확인, 이상이면 알림만. Claude 예약에 의존하지 않음 |
| 정산 | PENDING 은 Console 값 캡처(사용자) + `reconcile --actor --evidence` |
| 사용자만 가능 | A1 SSH 접속·디렉터리 생성 확인, 키 배치, 승인 `grant` 실행 허가 |
| 하지 않음 | OCI 설정 변경, 서버 추가 생성, 포트 개방, 외부 서비스 추가 |
| 장애 | A1 다운 = 유료 호출 전부 멈춤(fail closed). Micro 가 독립 감시, 부분 이전만 |
| 증명 안 된 것 | A1 에서 실제 실행·디스크 지속성·systemd 동작은 NOT_RUN. 로컬 합성 시험만 PASS |

### D. UTC / KST 비용 초기화 기준
| 대상 | 현재 기준 | 근거 |
|---|---|---|
| PTA 일 한도 | UTC 날짜 (`date('now')`), KST 09:00 에 초기화 | core/budget.py |
| PTA 월 한도 | UTC 월 (`strftime('%Y-%m','now')`), KST 매월 1일 09:00 | 같은 파일 |
| Hub·cost_rollup·finance | UTC 월 | 각 코드 |
| 증권사 llm.py 일 호출 수 | UTC 날짜 접두 | scripts/llm.py |
| 게이트 | **예약 시각의 UTC 월** (일 한도 없음) | 이 모듈 |
| Anthropic Console | UTC 로 추정, **UNKNOWN** | 사용자 캡처로 12-31/01-01 경계 확인 필요 |
권고: 전 구간 **UTC 하나**로 통일. 화면(KST)에는 "UTC 기준, KST 09:00 초기화" 를 표기. 월 말 KST 에서 보면 1일 00:00~09:00 KST 호출은 전월 한도에 잡힌다(PTA 일 1회 06:17 KST 실행분이 해당). 12-31→01-01 경계에서 Console 과 장부 월 합이 어긋나면 기준 차이로 먼저 의심.

### E. 2차 검토 C-09~C-15 반영 (초안, 연결 없음)
| 번호 | 결함 | 모듈 수정 | 남는 한계 → 운영 연결 차단 조건 |
|---|---|---|---|
| C-09 | `guarded_call` 수동 예약액 | 공개 `reserve`/`est_usd`/`cost_of` 제거. 예약 = 요청 한도(입력 토큰·최대 출력)로 게이트가 계산(입력 ×2, 모르는 모델 거부). 배치는 요청별 합산·표준 단가·26시간 lease | 토큰 수 산출을 호출자가 한다 → 연결 시 `count_tokens` 또는 보수적 상한을 연결 코드가 제공(차단 조건 O-1) |
| C-10 | UnitGate 수동 예약 | `max_usd` 는 교차 확인만(계산값 미만이면 거부), 달러 확정 거부, 응답으로만 확정 (C-18 뒤 진입점은 `UnitGate.call` 하나) | Venture 패치를 토큰·응답 전달형으로 고쳐야 함(O-2) |
| C-11 | 검증 클라이언트와 전송 불연결 | `GatedClient`: 예약 밖 전송 거부·예약당 1요청·예약 모델/`max_tokens` 초과 거부·다른 속성 비공개 | 실 SDK 와의 접합은 NOT_RUN(가짜 SDK 로만). 연결 전 실 SDK 버전 고정+접합 시험(O-3) |
| C-12 | 외부 `cost_of` 과소 계산 | 응답 `usage` 를 게이트가 단가표로 계산(캐시 쓰기 ×2·읽기 ×0.1, 모델 불일치·음수·서버 도구는 PENDING), 같은 provider id 중복 기록 거부 | 단가표 2026-11-03 캐시 → 연결 직전 재확인(O-4) |
| C-13 | reconcile 이 추정 초과를 못 막음 | 정정 금액 > 예약이면 프로젝트 동결, 서명된 ack 로만 해제 | — |
| C-14 | 서명 검증기 vs 실행 계정 권한 | 승인 행을 예약·mark_sent 마다 서명 재검증(DB 직접 삽입·금액 수정·다른 장부 복사 모두 실패), `open_gate` 는 고정 지문 키만, 검증기 없으면 전부 거부 | **장부 파일 쓰기 권한이 있으면 calls/freezes 행은 고칠 수 있다.** 장부 소유 계정과 실행 계정 분리(배치 A1 서비스 또는 별도 OS 계정) 필수(O-5) |
| C-15 | 스키마 이전·복원 | `migrate`(검증된 백업 사본+sha256, 행·상태·합계 보존 검사, 옛 승인 철회, ledger id·한도 추가), `backup`, `restore`(새 ledger id→옛 승인·서명 무효, PENDING 유지, 시계 하한 유지, 덮어쓰기 거부) | 실 장부는 아직 없음(연결 0) → 이전은 합성 v2/v3/v4 로만 시험. 복원 훈련은 A1 에서(O-6) |

멱등·보정: 배치 결과는 provider 결과 id 단위로 `record_items`(같은 id 같은 금액 무시, 다른 금액·다른 호출 거부, 목록 중 하나라도 잘못이면 전부 미저장), `finalize_items` 는 기대 건수 충족 때만 1회 확정(재호출 안전), PENDING 은 서명 reconcile 만. 장부 임의 수정·차감 API 없음: 사후 변경은 `correct`(서명+증거 8~200자+원본 보존+0 미만 불가)만.

### F. 3차 검토 C-16~C-20 반영 (2026-12-11, 초안, 연결 없음)
**스키마 정정**: 현재 장부 형식은 **v5**(`SCHEMA_VERSION = 5`), 이전 가능한 옛 형식은 v2·v3·v4. 앞선 보고의 "스키마 2→3" 은 옛 기록이다.

| 번호 | 재현(886c395, 합성) | 모듈 수정 | 남는 한계 |
|---|---|---|---|
| C-16 | 입력 10토큰 선언·200KB payload 전송 → 예약 $0.002 로 전송됨 | `GatedClient` 가 payload 로 입력 토큰 상한 계산(`payload_input_bound`: JSON UTF-8 바이트 + 요청 8·메시지 16·도구 1024 고정값). 선언보다 크면 전송 전 거부. 이미지·문서·URL·서버 도구·`extra_body`·`betas`·`timeout`·`stream=True`·`service_tier`·`mcp_servers` 등 값 매길 수 없는 필드 거부 | 고정 오버헤드 값은 실제 `count_tokens` 대조 전 가정(O-1 유지, NOT_RUN) |
| C-17 | `send` 가 SDK 응답 대신 작은 가짜 응답 반환 → 가짜 사용량으로 COMMITTED | 정산은 `GatedClient` 가 잡아 둔 **SDK 실제 응답**만 사용(`send` 반환값 무시). 클라이언트를 안 거치고 끝나면 PENDING(스트림은 부록 G 에서 거부로 바뀜) | 실 SDK 응답 객체 접합 NOT_RUN(O-3) |
| C-18 | `UnitGate.reserve` 는 전송 컨텍스트 없이 sent 표시 → 게이트 클라이언트로 못 보내 우회 유도 | `UnitGate.call` 하나로 통일(예약→sent→컨텍스트 안 전송→SDK 응답 정산), `reserve/commit` 거부 | Venture 패치 0001 개정 필요(O-2) |
| C-19 | 시간 초과로 PENDING 된 호출이 동시성 칸을 비워 즉시 다음 호출 통과 | 보낸 뒤 PENDING 된 호출은 보낸 시각부터 lease 동안 동시성 칸 유지(클라이언트 timeout ≤ lease/2). 돈은 사람 reconcile 전까지 계속 묶임 | 공급자 쪽에서 lease 보다 오래 도는 경우는 확인 불가 |
| C-20 | 다른 계정 쓰기 가능 장부·서명 비밀이 실행 환경에 있어도 `open_gate` 열림 / 같은 계정이 calls 행 삭제로 예산 회복 | `open_gate` 경계 검사: 승인자·장부 비밀처럼 보이는 환경 변수 거부, 장부 파일·폴더·공개 키 파일·폴더가 그룹/기타 쓰기 가능이면 거부, POSIX 아니면 거부 | **같은 계정 행 삭제·API 키 보유자의 SDK 직접 호출은 모듈로 못 막음 → O-5 차단 유지**(시험으로 한계 명시) |

시험: `tests/test_costgate_c16_c20.py` 21개(재현→수정, 한계 2개 포함), 변이 4개(각 수정 되돌리기) 모두 감지. 재현 스크립트 project-files `audit/cost-c16-c20/repro.py`. O-1~O-9 운영 연결 차단 그대로.

**독립 검토(1de6507, 개발 맥락 없는 세션) 반영**: 차단 2건 수정 — ① `send` 가 잡힌 SDK 응답 객체의 usage 를 고쳐 과소 기록(실 SDK+가짜 전송 재현 `actual_micro 1`) → 받는 즉시 고정 사본(`_snapshot_reply`)으로 정산 ② 검사한 payload 와 보내는 payload 가 다를 수 있음(dict 하위 클래스가 두 번째 직렬화 때 20만 자) → 한 번 직렬화한 사본(`_canonical`)으로 상한 계산·그 사본만 전송, JSON 아닌 값 거부. 머지 후 개선 2건도 같이 닫음 — `client._sdk` 로 원 SDK 접근(이제 속성 없음) · WAL/SHM 파일·심볼릭 링크 권한 검사. 남은 장기 항목: 비밀 변수 이름 검사는 이름 휴리스틱(`HQ_SIGNER_KEY` 등 통과) · 상위 폴더 1단계만 검사 · 토큰 상한 가정(도구 JSON 서버 쪽 재서식, redacted_thinking, thinking 시스템 문구)은 O-1 실측 전 UNKNOWN. **Windows(비 POSIX) 는 `open_gate` 가 항상 거부 = 운영 연결 차단 정책**, 시험은 Windows 거부(비 POSIX 에서만)와 POSIX 정상·거부(POSIX 에서만)로 분리.

### G. 4차 검토 C-21~C-23 (GPT 12-11 12:00) — 스트리밍 차단
| 번호 | 재현(338bf66, 합성: `__enter__` 마다 요청 1번 세는 가짜 SDK) | 수정 |
|---|---|---|
| C-21 | 같은 스트림 관리자를 두 번 `with` → 예약 1건에 요청 2번 | `GatedClient.messages.stream` 을 SDK 건드리기 전에 거부 |
| C-22 | `send` 가 관리자를 밖에 보관 → `guarded_call` 끝난 뒤 요청 1번 더(예약 없음) | 같음(관리자 객체가 만들어지지 않음) |
| C-23 | `get_final_message` 두 번 → 장부 정산 사본이 뒤 값(st-2)으로 덮임 | 같음. `create` 는 SDK 응답을 한 번 받아 즉시 고정 사본 |

판단: 연결된 경로가 없고 지금 PTA 호출(최대 출력 16000)도 SDK 비스트리밍 한도 안이라 스트리밍이 필요 없음 → 고치는 대신 기능 제거(공격면 축소). 다시 넣으려면 별도 설계·독립 검토. 거부는 `send` 안에서 나므로 호출은 PENDING(보수적, 사람 reconcile). 시험 `C21_C23_StreamOutlivesTheCall` 3개 + C-17 스트림 시험을 거부 시험으로 교체, 변이(스트림 통과 되살리기) 3개 실패로 감지. 재현 스크립트 project-files `audit/cost-c21-c23/repro.py`(수정 뒤 3/3 FIXED). O-1~O-9 그대로, 운영 연결 0.

**독립 검토(5d4744d, 개발 맥락 없는 세션)**: 스트림 거부 자체는 맞음. 그 전부터 있던 2건 발견·수정 — ① `send` 안에서 `contextvars.copy_context()`(또는 `asyncio.to_thread`)로 컨텍스트를 복사해 두면 `guarded_call` 이 끝난 뒤에도 그 컨텍스트로 전송 가능(예약 밖 전송) → 끝날 때 예약을 닫음(`closed`) ② 두 스레드가 한 예약의 "한 번만" 검사를 함께 통과(느린 상한 계산 사이) → 전송 2번·정산 1번 → 순수 검사 뒤 잠금 안에서 한 번만 `used` 확보. 시험 `ReviewOf5d4744d` 2개(옛 코드에서 2개 실패 확인). 남은 장기 항목: 같은 프로세스 코드는 모듈 내부(`_SDK_OF`)로 원 SDK 를 꺼낼 수 있음 = 프로세스 안 신뢰 전제(O-5 계정·프로세스 분리로만 닫힘).
