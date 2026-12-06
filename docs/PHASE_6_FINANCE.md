# Phase 6 — 통합 재무·사업 관리 (합성)

작성 Claude, 2026-12-07 KST. 범위: 합성 장부·모의만. 실제 결제·청구서·계정 연결, 비용 발생은 **미승인**.
코드 `hq_core/finance.py`, 시험 `tests/test_hq_finance.py`. 완료 기준(docs/HQ_DEVELOPMENT_ROADMAP.md Phase 6): 입력과 집계의 근거 추적, 불일치는 검토 대상으로 표시.

## 1. 공통 장부 계약 `hq.ledger.v1`
| 칸 | 뜻 |
|---|---|
| entry_id | 장부 줄 id (유일) |
| unit | 계열사 (Phase 5 명부 단위 이름) |
| at | 발생 시각 ms. 기간 = Hub 예산 월(UTC 달력 월) — 예산·장부가 같은 경계. Hub 정산 줄은 **예약(claim) 시각**을 씀(월을 넘긴 작업이 두 달에 갈라져 보이지 않게) |
| category | `model_api`·`subscription`·`infra`·`data`·`tools`·`other` |
| amount | Hub 비용 단위 정수. **null = 모름 (0 아님)** |
| source | `hub_settlement`(Hub 정산) · `vendor_invoice`(청구서) · `unit_report`(부서 보고) · `manual`(수기) |
| ref | 근거 (Hub 정산은 `job:<id>:<시도>`) |
| corrects | 정정 대상 줄 id |
| approved_by | 승인자 (정정·수기는 필수, HQ 승인자 명단에 있어야 함) |
| note | 160자 |

## 2. 규칙
- 덧붙이기만(저장된 줄은 밖에서 못 고침). 같은 id·같은 내용 = 효과 없음, 같은 id·다른 내용 = 거부 + 검토 항목. 저장 기록은 밖에서 못 바꿈(조회는 사본). 다른 id 인데 (부서, 출처, ref 정규화 — 공백·대소문자 무시; Hub 정산은 부서 무관 ref 만) 가 같으면 저장은 하되 `possible_duplicate` 검토 항목 + 집계 `complete=false`.
- 정정은 같은 부서의 한 줄만 대체(이미 정정된 줄은 다시 못 고침, 정정의 정정은 가능). 원본은 남고 `trail()` 로 원본→최종 추적. 정정으로 기간을 옮길 수 있음.
- 청구서(vendor_invoice)는 이미 Hub 정산으로 잡힌 지출의 근거라 합계에 더하지 않고 `invoiced` 로 따로 보임(이중 계산 방지).
- 집계(`aggregate`)는 부서·분류별 합계마다 근거 줄 id 를 같이 냄. 모름·중복 의심·빈 달이면 `complete=false` (빈 달은 `empty=true`, 0 원이 아님).
- 대조(`reconcile`, HQ 만): Hub 정산(`hub_settlements`, 읽기 전용) ↔ 장부 hub_settlement 줄 ↔ 청구서. 검토 항목: `missing_in_ledger`·`missing_in_hub`·`amount_mismatch`·`unit_mismatch`·`duplicate_line`·`hub_cost_unknown`·`ledger_cost_unknown`·`invoice_mismatch`·`invoice_unknown`·`missing_invoice`(Hub 정산은 있는데 청구서 없음) + 그 달의 중복 의심 입력 + 거부된 입력 전부(거부 입력의 날짜는 제출자 주장이라 달로 숨기지 않음). 청구서 비교는 Hub 가 정산하는 분류(model_api)나 Hub 정산 줄이 있는 분류만 — 구독처럼 Hub 를 안 거치는 청구서는 비교 대상 아님. 자동으로 고치지 않음.
- 사업 요약(`business_summary`): 부서마다 그 달 마지막 유효 보고(hq.report.v1 검사 통과)·비용·표시(보고 없음·막힘·비용 줄 없음·비용 모름·중복 의심·잘못된 보고 무시). 비용 줄이 없으면 비용은 null (0 아님). 명단에 없는 부서의 비용도 버리지 않고 '명단에 없음' 표시로 보임.
- 노출: HQ 사람 = 전체, 계열사 사람 = 자기 부서, AI·서비스 = 재무 자료 없음 (Phase 4 콘솔 범위와 같은 구분). 권한 확인은 자료를 보기 전에 먼저(빈 달이라도 거부).

## 3. 승인 흐름
비용 한도·예산 변경은 Phase 2 그대로(서명 승인). 장부에서는 정정·수기 줄만 승인자 필요. 합성에서는 승인자 id 명단으로 확인하고, 운영에서는 Phase 2 서명으로 묶어야 함 → 관문 **G-P6-SIGN**.

## 4. 검증 (필수 검증 대응)
합계·모름 분리·근거 추적 / 기간 경계(11월 마지막 ms·12월 첫 ms) / 중복·충돌 / 정정(대체·추적·재정정 거부·기간 이동·승인자·부서 변경 거부) / 권한별 노출(HQ·부서·AI) / 대조 항목 9종 / 실제 Hub 정산 읽기(쓰기 0).

## 4-1. 독립 검증
1차(12-07): 결함 8개 확인 → 전부 수정, 회귀 시험 `tests/test_hq_finance_verify.py`. 다른 id 중복 비용, Hub 중복 줄이 합계에 그대로, 청구서 없는 정산 무표시, 비용 없음을 0 으로, 빈 달을 완료로, AI 가 빈 달에 응답 받음, 문자열 승인자 명단, 저장 줄 외부 수정.

2차(12-07): 결함 10개 확인 → 전부 수정, 회귀 시험 `tests/test_hq_finance_verify2.py`. 청구서+정산 이중 합계, 구독 청구서 거짓 불일치, 한 Hub 작업을 두 부서에 기록, ref 표기 차이, 대체된 줄과 중복 표시, 거부 입력 날짜로 숨기기, 장부 내부 dict 직접 교체, 저장 줄 JSON 불가, 명단 밖 부서 비용 누락, 다른 달 잘못된 보고 표시.

## 5. 운영 관문
- **G-P6-SIGN** (운영 차단 조건): 정정·수기 승인을 Phase 2 서명과 감사 사슬에 묶기. 장부를 Hub DB(또는 비공개 보관함)에 덧붙이기 전용으로 저장.
- **G-P6-REAL** (사용자 승인): 실제 청구서·결제·계정 자료 연결.

## 6. 하지 않은 것
실제 비용 자료 읽기, 결제·청구 연결, 공개 저장소에 실제 금액 기록, A2 고정 파일 변경.
