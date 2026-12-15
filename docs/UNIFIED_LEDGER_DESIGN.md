# 전사 성과·재무·감사 통합 (hq_unify, 12-15 통합 7번)

상태: **격리 시제품(읽기 전용)·합성 시험 + 실제 산출물 1회 대조.** 운영 연결 0, 비용 $0, 새 원장·새 저장소 0. 기존 `cost_rollup`·`build.costs`·`usage`·`stages.json`·작업 기록판(`dashboard/ledger.py`)·`hq_cost` 는 **한 줄도 안 바꿈**.
이 문서에는 구조와 합성 시험만 있다. 실제 금액·건수는 비공개 보관함 보고서에만 있다.

## 1. 무엇을 풀었나
"같은 사실을 여러 곳에서 따로 계산·관리" 를 없애는 규칙을 코드로 만들었다. **사실 하나 = 권위 원본 하나(`catalog.METRICS`)**. 사본은 권위와 대조만 하고 값을 덮어쓰지 않는다. 불일치는 고치지 않고 검토 항목으로 올린다(`hq_core/finance.reconcile` 과 같은 원칙).
새 원장은 만들지 않았다. 기존 산출물의 **결과 파일을 읽어** 한 모양의 사실(`Fact`)로 바꾼다. 다시 계산하는 곳이 없다.

## 2. 지금 있는 중복 (실측, 코드·산출물 읽기만)
| 사실 | 따로 관리되던 곳 | 이번 처리 |
|---|---|---|
| 월 AI 비용 | `dashboard/build.costs()` 와 `dashboard/cost_rollup.py` 가 각자 장부를 읽음 | 권위 = `cost_rollup`, `build` 는 사본으로 대조 (`AGREE`/`CONFLICT`). 실제 장부에서 두 값은 **일치**(합성이 아니라 실측, 수치는 보고서) |
| 모델 단가 | 명부 `model_prices`·`hq_cost.PRICES_MICRO`·엔진·PTA 안 상수 — **코드 15곳·파일 8개** | 권위 = 명부. `prices.scan_tree` 가 이탈(`DRIFT`)을 찾음. 지금 **이탈 0**, 배치 절반 단가 2곳은 `BATCH_HALF` 로 구분 |
| 승인 대기 건수 | 작업 기록판 사슬 vs 승인 목록 읽기 모델 | 권위 = 작업 기록판. **사슬이 깨지면 숫자를 믿지 않고 모름**(0 이 아님) |
| 완료 단계 | `stages.json` vs 로드맵 글의 `- [x]` | 권위 = `stages.json`. 단위가 달라(단계 vs 항목) 사본 표시에 'not stages' 를 달아 어긋남으로 오인하지 않게 |
| Actions 사용 분 | `usage.py` 결과만 있음 | 측정 시각(KST)을 UTC 로 바꿔 **오래된 값은 STALE** — 읽을 수 없는 시각은 '아주 오래됨'(모름이 현재로 둔갑 금지) |
| 흐름(`flow/v1`) 비용 | 통합 계약 Report 의 `cost_micro` | 월 장부 `cost_usd` 에 **섞지 않고** `flow_cost_usd` 로 따로 둠(이중 계산 방지) |

## 3. 구조
- `catalog.py` 지표 11+3개: 권위·허용 사본·허용 차이(`tol`)·유효 기간(`max_age_s`)·종류(measured/derived/estimate).
- `facts.py` 어댑터(이미 읽은 dict·문자열만 받음, 파일·네트워크 접근 없음): 비용 롤업·build 비용·Console 수동값·Actions 분·작업 기록판(기존 `ledger._verify_rows` 재사용)·CI 결과·`stages.json`·로드맵·한 줄 보고·`flow/v1` 보고.
- `integrity.py` 대조 결과 9종: OK · AGREE · CONFLICT · COPY_ONLY(사본뿐이면 올려 쓰지 않음) · AUTH_UNKNOWN · STALE · BAD_SOURCE · UNKNOWN_SUBJECT(명부에 없는 저장소) · AUTH_SELF_CONFLICT.
- `view.py` 부서별 한 줄 보기·합계(`partial` 표시, 신뢰 상태만 합산, 불리언·모름·STALE 은 안 더함)·`dashboard_ready`(충돌·사슬 깨짐이면 ready=False).
- `prices.py` 단가 이탈 탐지, `run.py` 실제 산출물 폴더 1회 읽기(`python -m hq_unify.run <폴더> --inbox <보관함> [--live-build]`).

## 4. 시험 (`tests/test_hq_unify.py`, 37개, 합성 + 실제 명부·단가표 대조 4개)
경계(허용 차이 ±, 유효 기간 ±1초), 사본뿐·모름·충돌·미등록 대상·권위 자기 충돌, 입력 불변·순서 무관, 사슬 변조 시 모름, 흐름 비용 분리, 단가 분류 7종, 명부 단가 = 비용 게이트 단가(공통 3모델) 회귀. 변이 7개(경계 `>`↔`>=` 2, 충돌 판정 제거, 사본뿐 승격, 모름→0, 신뢰 상태 확대 2) 전부 시험이 잡음.

## 5. 한계·운영 연결 조건 (이 PR 은 연결 안 함)
- 대시보드(`build.py`·`page.html`)가 이 보기를 읽게 하려면 연결 동결 해제 + 승인. 그 전에는 읽기 전용 점검 도구.
- `hq_cost` 게이트 원장(예약·PENDING)은 아직 운영에 안 붙어 권위 후보로만(`catalog` 에 자리 없음). 붙은 뒤 `cost_usd` 권위를 게이트로 올릴지는 별도 결정.
- 성과(성적표)·진척 퍼센트는 이번 범위의 사실 목록에 없음(수치가 비공개·정의가 부서마다 다름). 같은 어댑터 모양으로 한 줄씩 추가 가능.
- Console 대조 잔차·월 경계(UTC/KST)는 `cost_rollup` 이 이미 처리 — 여기서 다시 계산하지 않음.
- 미검증: 운영 대시보드와의 실제 연결, 사슬이 큰 원장(수천 줄)에서의 속도.
