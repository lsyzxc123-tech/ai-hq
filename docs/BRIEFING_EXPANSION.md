# 브리핑·대시보드 정보 확장 (P1, 2026-12-10 지시)

상태: 개발·합성 시험 단계. **실제 운영 연결 NOT_RUN** (예약·채팅 게시·공개 게시에 연결 안 함). 추가 비용 0.
범위: `dashboard/brief.py` 의 brief.json `panels` 와 시제품 `prototype/chief/index.html` 만. `build.py`·`page.html`·`discover.DET_FILES`(A2 고정)는 안 건드린다.

## 1. 완료 조건 (구현 전에 고정)
지시 8항목마다 칸 하나, 칸마다 근거·모름 규칙을 지킨다.

| # | 지시 항목 | 칸 | 입력(읽기만) | 모름·빈 칸 규칙 |
|---|---|---|---|---|
| 1 | 전체 프로젝트·부서 상태 | `units` | `registry/units.yaml` | 명부에 적힌 status 그대로. 못 읽으면 UNKNOWN |
| 2 | 현재 수행 업무 | `now` | `orders.jsonl`(처리 중), 기록판 RUNNING | 채팅 스레드에서 진행 중인 일은 기록이 없어 `unknown` 에 명시. 0건이면 empty |
| 3 | 사용자 지시·처리 상태 | `orders` | `orders.jsonl` | 지시마다 상태·시각. 파일 없으면 UNKNOWN |
| 4 | 단계별 진행률 + 산정 근거 | `progress` | `roadmap.md` 체크 항목, `units.yaml` 로드맵 칸 | 근거 = 체크 d/전체 t (항목 수 비율, 작업량 아님). 로드맵 칸·항목 없으면 pct=null, "UNKNOWN" |
| 5 | 승인 대기·차단 사유 | `blocked` | 기록판 승인 대기, `stages.json` 열린 관문, 지시 중 승인 필요·막힘 | 사유 문장 필수. 읽기 실패는 UNKNOWN |
| 6 | 다음 실행 예정 | `next` | `dashboard/schedules.json` cron, `freezes.json` 날짜 | 회차 없는 업무는 "예정 없음" 명시. cron 은 예정이지 실제 시작 보장 아님 |
| 7 | 검증 결과 | `verify` | `stages.json` 관문 근거 | 합성(synthetic)과 실제(real)를 따로 센다. 실제 PASS 0건이면 0건이라 적고 `unknown` 에 운영 관측 입력 없음 |
| 7 | 비용 | `cost`(기존) | Actions 사용량 | AI API·구독·OCI 는 UNKNOWN 유지 (0 아님) |
| 8 | 마지막 갱신 시각 | `freshness` | 입력별 실제 자료 시각 | 읽은 시각이 아니라 **자료 안의 시각**. 시각 못 읽으면 "모름". 기준 있는 입력만 낡음 표시 |

공통: 근거 없는 줄은 칸에 안 넣는다(`_panel`). 임의 수치 금지. 시험이 위를 확인한다.
검증 방법: `python -m unittest tests.test_brief tests.test_chief_proto` + 실제 보관함 자료로 `python dashboard/brief.py --no-net` (읽기만, 파일 안 씀) + 시제품 렌더 확인.
복구: 새 칸 추가뿐이라 되돌리려면 이 PR 되돌리기. 기존 5칸·items 계약은 그대로.
