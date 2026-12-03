# 내가 할 일 (대시보드 '내가 할 일' 칸의 원본)

- 대시보드를 갱신할 때 Claude 가 각 저장소의 승인 대기 문서(예: ai-securities `docs/승인_대기.md`)를 다시 읽고 이 표를 고친다.
- 날짜 칸: `YYYY-MM-DD` (그날 할 일, KST) · `지금` (날짜가 지났거나 언제든 바로) · `날짜 없음`.
- 비공개 저장소에서 Actions 가 다시 돌면 build.py 가 `지금` 줄을 자동으로 올린다 (`usage.py`, 설정은 `usage_config.json`. 실행은 2026-12-03 부터 공개 저장소에서만 돎).
- 표에 없는 '승인 대기' PR 은 build.py 가 `날짜 없음` 으로 자동 추가한다.
- 마지막 정리: 2026-12-03 09:15 KST (#109 예약 머지 막힘 반영, #108 머지됨이라 뺌)

| 날짜 | 할 일 | 저장소 | 근거 |
|---|---|---|---|
| 지금 | 지시 칸 토큰(HQ_INBOX_TOKEN) 만들기 — github.com → Settings → Developer settings → Fine-grained tokens → Generate new token. 이름 `HQ_INBOX_TOKEN`, 만료 Custom 2027-03-16, Repository access: Only select → `ai-hq-inbox` 하나, 권한 Contents: Read and write (나머지 없음) → 만든 값을 ai-hq → Settings → Secrets and variables → Actions → New repository secret 에 같은 이름으로 저장. 다 하면 Claude 에게 '지시 토큰 넣었어'. 안 하면 사이트 지시 칸이 꺼져 있음 (claude.ai 대시보드 지시 칸은 바로 됨) | ai-hq | dashboard/지시처리.md |
| 지금 | ai-hq-inbox Actions 끄기 — github.com/lsyzxc123-tech/ai-hq-inbox → Settings → Actions → General → Disable actions → Save (워크플로가 없어 지금도 안 돌지만 혹시 몰라 꺼 둠) | ai-hq-inbox | ai-hq-inbox/README.md |
| 지금 | 본사 읽기 토큰(HQ_READ_TOKEN) 권한 확인 (읽기 전용만, 보안 최우선) — github.com → Settings → Developer settings → Fine-grained tokens → HQ_READ_TOKEN → Repository access 는 'Only select repositories' 로 명부의 읽는 저장소만(모든 저장소 X) → 권한은 Contents: Read-only, Pull requests: Read-only, Actions: Read-only (쓰기 권한 없음) → 만료일은 지금 값(2027-02-27) 이하로 → 저장. Actions 읽기가 있어야 비공개 저장소의 신호등이 '모름' 에서 바뀜 | ai-hq | dashboard/README.md |
| 지금 | 부서 실행 저장소 3개 외부 기여자 PR 승인 설정 — chart-ai-engine · earnings-ai-engine · swing-lab-engine 각각 Settings → Actions → General → "Require approval for all external contributors" 선택 → Save. 이미 했으면 할 일 없음 (Claude 는 이 설정을 못 읽음) | ai-hq | rules/repos.md |
| 지금 | 외부 토큰 3개 범위 확인 (사용자만 가능, 11-25 전 권장이었음) | ai-securities | docs/승인_대기.md 2절 |
| 지금 | 2차 재점검 보류 사유 문구 고르기 (결론 '보류'는 같고 문구만 2가지) | ai-securities | reports/게이트_재점검2_2026-11-28.md |
| 2026-12-03 | #109 일일 업무 가드 — 예약 머지 막힘: 공개 엔진 전환 뒤 여기서 머지해도 효과 없음. 할 일: 채팅에 "109 엔진으로" (공개 엔진에 새 PR·여기 #109 닫기, 추천) 또는 "109 그대로" 라고 답하기, 12-07 전 | ai-securities | https://github.com/lsyzxc123-tech/ai-securities/pull/109 |
| 날짜 없음 | #100 예약 누락 대책 승인 여부 | ai-securities | https://github.com/lsyzxc123-tech/ai-securities/pull/100 |
| 날짜 없음 | #105 PR 시험 보강 승인 여부 | ai-securities | https://github.com/lsyzxc123-tech/ai-securities/pull/105 |
| 날짜 없음 | #114 점수 순서 비교 도구 — 할 일 없음: 3단계로 내려가 #108 머지 뒤 자동 머지 | ai-securities | https://github.com/lsyzxc123-tech/ai-securities/pull/114 |
| 날짜 없음 | oci-auto-retry PR #2·#3 검토 | oci-auto-retry | https://github.com/lsyzxc123-tech/oci-auto-retry/pulls |
| 날짜 없음 | momentum-bot v2 설계·합격 기준 "승인" 여부 | momentum-bot | docs/v2_설계.md |
| 날짜 없음 | SEC_USER_AGENT 저장소 변수 값 정하기 (별도 연락용 주소) | ai-securities | docs/승인_대기.md 2절 |
