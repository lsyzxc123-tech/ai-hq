# 내가 할 일 (대시보드 '내가 할 일' 칸의 원본)

- 대시보드를 갱신할 때 Claude 가 각 저장소의 승인 대기 문서(예: ai-securities `docs/승인_대기.md`)를 다시 읽고 이 표를 고친다.
- 날짜 칸: `YYYY-MM-DD` (그날 할 일, KST) · `지금` (날짜가 지났거나 언제든 바로) · `날짜 없음`.
- 비공개 저장소에서 Actions 가 다시 돌면 build.py 가 `지금` 줄을 자동으로 올린다 (`usage.py`, 설정은 `usage_config.json`. 실행은 2026-12-03 부터 공개 저장소에서만 돎).
- 표에 없는 '승인 대기' PR 은 build.py 가 `날짜 없음` 으로 자동 추가한다.
- 마지막 정리: 2026-12-08 KST (끝난 PR·낡은 줄 삭제. 이 표는 줄마다 근거 PR 링크를 적고 PR 이 끝나면 지운다. 사용자 일정은 roadmap.md 일정 표가 원본이고 sync.py 가 자동 정리)

| 날짜 | 할 일 | 저장소 | 근거 |
|---|---|---|---|
| 지금 | 본사 읽기 토큰(HQ_READ_TOKEN) 권한 확인 (읽기 전용만, 보안 최우선) — github.com → Settings → Developer settings → Fine-grained tokens → HQ_READ_TOKEN → Repository access 는 'Only select repositories' 로 명부의 읽는 저장소만(모든 저장소 X) → 권한은 Contents: Read-only, Pull requests: Read-only, Actions: Read-only (쓰기 권한 없음) → 만료일은 지금 값(2027-02-27) 이하로 → 저장. Actions 읽기가 있어야 비공개 저장소의 신호등이 '모름' 에서 바뀜 | ai-hq | dashboard/README.md |
| 날짜 없음 | SEC_USER_AGENT 저장소 변수 값 정하기 (별도 연락용 주소) | ai-securities | docs/승인_대기.md 2절 |
| 지금 | OCI 백업·점검 1회 (Cloud Shell) | oci-auto-retry | https://github.com/lsyzxc123-tech/oci-auto-retry/blob/main/docs/확보_순서.md |
| 지금 | 서명 키 만들기 + 저장소 변수 HQ_APPROVER_FP 등록 | ai-hq | https://github.com/lsyzxc123-tech/ai-hq/settings/variables/actions |
| 12-19 판정 뒤 | #281 (UTC 자정 경계 kick_due, 증권사 score 누락 자동 깨우기가 처음 가능해짐) 승인 여부 — 추천: 판정 뒤. 되돌리기: PR 닫기 | ai-hq | https://github.com/lsyzxc123-tech/ai-hq/pull/281 |
| 12-21 판정 뒤 | A2 시도 3 재시작 승인 여부 (2차 FAIL: 표본 규칙상 우선순위 적절성 PASS 불가). 초안 project-files night-1220b/01_A2_3차_사전등록_초안.md. 되돌리기: 승인 안 하면 A2 그대로 종료 | ai-hq | 보관함 reports/2026-12-21-a2-attempt2-result.md |
