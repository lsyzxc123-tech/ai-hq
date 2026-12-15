# 천축 통합 인터페이스 계약 `flow/v1` (초안)

핵심 6대 기능(실시간 관제·신규 편입·업무 분해·모델 라우터·장기 기억·중앙 실행 엔진)과 지원 기능(자원 관리·자율 개선·회귀·재난 복구)을
**하나의 흐름**으로 잇는 단계별 입출력 약속이다. 구조 설명의 원본은 [ARCHITECTURE.md](ARCHITECTURE.md) 이고, 이 문서는 그 1-3절
'업무 흐름 7단계'를 코드 사이 약속으로 옮긴 것이다. 새 기능을 만들지 않는다. 기존 모듈을 고치지 않고, 모듈 사이에 **어댑터**만 둔다.

- 상태: **초안 (합성 시험 대상).** 운영 연결·권한·비용 0. 머지 ≠ 운영 연결 ≠ 실제 운영 검증.
- 구현: `hq_flow/` (어댑터·흐름 실행기, 새 파일만), 시험 `tests/test_hq_flow_e2e.py`.
- 버전: 이 문서의 칸을 바꾸면 `FLOW_SCHEMA` 를 올린다(`flow/v2`). 어댑터는 모르는 버전을 거부한다(fail closed).

## 0. 공통 규칙

| 항목 | 약속 |
|---|---|
| 상관 id | `order_id`(지시) → `goal`(목표) → `task`(업무). 모든 단계 산출물에 `order_id`·`task` 를 싣는다. |
| 멱등 키 | 엔진 제출 키 = `flow-{order}-{task}-{digest12}` (엔진 identifier `[A-Za-z0-9_-]{1,64}` 안: order·task 의 그 밖 문자는 `_`, order 20자·task 16자에서 자름. 검토 업무는 접두 `rv-`). `digest12` = 정규 JSON `{kind,unit,actions,writes,text,grade}` sha256 앞 12자. 같은 지시를 두 번 넣으면 같은 키 → 엔진이 기존 일감을 돌려줌(중복 실행 0). 내용이 바뀌면 키가 달라짐. 구현 `hq_flow.adapters.idem_key` — 다른 모듈은 복사하지 말고 import. (v1 초안의 `:` 형식은 엔진이 전부 거부해서 정정, 12-15) |
| 시간 | 정수 ms. 엔진 큐 시계가 기준. 화면 시계와 다르면 화면은 '모름'으로 내림(live_state TTL). |
| 금액 | 정수 micro-USD(1 USD = 1,000,000). `UNKNOWN` 은 0 이 아니다 → 실행 거부. |
| 부서 id | 명부 id → 엔진 부서 이름은 기존 `hq_core.connect.unit_key`(`.`→`_`, 1:1) 하나만 쓴다 (`securities.chart` → `securities_chart`). `hq_flow.adapters.engine_id` 는 그 함수를 부르는 얇은 포장. 모듈마다 따로 규칙을 만들지 않는다. |
| 권한 | 단계 산출물은 **데이터**다. 기억·보고·계획 어떤 것도 승인·권한을 만들지 않는다(`authority: "none"`). 승인은 엔진의 서명 승인만. |
| 신뢰 | 지시 글·AI 결과 글은 외부 입력이다. 길이만 자르고 실행하지 않는다(rules/agent-security.md). |
| 유료 | `allow_paid = false` 고정(추가 비용 $0 통제). 유료 자원만 남으면 일감은 막힘으로 끝난다. |
| 표기 | 보고 칸 `level` ∈ `SYNTHETIC`(합성 시험) · `INTEGRATION`(격리 통합 시험) · `MERGED` · `OPS_CONNECTED` · `OPS_VERIFIED`. 이 계약의 시험은 앞의 둘만 만든다. |

## 1. 단계별 계약 (업무 흐름 7단계)

### ① 지시 `Order` — 대시보드·채팅 → 비서실장
```json
{"schema": "flow/v1", "order_id": "o-20261215-01", "source": "dashboard", "actor": "owner",
 "text": "자연어 지시 원문", "received_at": 1796000000000}
```
- `source` ∈ `dashboard`·`chat`·`synthetic`. `actor` 는 사람 principal id. 글 상한 20,000자(workplan LIMITS).
- 같은 `order_id` 를 다시 받으면 새 흐름을 만들지 않고 기존 결과를 돌려준다.

### ② 계획·분해 `Plan` — 비서실장(`prototype/hq_chat/workplan.py`, #320) 산출
- `workplan.parse_text(text)` → `workplan.analyse(order, reg)` → `workplan.schedule(plan)`. 형식은 `workplan/v1` 그대로.
- 다음 단계가 읽는 칸(이것만 약속): `tasks[id].{id, goal, unit, kind, mode, actions, writes, state, gate, grade, after, cost_usd, suspect}`.
- 상태 매핑: `READY` → 제출, `APPROVAL_REQUIRED` → 승인 필요로 제출, `BLOCKED`·`CONFLICT` → 제출 안 함(보고에 사유).

### ③ 배정·제출 `Dispatch` — 어댑터 → 중앙 실행 엔진(`hq_core.router.Router`)
업무 → 라우터 task 5칸 변환(어댑터 `hq_flow.adapters.route_task`):

| 계획 칸 | 라우터 칸 | 규칙 |
|---|---|---|
| `kind` research·design·build·test·report | `kind` | 같은 이름의 task_kind (엔진에 HQ 서명으로 등록) |
| `kind` | `difficulty` 1~5 | research 2·design 3·build 4·test 2·report 1 |
| `grade` S/A/B/C | `risk` 1~3 | S=3, A=2, B·C=1. 위험 행동(`actions`)이 있으면 최소 2 |
| `grade` | `quality` 1~5 | S=5, A=4, B=3, C=2 |
| `unit` | `sensitivity` 0~2 | 엔진 data_floor 로 결정(어댑터는 1 기본, 비공개 부서는 2) |

- 행동 `action` = 계획이 `APPROVAL_REQUIRED` 면 `"approve_needed"`(엔진 정책 `approval_actions` 에 등록) 아니면 `"work"`.
- `max_cost` = 계획 `cost_usd` 를 micro 로. `UNKNOWN` 이면 제출 거부.
- 선행: 계획 `after` → 엔진 `depends_on`(일감 id). 선행이 아직 제출 안 됐으면 뒤 업무도 미제출.
- 요청 주체 = 비서실장 principal(`chief`, kind `ai`). 실행 권한이 아니라 **요청** 권한만(grant `work`·`approve_needed`).
- **엔진 payload 한계(실측)**: `queue.submit` 은 합성 정수 `{"value": int}` 1칸만 받는다. 업무 본문(문장·상관 id)은 흐름 대장(`Flow.orders`·`job_task`)에 두고 멱등 키로 묶는다. 엔진이 실제 본문을 나르려면 스키마 변경 = 별도 승인(A/S).
- 위험 3(S 등급)은 엔진 `_extra_needs` 규칙으로 행동과 무관하게 승인 대기가 된다. S 업무의 검토 업무도 위험 3이라 승인이 따로 필요(승인 2건) — 묶음 승인 설계 과제.

### ④ 모델 배정 `Route` — `Router.select` / `explain(job)` (#316·#317 은 참고 의견)
- 결정 원본은 엔진 `routes` 표(자원·버전·추정·후보와 제외 사유). 어댑터는 `explain(job)` 결과를 그대로 보고에 싣는다.
- `router_lab.lab_rank`(#316)·`hq_resource.planner`(#317)는 **그림자 칸** `shadow` 로만 병기. 결정을 바꾸지 않는다(연결은 별도 승인).
- 자원 종류: `deterministic`(정형 코드) · `subscription`(Claude·GPT 구독 경로) · `api`(유료, 지금은 승인 안 됨).

### ⑤ 실행 `Execute` — 엔진 claim → 실행 자원 → `act`
- 실행기는 `claim` 으로만 일을 받는다. 엔진 결과 칸은 정수(`results.value`) → 결과 본문은 **증거 저장소**(`hq_flow` EvidenceStore, `job` 키)에 따로 둔다.
- 결과 본문: `{"job", "task", "resource", "status": "ok"|"fail", "summary", "evidence": [...], "cost", "calls"}`.
- 실패는 `act(claim, "retry")` → 재시도 상한(기본 3) 안에서 `retry_wait`(1s·2s 지수 대기), 넘으면 `failed`. `"fail"` 은 즉시 실패(재시도 없음)라 일시 장애에 쓰지 않는다.
- 선행이 `failed`·`cancelled` 면 엔진이 뒤 일감을 `cancelled`(reason `dependency`)로 닫는다.
- **실행 중 끊김(임대 만료)**: 엔진은 일감을 다시 돌리지 않고 `blocked`(reason `expired`) + 예약을 `unknown` 으로 두고, 그 부서 예산을 동결한다(같은 부서 다른 일감 claim 거부 `budget frozen: unknown cost`). 사람(HQ) `reconcile` 로 정산해야 동결이 풀리고, 끊긴 일감 자체는 재승인 전까지 안 돈다. 보고 상태 `HOLD_UNCERTAIN`·`HOLD_BUDGET`.

### ⑥ 검토·승인 `Review / Approval`
- 독립 검토: 등급 S·A 업무는 **실행 자원과 다른 자원**이 검토 업무로 한 번 더 돈다(`review:` 접두 업무, 선행 = 원 업무). 같은 자원이면 검토 실패.
- 승인: 엔진 `authorizations.state = pending` → 관제 사건 `approval_request`(ref = `job:{id}`). 사람 서명 `approve` → `approval_resolve(approved)`. 거절 = HQ 서명 `revoke` → `approval_resolve(rejected)` + 일감 `cancelled`. 비서실장·AI 는 승인 못 함(자기 승인 거부는 엔진이 강제).

### ⑦ 관제·기록·보고 `Live / Memory / Report`
**관제 사건**(`dashboard/live_state.py`, #321 KINDS 그대로). 기존 `live_sources.queue_events` 는 큐 하나를 부서 하나·`job-N` 으로만 보여 줘서, 흐름 어댑터가 엔진 `jobs`·`authorizations` 를 읽어 `unit`·`task` 를 채운다:

| 엔진 사건 | live 사건 | 칸 |
|---|---|---|
| 일감 생성 + authorizations pending | `approval_request` | ref `job:{id}`, expires 0 |
| 승인됨 | `approval_resolve` decision=approved | |
| revoke | `approval_resolve` decision=rejected | |
| running | `task_start` | actor = 배정 자원 id |
| retry_wait | `task_progress` pct 0 | |
| succeeded / failed / cancelled | `task_end` ok / fail / cancelled | |
| blocked(승인 대기 아님) | `task_hold` | |
| 엔진 kill·시계 정지 | `fault` / `fault_clear` | unit `hq` |

출처 `src` = `engine:{instance 앞 8자}`, `seq` = 0부터 연속(빈 번호 = 누락으로 드러남).

**기억 기록**(`hq_core/memory_index.py`, #315). 흐름 끝에 결정·교훈 줄을 `decisions` 모양으로 만든다:
```json
{"id": "F-o-20261215-01-3", "at": "...", "subject": "업무 제목", "scope": "부서 id", "ruling": "결과 요약(가림 처리 뒤)",
 "source": "flow", "order_id": "...", "task": "...", "level": "SYNTHETIC"}
```
- 쓰기 전 `memory_index.redact` 통과, `promote_gate` 거부면 기록 안 함. 승인·머지 낱말이 든 교훈은 `serve` 규칙대로 권한 아님 표시.
- 새 세션 이어받기 = `memory_index.handoff(rows, [부서 id])` + `Index.query(새 지시)` 로 과거 결정을 찾는다.

- 기억 줄 생성은 #330 `memory_bridge.flow_memory_row` 로 일원화한다(머지 뒤 `hq_flow.adapters.memory_rows` 삭제). 그 전 정합 과제: 흐름 상태 `CANCELLED`·`HOLD_BUDGET`·`HOLD_UNCERTAIN`·`NOT_SUBMITTED`·`REVIEW_FAILED` 를 bridge 가 아직 기록하지 않음(시험 `test_flow_states_covered_by_bridge` 가 목록을 출력).

**보고**(`Report`):
```json
{"schema": "flow/v1", "order_id": "...", "level": "INTEGRATION", "counts": {"DONE": 0, "FAILED": 0, "CANCELLED": 0, "REVIEW_FAILED": 0, "APPROVAL_REQUIRED": 0, "REJECTED": 0, "BLOCKED": 0, "NOT_SUBMITTED": 0, "HOLD_UNCERTAIN": 0, "HOLD_BUDGET": 0, "HOLD_DEPENDENCY": 0},
 "tasks": [{"task", "unit", "job", "resource", "state", "reason"}], "approvals_pending": [], "cost_micro": 0,
 "live_digest": "…", "memory_rows": 0, "audit_ok": true}
```

## 2. 주변 기능 연결 약속

| 기능 | 연결 지점 | 약속 |
|---|---|---|
| 신규 편입 `dashboard/onboard.py` (#313)·`onboard_link.unit_gate` (#334) | 명부 → 계획·엔진·관제 | 편입 상태 `quarantined`·`idea` 부서는 엔진 grant 없음 → 제출 거부(fail closed). `active` 만 grant 후보. 보관(`retire`) 부서로 가는 업무는 계획 단계에서 BLOCKED. |
| 자원 관리 `hq_resource` (#317) | 제출 전 | `planner.tier(spent)` 가 `BLOCK_NEW` 면 새 제출 중단. 지금은 참고(그림자). |
| 자율 개선 `prototype/improve_loop` (#314·#333) | 보고 → 개선 후보 | `pipeline.opportunities_from_flow_report(report)`. 끝 상태 = `READY_FOR_REVIEW` → 독립 검토 통과 → `AWAITING_APPROVAL` 까지(사용자 지시 12-15). 자기 승인·자동 적용 X. |
| 회귀 `tools/regress` (#322·#323) | 어댑터 변경 시 | `hq_flow/` 를 영향 매핑에 등록(별도 PR). |
| 성숙도 `dashboard/maturity.py` (#318) | 보고 → 성숙도 | 흐름 E2E 결과를 증거 칸으로 읽기만. |
| 라우터 그림자 `hq_dispatch.shadow` (#332) | 보고 행 `shadow` | `shadow(q, task, now, resource)`. 엔진 routes 를 읽기만, 결정 불변(시험으로 확인). |
| 기억 다리 `hq_core.memory_bridge` (#330) | 기억 기록·다음 지시 계획 | `flow_memory_row`, `MemoryBridge.plan_context`(계획 전 과거 실패·결정 참고), `handoff_packet`(새 세션). |
| 공통 단위 어댑터 `hq_unit` (#335) | ⑤ 실행기 | `Flow(executor=…)` 에 `UnitAdapter.execute` + `flow_map.to_flow_result` 를 끼움. 키는 `hq_flow.adapters.idem_key` 규칙을 따름. |
| 재난 복구 `tools/dr` (#312) | 엔진 DB | 복구 뒤 `Queue.recover()` + 관제 재구독(epoch 바뀜) → 상태 정합 검사. |

## 3. 실패 의미 (E2E 시험 대상)

| 상황 | 기대 |
|---|---|
| 같은 지시 두 번 | 같은 멱등 키 → 일감 수 그대로, 실행 1회 |
| 실행 자원 실패 | 재시도 상한 뒤 `failed`, 뒤 업무(선언 선행)는 실행 안 됨, 보고에 사유 |
| 승인 거절 | 일감 `cancelled`, 관제 `rejected`, 기억에 '거절' 결정 줄 |
| 승인 없이 승인 필요 업무 | 실행 0 (엔진이 claim 안 줌) |
| 동시 실행기 2개 | 같은 일감 이중 실행 0 (엔진 원자 claim) |
| 유료 자원만 남음 | 제출 거부, 보고 `BLOCKED` |
| 보관·격리 부서 업무 | 제출 거부 |
| 관제 사건 중복·순서 뒤섞임 | 같은 화면 지문(`live_state.digest`) |
| 엔진 재시작(실행 중 끊김) | 끊긴 일감 자동 재실행 0, 부서 예산 동결 → 사람 정산 뒤 나머지 진행, 완료 일감 재실행 0 |

## 3-1. ID 정합 (지시 4번, `hq_flow/integrity.py`)

한 업무의 기록 연결을 대조한다(읽기만, 고치지 않음). 코드: I0 부서가 명부 id · I1 승인 기록 부서 = 업무 부서 · I2 배정 자원 = 보고 ·
I3 흐름 대장 job↔업무 · I4 엔진 요청 키 = 업무 정의 키 · I5 예약 부서·비용 합계 = 정산 · I6 관제 업무가 대장에 있음·순번 누락 0 ·
I7 기억 줄 (order_id, task) 1:1·상태 일치 · I8 승인/거절 결정 = 엔진 승인 상태 · I9 엔진에 job 존재 · I10 감사 사슬.

부서 id 는 **명부 id 하나**를 쓴다. 저장 이름이 달라야 하면 기존 변환 하나만 쓴다: 엔진 = `hq_core.connect.unit_key`, 저장소 → 부서 = `hq_unify.facts.repo_to_unit`(#336).
알려진 어긋남(12-15 실측): `hq_resource`(#317·#341) 의 장부·모의는 `chart`·`sec`·`securities` 같은 자체 이름을 써서 명부 id(`securities.chart` 등)와 바로 이어지지 않는다 → 담당 스레드에 전달, 명부 id 로 맞출 것.

## 4. 담당 (동시 수정 금지 경계)

| 영역 | 파일 | 담당 |
|---|---|---|
| 이 계약·흐름 실행기·E2E | `docs/INTEGRATION_CONTRACT.md`, `hq_flow/`, `tests/test_hq_flow_*.py` | 통합 총괄 스레드 |
| 각 기능 모듈 | 각 PR 파일 | 각 기능 스레드 (이 계약은 그 파일을 고치지 않음) |

기능 스레드가 자기 모듈 칸을 바꾸면 이 문서 1·2절 표를 같은 PR 에서 고치거나 통합 스레드에 알린다.
