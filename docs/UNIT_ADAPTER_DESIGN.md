# 하위 프로젝트 공통 인터페이스 (어댑터) — 격리 구현

작성 Claude, 2026-12-15 KST. 범위: 합성·격리만. 실제 저장소·계정·모델 연결, 운영 전환, 비용 0. 머지 ≠ 운영 연결.
코드 `hq_unit/`(새 파일만), 시험 `tests/test_hq_unit_adapter.py`. 계약 기준: `docs/INTEGRATION_CONTRACT.md` flow/v1 (#329).

## 1. 무엇을 푸나
증권사·차트·실적·스윙·PTA·OCI 등이 본사와 **같은 방식으로** 일을 받고 답하게 한다. 프로젝트는 자기 일(핸들러)만 만들고,
계약 검사·신원·상태·동결·권한·재전송·비용·비밀 차단·실패 격리·상태 보고는 본사가 준 어댑터가 한다.
어댑터는 **더 거부만** 한다. 승인·예산·연결의 결정과 검증은 Hub(`hq_core/connect.py`)가 한다 (방어 중복).

## 2. 계약
| 계약 | 방향 | 비고 |
|---|---|---|
| `hq.task.v1` | 본사 → 부서 | `task_id`·`order_id`·`flow_task`·`unit`·`kind`·`max_cost_micro`(정수 micro-USD, 0 = 유료 호출 금지)·`approval`·`params`(2KB, 토큰 모양 글 거부) |
| `hq.result.v1` | 부서 → 본사 | 일감 하나에 결과 하나. `status` done/failed/refused/deferred + `reason` 코드 16종, `cost_micro` null = 모름(0 아님), `authority` 항상 `none` |
| `hq.report.v1` | 부서 → 본사 | 기존 그대로(Hub 가 이미 받음). 어댑터가 결과들에서 만든다. 모르는 비용이 하나라도 있으면 합계 null |

flow/v1 대응(`hq_unit/flow_map.py`, `hq_flow` 는 건드리지 않음): 멱등 키 최종형 `flow-{order}-{task}-{digest12}`(엔진 identifier 에 ':' 불가, 통합 총괄 12-15) = `task_id`. 같은 규칙을 재서술했고 #329 머지 뒤 `hq_flow.adapters.idem_key` import 로 교체, 모르는 flow 버전·`UNKNOWN` 비용은 제출 전 거부, 5단계 결과 `{job,task,resource,status ok|fail,summary,evidence,cost,calls}` 변환.

## 3. 관문 순서 (`UnitAdapter.execute`, 예외를 던지지 않음)
계약 → 부서 일치 → 명부 상태 active → Hub 연결 connected(없으면 닫힘) → 종류 → **trade·monetize 항상 금지**(실매매·수익화) → **동결 부서는 read 만** → write·spend 는 승인 id 필요 → 최악 비용 ≤ `max_cost_micro` → 부서 월 한도(모르는 비용은 최악으로 계산) → 재전송(같은 내용 = 저장된 답, 다른 내용 = `task_id_reused`) → 실행 → 출력 검사(모양·길이·비밀·비용 초과·시간 초과).
핸들러 예외는 클래스 이름만 남긴다(메시지에 비밀이 있을 수 있음), 비용은 모름.

## 4. 명부가 원본
부서 이름·상태·능력·월 한도는 `registry/units.yaml` 행에서만 온다(`adapter_for`). 동결은 `hq_unit/freeze.py`: `registry/freezes.json` 항목 id → 부서 하위 트리 표(코드), PTA 는 freezes.json 에 없어(사용자 지시, 미확인) 추가 인자. 날짜가 지나면 자동 해제, 명부에 새 부서가 들어오면 코드 수정 없이 적합성 시험 대상이 된다.

## 5. 적합성 시험 (`hq_unit/conformance.py`)
본사가 소유하는 20개 검사. 부서가 자기 핸들러로 `conformance.run(make, unit)` 을 통과해야 연결 후보가 된다. 시험이 실제 명부의 active 부서 전부(증권사·차트·실적·스윙·OCI·PTA·벤처·블로그 등)에 돌고, 비활성(paused·idea·archived) 부서는 전부 `unit_not_active` 로 거부되는지 본다.

## 6. 검증 (합성만, 실운영 0)
| 항목 | 결과 |
|---|---|
| 단위·계약·관문·재전송·비용·격리 | PASS 49개(1개는 #315 머지 뒤 실행) + 100부서 시험 7개 (8절) (`test_hq_unit_adapter.py`) |
| 변이 7종(동결·금지·재전송·비밀·비용 누적·연결·상한 제거) | 7/7 시험이 잡음 |
| Hub 합성 통합(요청→claim→어댑터→보고 저장·중복·분리 부서·잘못된 서명) | PASS |
| 전체 `unittest discover` | 2112 OK (skip 2, expected failure 8) |
| 실제 저장소·모델·운영 | **NOT_RUN** |

## 7. 한계·남은 일
- 한 프로세스 안 동기 실행만 가정. 어댑터 재시작 때 재전송 기억은 사라짐 → 영속화는 엔진 멱등 키(Hub)가 1차, 어댑터 기록 저장소는 연결 단계 과제.
- 핸들러 시간 초과는 사후 판정(중단 못 함). 실제 연결 땐 프로세스 격리 필요.
- 비밀 탐지는 토큰 모양 정규식 + `hq_core.memory_index.sensitive_kinds`(#315, 맥락 없는 40/64자 hex = hex_blob)를 있으면 재사용(중복 구현 없음). #315 머지 전에는 정규식만. 그래서 SHA 앞에 'sha·커밋·#PR' 낱말 없이 적은 params 는 거부된다(fail closed).
- 재전송 판정은 `at` 을 뺀 내용 해시(나중에 같은 일 재시도 = 같은 답).
- `status_probe.py`: 부서별 읽기 전용 status 핸들러 + 전 부서 poll(5분 칸 멱등). 저장소를 열지 않고 호출자가 준 한 줄 보고 원천만 읽음 → 동결 저장소는 읽기도 쓰기도 0.
- 연결 순서 제안: ① 읽기 전용 `status` 핸들러만 부서별 1개(동결 부서 포함) ② 한 줄 보고(`legacy.line_to_report`)를 어댑터 보고로 교체 — A2 고정 파일 `dashboard/status.py` 는 12-21 판정 뒤 ③ write·spend 핸들러는 승인 관문 뒤.
- 승인 필요: 실제 연결(부서 저장소에 어댑터 적용)·`status.py` 교체(A2 동결)·Hub 서명 principal 부서별 등록.

## 8. 가상 100개 이상 검증 (과제 6, 합성만)
`tests/test_hq_unit_fleet100.py`. 가상 명부 125개 부서(회사 4 × 부서 6 × 프로젝트 4, 깊이 3, 상태 active·paused·idea·archived 혼합)를 만들어 실제 `registry.validate` 를 통과시킨 뒤 본다. 실제 편입 0.
- **권한 상속:** 상위 `real_trade: 금지` 는 모든 하위에 그대로, 하위가 예외 근거 없이 느슨하면 명부 검사가 오류(기존 검사 재사용).
- **상태·한도 상속:** `hq_unit/inherit.py` 가 `registry.chain`·`monthly_limit` 을 재사용. 상위가 보관·일시 정지면 자식 행이 active 여도 어댑터가 닫음(`ancestor_*`, fail closed). 한도 비면 가장 가까운 상위 한도.
- **전 부서 어댑터 조회·적합성:** 125개 전부 조회 → 실효 active 만 done, 나머지 refused. 실효 active 부서 전부 20검사 통과.
- **Hub 110개 연결(명부→`plan_links`→서명 `link_plan`):** 등록 110개 = 변경 110개, 같은 명부 재적용 = 변경 0, 한 부서만 연속 실패 시 그 부서만 격리(나머지 109개 정상 요청·완료), 새 5개 등록 = 변경 5개, 12개 보관 = 대기 작업 12개 회수·연결 끊김·어댑터 거부·보고 거절. 약 0.3초.
- **변이:** 상태가 조상을 안 보게 / 한도가 자기 것만 보게 바꾸면 시험이 잡음.
- 한계: 비용·권한 행동의 Hub 가 아니라 명부 수준 상속만 확인. 부서 하위 합산 한도의 실제 집계는 Hub(`budget`)·#334 몫. 합성 결과를 실제 운영 성과로 읽지 말 것.
