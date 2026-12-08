# 내가 할 일 (대시보드 '내가 할 일' 칸의 원본)

- 대시보드를 갱신할 때 Claude 가 각 저장소의 승인 대기 문서(예: ai-securities `docs/승인_대기.md`)를 다시 읽고 이 표를 고친다.
- 날짜 칸: `YYYY-MM-DD` (그날 할 일, KST) · `지금` (날짜가 지났거나 언제든 바로) · `날짜 없음`.
- 비공개 저장소에서 Actions 가 다시 돌면 build.py 가 `지금` 줄을 자동으로 올린다 (`usage.py`, 설정은 `usage_config.json`. 실행은 2026-12-03 부터 공개 저장소에서만 돎).
- 표에 없는 '승인 대기' PR 은 build.py 가 `날짜 없음` 으로 자동 추가한다.
- 마지막 정리: 2026-12-08 KST (끝난 PR·낡은 줄 삭제. 이 표는 줄마다 근거 PR 링크를 적고 PR 이 끝나면 지운다. 사용자 일정은 roadmap.md 일정 표가 원본이고 sync.py 가 자동 정리)

| 날짜 | 할 일 | 저장소 | 근거 |
|---|---|---|---|
| 지금 | 본사 읽기 토큰(HQ_READ_TOKEN) 권한 확인 (읽기 전용만, 보안 최우선) — github.com → Settings → Developer settings → Fine-grained tokens → HQ_READ_TOKEN → Repository access 는 'Only select repositories' 로 명부의 읽는 저장소만(모든 저장소 X) → 권한은 Contents: Read-only, Pull requests: Read-only, Actions: Read-only (쓰기 권한 없음) → 만료일은 지금 값(2027-02-27) 이하로 → 저장. Actions 읽기가 있어야 비공개 저장소의 신호등이 '모름' 에서 바뀜 | ai-hq | dashboard/README.md |
| 날짜 없음 | #100 예약 누락 대책 — 초안·공개 엔진 전환 뒤 여기서 머지해도 효과 없음. 채팅에 "100 엔진으로"(추천) 또는 "100 닫기" | ai-securities | https://github.com/lsyzxc123-tech/ai-securities/pull/100 |
| 날짜 없음 | #105 PR 시험 보강 승인 여부 | ai-securities | https://github.com/lsyzxc123-tech/ai-securities/pull/105 |
| 날짜 없음 | #114 점수 순서 비교 도구 — 할 일 없음: 3단계로 내려가 #108 머지 뒤 자동 머지 | ai-securities | https://github.com/lsyzxc123-tech/ai-securities/pull/114 |
| 날짜 없음 | oci-auto-retry PR #2·#3 검토 | oci-auto-retry | https://github.com/lsyzxc123-tech/oci-auto-retry/pulls |
| 날짜 없음 | momentum-bot v2 설계·합격 기준 "승인" 여부 | momentum-bot | docs/v2_설계.md |
| 날짜 없음 | SEC_USER_AGENT 저장소 변수 값 정하기 (별도 연락용 주소) | ai-securities | docs/승인_대기.md 2절 |
| 지금 | OCI 백업·점검 1회 (Cloud Shell) | oci-auto-retry | https://github.com/lsyzxc123-tech/oci-auto-retry/blob/main/docs/확보_순서.md |
| 지금 | 서명 키 만들기 + 저장소 변수 HQ_APPROVER_FP 등록 | ai-hq | https://github.com/lsyzxc123-tech/ai-hq/settings/variables/actions |
| 날짜 없음 | momentum-bot v2 PR #1 "승인" 여부 (사용량 초기화 뒤) | momentum-bot | https://github.com/lsyzxc123-tech/momentum-bot/pull/1 |
