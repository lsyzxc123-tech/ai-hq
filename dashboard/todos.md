# 내가 할 일 (대시보드 '내가 할 일' 칸의 원본)

- 대시보드를 갱신할 때 Claude 가 각 저장소의 승인 대기 문서(예: ai-securities `docs/승인_대기.md`)를 다시 읽고 이 표를 고친다.
- 날짜 칸: `YYYY-MM-DD` (그날 할 일, KST) · `지금` (날짜가 지났거나 언제든 바로) · `날짜 없음`.
- 비공개 저장소에서 Actions 가 다시 돌면 build.py 가 `지금` 줄을 자동으로 올린다 (`usage.py`, 설정은 `usage_config.json`. 실행은 2026-12-03 부터 공개 저장소에서만 돎).
- 표에 없는 '승인 대기' PR 은 build.py 가 `날짜 없음` 으로 자동 추가한다.
- 마지막 정리: 2027-01-02 KST (끝난 줄 3개 삭제: 12-30 PC·12-31 Console 확인·롱폼 2편 검토 — 12-31 캡처·12-30 세션 기록·롱폼 2~4편 공개 예약 확인 근거, 증권사 1-1 earnings 판정 줄 추가). 그 전 2026-12-30 KST (일정 줄 추가·옛 줄 2개 '확인 필요' 표시). 그 전 2026-12-22 KST (끝난 서명 키 등록 줄 삭제: 공개 키 registry/approver.pub 가 main 에 있음). 그 전 정리 2026-12-08 KST (끝난 PR·낡은 줄 삭제. 이 표는 줄마다 근거 PR 링크를 적고 PR 이 끝나면 지운다. 사용자 일정은 roadmap.md 일정 표가 원본이고 sync.py 가 자동 정리)

| 날짜 | 할 일 | 저장소 | 근거 |
|---|---|---|---|
| 지금 | 본사 읽기 토큰(HQ_READ_TOKEN) 권한 확인 — 확인 필요(토큰 설정 화면은 대표만 볼 수 있어 AI가 근거를 못 봄. 읽기 전용만, 만료 2027-02-27 이하) | ai-hq | dashboard/README.md |
| 날짜 없음 | SEC_USER_AGENT 저장소 변수 값 정하기 (별도 연락용 주소) | ai-securities | docs/승인_대기.md 2절 |
| 지금 | OCI 백업·점검 1회 (Cloud Shell) — 확인 필요(끝났다는 기록을 못 찾음) | oci-auto-retry | https://github.com/lsyzxc123-tech/oci-auto-retry/blob/main/docs/확보_순서.md |
| 2027-01-06 | 증권사 4차 판정·해제 묶음 승인 | ai-securities | roadmap.md 일정 |
| 2027-01-06 전 | 증권사 4차 판정 1-1: 12-23 earnings-ai 일일 실행 1건 실패를 운영 오류로 셀지 외부 장애로 적을지 결정 (대표 결정 카드로 올림) | ai-securities | docs/분석/4차판정_사전점검_2027-01-02.md |
| 2027-01-07 | PTA 운영 판정(01-06 10:00~01-07 10:00 시청 지속 자료 한 번 읽기) | price-tag-atlas | roadmap.md 일정 |
| 2027-02-12 | 토큰 1차 재발급(G1) | ai-hq | roadmap.md |
| 2027-01-06 뒤 | #281 (UTC 자정 경계 kick_due, 증권사 score 누락 자동 깨우기가 처음 가능해짐) 승인 여부 — 추천: 증권사 4차 판정(01-06) 뒤 (12-19 판정은 보류로 연장). 되돌리기: PR 닫기 | ai-hq | https://github.com/lsyzxc123-tech/ai-hq/pull/281 |
