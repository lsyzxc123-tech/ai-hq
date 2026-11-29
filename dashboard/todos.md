# 내가 할 일 (대시보드 '내가 할 일' 칸의 원본)

- 대시보드를 갱신할 때 Claude 가 각 저장소의 승인 대기 문서(예: ai-securities `docs/승인_대기.md`)를 다시 읽고 이 표를 고친다.
- 날짜 칸: `YYYY-MM-DD` (그날 할 일, KST) · `지금` (날짜가 지났거나 언제든 바로) · `날짜 없음`.
- 표에 없는 '승인 대기' PR 은 build.py 가 `날짜 없음` 으로 자동 추가한다.
- 마지막 정리: 2026-11-29 17:40 KST (ai-securities 승인_대기.md 2026-11-29 14:31 KST 판 기준)

| 날짜 | 할 일 | 저장소 | 근거 |
|---|---|---|---|
| 지금 | 외부 토큰 3개 범위 확인 (사용자만 가능, 11-25 전 권장이었음) | ai-securities | docs/승인_대기.md 2절 |
| 지금 | 2차 재점검 보류 사유 문구 고르기 (결론 '보류'는 같고 문구만 2가지) | ai-securities | reports/게이트_재점검2_2026-11-28.md |
| 2026-11-29 | 본사 대시보드 스크립트 PR #1 승인 여부 | ai-hq | https://github.com/lsyzxc123-tech/ai-hq/pull/1 |
| 2026-11-30 | #80 건강검진 + 자동 복구 "승인 #80" 여부 | ai-securities | https://github.com/lsyzxc123-tech/ai-securities/pull/80 |
| 2026-12-01 | #107 휴장일·반일장 달력 승인 여부 (수리 ③) | ai-securities | https://github.com/lsyzxc123-tech/ai-securities/pull/107 |
| 2026-12-02 | #108 시세 신선도 검사 승인 여부 (수리 ④, #107 뒤) | ai-securities | https://github.com/lsyzxc123-tech/ai-securities/pull/108 |
| 2026-12-03 | #109 일일 업무 가드 승인 여부 (수리 ①, #108 뒤) | ai-securities | https://github.com/lsyzxc123-tech/ai-securities/pull/109 |
| 2026-12-06 | 3차 재점검 기준 초안 승인 (새 점검 기간 12-07 시작 목표, 그 전에) | ai-securities | docs/분석/게이트_3차점검_기준초안_2026-11-28.md |
| 날짜 없음 | #100 예약 누락 대책 승인 여부 | ai-securities | https://github.com/lsyzxc123-tech/ai-securities/pull/100 |
| 날짜 없음 | #105 PR 시험 보강 승인 여부 | ai-securities | https://github.com/lsyzxc123-tech/ai-securities/pull/105 |
| 날짜 없음 | oci-auto-retry PR #2·#3 검토 | oci-auto-retry | https://github.com/lsyzxc123-tech/oci-auto-retry/pulls |
| 날짜 없음 | momentum-bot v2 설계·합격 기준 "승인" 여부 | momentum-bot | docs/v2_설계.md |
| 날짜 없음 | SEC_USER_AGENT 저장소 변수 값 정하기 (별도 연락용 주소) | ai-securities | docs/승인_대기.md 2절 |
| 날짜 없음 | 명단 밖 저장소 5개를 어느 프로젝트에 넣을지, 월 한도 채우기 | ai-hq | projects.md |
