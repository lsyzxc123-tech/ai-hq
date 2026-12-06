# Phase 5 — 전체 프로젝트 연결 (합성)

작성 Claude, 2026-12-07 KST. 범위: 합성·모의만. 실제 계열사 저장소·계정·모델·인증 연결과 비용은 **미승인**.
코드 `hq_core/connect.py` (Hub), 시험 `tests/test_hq_connect.py`·`test_hq_connect_verify.py`·`test_hq_connect_verify2.py`.
PR [#116](https://github.com/lsyzxc123-tech/ai-hq/pull/116).

## 1. 무엇을 하나
Phase 4 Router 위에 계열사 여럿을 붙일 때 필요한 것만 더했다. 새 실행 경로·외부 호출은 없다.

| 우선 항목 (사용자 12-07) | 구현 |
|---|---|
| 명부 기반 연결 | `registry/units.yaml` → `plan_links` (순수 함수) → 서명 op `link_plan` (HQ 사람만). 계획은 만든 시점의 연결 상태 digest(`base`)를 갖고, 그 사이 바뀌었으면 거부. 각 단계 `from` 이 지금 상태와 같아야 하고 같은 상태로 가는 단계는 거부. 명부에 없는 부서는 연결 유지(명부 읽기 실패가 전원 해제가 되지 않게) |
| 공통 데이터 계약 | `hq.report.v1` (`validate_report`): 키 정확히 10개, 글 160자, `cost_usd` null = 모름(0 아님), 증거 `저장소#번호` 최대 10개, `at` 상한·현재+10분 초과 거부. 서명자 부서 = 보고 부서 |
| 접근 권한 | `connected` 만 새 작업. 연결 줄이 없으면 닫힘(fail closed). 다른 부서 작업에 의존(`depends_on`)하는 요청 거부. 콘솔은 보는 사람 범위의 연결·격리 띠만 |
| 장애 격리 | 부서별 연속 실패(`failed`·`retry_wait`, 계약 위반 보고) `FAULT_LIMIT`=3 → 그 부서만 `quarantined`. 성공하면 연속 수 0. 해제는 HQ 서명 `reconnect` 만 (명부 해제→재등록으로도 안 풀림, 격리 전 상태가 paused 면 paused 로 복귀). 닫힌 부서 작업은 claim 후보에서 빠짐(`_claim_filter`) → 밀린 작업이 다른 부서를 굶기지 않음 |
| 중복 실행 방지 | 요청 키는 큐 전체에서 유일(기존). 보고는 (부서, run_id) 유일: 같은 내용 재전송 = `duplicate`(효과 없음), 다른 내용 = 거부 + 장애 1 |
| 연결 해제 | `disconnected`/`quarantined` 가 되면 대기 작업 취소·승인 회수·감사 기록. 실행 중이던 작업이 재시도·막힘으로 돌아와도 취소. 기록(감사·보고·예산)은 지우지 않음. `paused` 는 새 작업만 막고 실행 중 임대 연장은 허용(예산 동결 방지) |

## 2. 상태
`connected` → (명부 paused) `paused` / (명부 그 밖) `disconnected` / (장애) `quarantined`.
스키마 v8: `unit_links`·`unit_reports`·`unit_faults`. Hub 연결 줄이 있는 DB 에 일반 Router·Controller·Queue 가 붙으면 claim·recover 거부(`_uncontrolled`).

## 3. 기존 한 줄 보고 → hq.report.v1
지금 `dashboard/status.py` 가 각 저장소 `docs/STATUS` 한 줄을 읽는다(A2 고정 파일이라 이번에 안 바꿈). 실제 연결 때 대응:
`상태 → state`, `한 일 → done`, `남은 일 → todo`, `막힌 점 → blocked`, `비용(모름=null) → cost_usd`, `PR 번호 → evidence`, 커밋 시각 → `at`, 커밋 SHA → `run_id`.
바꾸는 시점은 A2 기준선이 끝난 뒤(측정 파일 해시가 바뀌면 기준선이 다시 시작됨, `docs/AUTONOMY_A2_BASELINE.md` 0절).

## 4. 검증
- 독립 검증 1차: 결함 7개 확인 → 전부 수정, 회귀 시험 13개 (`test_hq_connect_verify.py`).
- 독립 검증 2차: 결함 6개 확인 → 5개 수정(F1 이중 취소, F2 부서 간 의존, F3 격리 해제 뒤 명부 무시, F4 무의미 계획 단계로 재시도 대기 건너뛰기, F5 일시 정지 중 임대 만료→예산 동결). F6 은 아래 관문 (기대 실패 시험으로 남김).
- 전체 unittest, `python -m hq_core.router` 모의, numleak 0. CI Linux·Windows 는 PR 에서.

## 5. 운영 관문 (registry/stages.json)
- **G-P5-BLAME** (운영 차단 조건, 유지): 합성 구현은 7절. 실제 실행기·자원의 실행 증거로 운영 검증할 때까지 차단 유지 (사용자 12-07).
- **G-P5-REAL** (사용자 승인): 실제 계열사 저장소·토큰·보고 수집을 Hub 에 연결하는 일. 권한 확대·비용 여부를 같이 올림.

## 7. 장애 귀책 분류 (G-P5-BLAME, 사용자 Phase 5 검토 12-07)
실패한 시도(`failed`·`retry_wait`, 임대 상실)마다 Hub 가 **실행 기록만으로** 귀책을 정한다. 실패 글·실행기·AI 의 주장은 보지 않는다. 기록 `unit_outcomes`(스키마 v9, 24시간 보관), 판단마다 감사 `blame`.

| 유형 | 판단 근거 (위에서부터 먼저 맞는 것) | 부서 격리 횟수 | 자원 회로 차단 |
|---|---|---|---|
| CONTROL | 실행 중 작업에 승인·경로 기록이 없음 (공통 통제 무결성) | — | — → **전체 안전 정지**(긴급 중단, HQ 서명으로 해제) |
| EXECUTOR | 임대 만료·실행기 침묵, 또는 같은 실행기가 다른 부서에서도 실패했고 자원은 다른 실행기에서 성공 | 안 셈 | 안 셈 |
| QUOTA | 그 자원 사용량 창이 가득 참 | 안 셈 | 안 셈 |
| RESOURCE | HALF-OPEN 시험 실패, 또는 다른 부서도 같은 자원에서 실패했고 그 뒤 성공 없음 | 안 셈 | 셈 |
| UNIT | 자원이 다른 부서에서, 실행기가 어디서든 각자 마지막 실패 뒤 성공 (둘 다 증명) + 최종 실패 | 셈 | 안 셈 |
| TASK | 위 증명 + 재시도가 남은 실패 | 안 셈 | 안 셈 |
| UNKNOWN | 그 밖 (증명 없음) | 안 셈 | 셈 (공용 자원 안전 보류) |

- 원인 불명은 정상·부서 귀책으로 처리하지 않고 자원 회로 쪽으로 보류한다. 회로는 연속 3회(기존)로 열리고 60초 뒤 **HALF-OPEN**: 시험 1건만 실행, 성공이면 닫힘, 실패면 다시 열림.
- 다른 계열사 정상 업무는 계속 허용(부서 격리는 그 부서만). CONTROL 만 전체 정지.
- 귀책은 비용 정산과 따로 논다: 예약·정산·동결 기록을 바꾸지 않는다.
- 옛 F6 기대 실패 시험은 `tests/test_hq_blame.py` 의 정상 회귀 시험으로 옮겼다.
- 한계: 증거 창 10분, 자원·실행기 하나만 쓰는 초기에는 대부분 UNKNOWN(부서 격리가 늦어짐 — 안전 쪽). 실제 운영 검증은 G-P5-BLAME.

## 6. 하지 않은 것
실제 저장소 읽기·쓰기, 토큰·계정, 실제 모델, 예약 변경, A2 고정 파일(build.py·discover.py·agenda.py 등) 변경.
