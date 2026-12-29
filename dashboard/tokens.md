# 토큰 만료일 (대시보드 '내가 할 일'에 자동으로 올리는 원본)

- 만료 30일 전부터 `build.py` 가 "토큰 새로 만들기" 를 만료일 날짜로 '내가 할 일'에 올린다. 만료일이 지났으면 `지금` 으로 올린다.
- 토큰을 새로 만들면 **명부 `registry/units.yaml` 의 그 토큰 `expires` 만** 고치고 `python dashboard/registry.py write` 로 아래 표를 다시 만든다 (표는 손으로 고치지 않는다). **토큰 값은 절대 여기에 적지 않는다** (이름과 날짜만).
- 만료일 칸이 비어 있으면 알림이 없다.
- 맨 위 3개의 만료일은 "2026-11-29 에 90일로 만들었다"고 보고 적은 값이다. 실제 만료일이 다르면 고친다.
- 실행 저장소 토큰 6개는 2026-12-02 밤 ~ 12-03 새벽에 90일로 만들었다 (사용자 보고서 "2027-03-02경"). 실제 만료일이 다르면 고친다.
- GitHub 토큰 이름 칸은 https://github.com/settings/personal-access-tokens 목록의 이름이다 (시크릿 이름과 다름). 값이 아니라 이름만. 비어 있으면 아직 안 맞춰 본 것.
- 2026-12-04 점검: `ais-engine-dashboard`(DASHBOARD_TOKEN) 실제 만료일은 2027-01-01 (명부에 맞춤). 아래 두 토큰은 명부 밖(외부 예약·갱신 버튼)에서 쓰이므로 지우지 않는다: `cron-dispatch`(외부 예약 서비스가 워크플로 실행), `ai-securities-dashboard-trigger`(DASHBOARD_TRIGGER_TOKEN, 증권사 사이트 '지금 갱신' 버튼). 둘 다 최근 사용됨.
- 2026-12-06 점검 (사용자 토큰 목록 캡처, 이름만): 목록의 "Never used" 는 **API 호출만** 센다. git clone·push 로만 쓰는 토큰은 계속 Never used 로 보이니 그 표시만 보고 지우지 않는다. 워크플로에서 실제로 쓰는 것 확인: `ais-engine-read`(STATE_READ_TOKEN)·`HQ_INBOX_TOKEN`·`chart-ai-core`·`earnings-ai-core`·`swing-lab-core`(CORE_REPO_TOKEN)·`ais-engine-dashboard`(DASHBOARD_TOKEN)·`pta-pipeline-ops`(OPS_TOKEN)·`HQ_DASHBOARD_TOKEN` → **유지**. `ai-securities-dashboard-trigger` 는 A2 승인으로 폐기 (엔진 #20 뒤 쓰는 곳 없음). 명부 밖 토큰: `ai-securities-dashboard`(Never used, 분리 전 비공개 저장소 게시용으로 보임 — 공개 엔진은 `ais-engine-dashboard` 를 씀) = **폐기 후보**, `ai-securities-read`(최근 2주 사용, 쓰는 곳 미확인) = 2주 뒤 사용 표시가 사라지면 폐기 후보, `dept-read` = DEPT_READ_TOKEN 으로 보임(명부의 `ais-engine-usage-read` 는 목록에 없음 → 명부 이름 확인 필요).
- **만료일 나누기 (`rules/repos.md` 3)**: 지금은 9개가 02-27 ~ 03-02 에 몰려 있다. 다시 만들 때 한꺼번에 하지 말고 2주 넘게 떨어지게 나눈다 (예: 본사 3개는 02-13, 증권사·부서는 02-27, 유튜브는 03-13 만료가 되게 날짜를 다르게).

- 2026-12-10 점검 (사용자 토큰 설정 화면 확인, 이름·날짜만): `cron-dispatch` 생성 2026-12-03 · 만료 2027-03-03 · 접근 저장소 = price-tag-atlas-pipeline + 증권사 엔진 4개 · 권한 Metadata 읽기 + Actions 읽기/쓰기 · 사용자 계정 권한 없음 · 마지막 사용일 UNKNOWN. 값은 외부 예약 서비스(이름 UNKNOWN)에 있어 ai-hq Secrets 가 아님 — 아래 표의 "새로 만든 뒤 할 일" 칸은 이 토큰에는 해당 없음(새로 만들면 그 서비스 쪽 값을 바꾸고 접근 저장소·권한을 그대로 맞춘다). 만료 알림 30일·7일·1일 전 = 2027-02-01 · 02-24 · 03-02. 삭제·재발급·권한 변경 없음.
- 2026-12-19: `cron-dispatch` 는 12-16 재발급(시크릿 환경 이전)으로 만료일이 2027-03-16 으로 명부에 반영돼 있다(위 12-10 줄의 03-03 은 옛 토큰). 할 일 칸 알림 = 만료 30일 전(2027-02-14)부터, 채팅 경보 = 14일 전부터(alerts.py TOKEN_DAYS, A2 고정 파일이라 30일로 앞당기는 건 A2 판정 12-21 뒤). 시험 tests/test_token_expiry_cron.py 가 두 값을 고정.

<!-- 명부 표 시작 (registry/units.yaml 에서 만듦, 손으로 고치지 않음) -->
| 이름 | GitHub 토큰 이름 | 부서 | 쓰는 곳 | 만료일 | 새로 만든 뒤 할 일 |
|---|---|---|---|---|---|
| HQ_READ_TOKEN | HQ_READ_TOKEN | AI 본사 | 사이트 만들 때 다른 저장소 읽기 | 2027-02-27 | ai-hq Settings → Secrets → Actions 에서 같은 이름으로 값 바꾸기 |
| HQ_DASHBOARD_TOKEN | HQ_DASHBOARD_TOKEN | AI 본사 | ai-hq-dashboard 에 사이트 올리기 | 2027-02-27 | ai-hq Settings → Secrets → Actions 에서 같은 이름으로 값 바꾸기 |
| HQ_DECISION_TOKEN | HQ_DECISION_TOKEN | AI 본사 | 사이트 승인·보류 버튼 | 2027-02-27 | ai-hq Settings → Secrets → Actions 에서 같은 이름으로 값 바꾸기 |
| HQ_INBOX_TOKEN | HQ_INBOX_TOKEN | AI 본사 | 사이트 지시 칸 — ai-hq-inbox 읽고 쓰기 | 2027-03-16 | ai-hq Settings → Secrets → Actions 에서 같은 이름으로 값 바꾸기 |
| HQ_A1_READ | HQ_A1_READ | AI 본사 | A1 서버 박동 감시(hq-a1-watch) — ai-hq-inbox 이슈 읽기 전용 | 2027-03-29 | ai-hq Settings → Secrets → Actions 에서 같은 이름으로 값 바꾸기 |
| cron-dispatch | cron-dispatch | AI 본사 | 외부 예약 서비스(이름 UNKNOWN)가 PTA 파이프라인·증권사 엔진 4개 워크플로를 정시에 실행 — Metadata 읽기·Actions 읽기/쓰기 (실제 보관 위치는 외부 서비스, ai-hq Secrets 아님. 12-10 사용자 확인: 생성 12-03·마지막 사용일 UNKNOWN. 12-16 재발급(노출됐던 옛 값 폐기)·cron-job.org 15개 갱신, 이후 dispatch 정상) | 2027-03-16 | ai-hq Settings → Secrets → Actions 에서 같은 이름으로 값 바꾸기 |
| STATE_REPO_TOKEN | ais-engine-state | AI 증권사 | ai-securities-engine 이 ai-securities(비공개)를 읽고 씀 | 2027-03-16 | ai-securities-engine Settings → Secrets → Actions 에서 같은 이름으로 값 바꾸기 |
| DASHBOARD_TOKEN | ais-engine-dashboard | AI 증권사 | ai-securities-engine 이 증권사 사이트(ai-securities-dashboard)를 올림 | 2027-03-16 | ai-securities-engine Settings → Secrets → Actions 에서 같은 이름으로 값 바꾸기 |
| STATE_READ_TOKEN | ais-engine-read | AI 증권사 | 엔진 PR 시험이 ai-securities(비공개)를 읽기만 함 — Contents 읽기 전용 | 2027-03-16 | ai-securities-engine Settings → Secrets → Actions 에서 같은 이름으로 값 바꾸기 |
| CORE_PR_TOKEN | CORE_PR_TOKEN | AI 증권사 | ai-securities-engine 이 ai-securities PR 을 읽고 시험 결과(커밋 상태)만 씀 — PR 읽기·커밋 상태 쓰기만 | 2027-03-16 | ai-securities-engine Settings → Secrets → Actions 에서 같은 이름으로 값 바꾸기 |
| DEPT_READ_TOKEN | dept-read | AI 증권사 | 사용 시간 감시가 earnings-ai·chart-ai·swing-lab·momentum-bot 의 Actions 기록을 읽기만 함 — Actions 읽기 전용 | 2027-03-17 | ai-securities-engine Settings → Secrets → Actions 에서 같은 이름으로 값 바꾸기 |
| CORE_REPO_TOKEN (chart-ai-engine) | chart-ai-core | 차트 분석 | chart-ai-engine 이 chart-ai(비공개)를 읽고 씀 | 2027-03-16 | chart-ai-engine Settings → Secrets → Actions 에서 같은 이름으로 값 바꾸기 |
| CORE_REPO_TOKEN (earnings-ai-engine) | earnings-ai-core | 실적 발표 | earnings-ai-engine 이 earnings-ai(비공개)를 읽고 씀 | 2027-03-16 | earnings-ai-engine Settings → Secrets → Actions 에서 같은 이름으로 값 바꾸기 |
| CORE_REPO_TOKEN (swing-lab-engine) | swing-lab-core | 규칙 스크리너 | swing-lab-engine 이 swing-lab(비공개)를 읽고 씀 | 2027-03-16 | swing-lab-engine Settings → Secrets → Actions 에서 같은 이름으로 값 바꾸기 |
| OPS_TOKEN | pta-pipeline-ops | Price Tag Atlas (유튜브) | price-tag-atlas-pipeline 이 price-tag-atlas(비공개)를 읽고 씀 | 2027-03-16 | price-tag-atlas-pipeline Settings → Secrets → Actions 에서 같은 이름으로 값 바꾸기 |
<!-- 명부 표 끝 -->
- 2026-12-07 00:13 KST: 사용자가 `ai-securities-dashboard-trigger` 토큰 삭제. ai-securities 시크릿 화면 캡처에 `DASHBOARD_TRIGGER_TOKEN` 없음 확인 (`DASHBOARD_TOKEN` 은 남음, 사용 중). A2 끝. 엔진 저장소 시크릿은 따로 안 봤지만 토큰 자체가 지워져 남아도 무효.
