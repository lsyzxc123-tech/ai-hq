# 비서실장 흐름 격리 시제품 (지시 접수→분해→배정→보고, 모의 자료)

- 작성: Claude (밤샘 과제 3, 2026-12-22 KST). 상태: **격리 시제품 · 합성 시험만 · 운영 연결 0 · 쓰기 0 · $0**. 합성 PASS ≠ 운영 PASS.
- 위치: `prototype/chief_flow/` (`flow.py`·`mock_data.py`), 시험 `tests/test_chief_flow.py`(16개).
- 근거 메모: hq-core-audit-1209(비서실장 = 기존 코디네이터 채팅이 이미 하는 역할, 새 인증·LLM 채팅 비추천), workplan-engine-1215(분해 엔진 `prototype/hq_chat/workplan.py`).

## 흐름
| 단계 | 함수 | 쓰는 부품 (새 엔진 없음) | 막는 것 |
|---|---|---|---|
| 1 접수 | `receive` | `hq_chat.intake` 숨은 글자·지문 | 빈 글·20000자 초과·숨은 글자 → 접수 거부(외부 글은 데이터) |
| 2 분해 | `decompose` | `hq_chat.workplan.run` (업무 11칸·의존·충돌·동시 ≤3·승인 등급 S/A/B/C) | 비용 모름(E7)·승인 필요(E5)는 BLOCKED/APPROVAL_REQUIRED |
| 3 배정 | `assign` | `hq_core.router_lab.lab_rank` (읽기 import 만, Router·Queue 는 부르지 않음) | 승인 필요 = 카드로만(배정 X), 막힘 = 보류, 자원 없음 = NO_RESOURCE |
| 4 모의 실행 | `run_mock` | 종류별 고정 결과 | 실제 작업 없음, 모든 결과에 `mock:true`, 모르는 종류 = NOT_RUN |
| 5 보고 | `report` | `rules/report.md` 칸 | "실제 실행 NOT_RUN" 명시, 비용 $0 |

## 격리 근거 (시험이 고정)
- 소스에 파일 쓰기·네트워크·프로세스·`os.environ` 호출이 없다(AST 검사). 실행 전후 `hq_core`·`registry`·`dashboard` 의 `git status` 가 같다.
- `hq_core` 에서는 `router_lab` 하나만 import. 동결(`hq_core/`·`tools/c2_host.py`·`discover.DET_FILES`) 수정 0.
- 승인은 만들지 않는다: 계획은 '할 수 있는 순서'일 뿐 실행·머지 권한이 아니다.

## 실측 (모의 지시 3건)
- `ok`(비용 $0 명시, 업무 5): 5개 배정·카드 0·보류 0. `approval`(키 폐기 포함): 카드 1(S등급)·배정 0·보류 1. `nocost`(비용 미명시): E7 로 배정 0.
- 기록 0 인 `Book()` 이면 router_lab 의 '미검증 자원은 위험 2 이상 업무 제외' 규칙 때문에 5개 중 3개만 배정(시험 고정). 모의 기록(`mock_data.warm_book`)은 가짜다 — 실제 연결은 `log.jsonl` 에 n≥12 가 쌓인 뒤(과제 10 분석 참조).

## 일부러 안 한 것
실제 지시 수집·스레드 생성·큐 적재·서명 승인·대시보드 연결·예약. 연결은 각각 별도 승인(workplan-1215 의 '남은 결정'과 같음). 실제 지시 표본 20개+ 재측정도 별도.
