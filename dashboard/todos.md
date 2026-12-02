# 내가 할 일 (대시보드 '내가 할 일' 칸의 원본)

- 대시보드를 갱신할 때 Claude 가 각 저장소의 승인 대기 문서(예: ai-securities `docs/승인_대기.md`)를 다시 읽고 이 표를 고친다.
- 날짜 칸: `YYYY-MM-DD` (그날 할 일, KST) · `지금` (날짜가 지났거나 언제든 바로) · `날짜 없음`.
- GitHub Actions 무료 분을 80% 넘게 쓰면 build.py 가 `지금` 줄을 자동으로 올린다 (`usage.py`, 한도는 `usage_config.json`).
- 표에 없는 '승인 대기' PR 은 build.py 가 `날짜 없음` 으로 자동 추가한다.
- 마지막 정리: 2026-12-02 20:10 KST (GitHub Actions 사용량 경고 추가 — 무료 분 초과 원인 확인, 지출 한도·토큰 권한 할 일)

| 날짜 | 할 일 | 저장소 | 근거 |
|---|---|---|---|
| 지금 | GitHub Actions 지출 한도 정하기 — 비공개 저장소(ai-securities · price-tag-atlas) Actions 가 12-02 14:33 KST 부터 멈춤. 원인: 12월 무료 2,000분을 이틀 만에 다 씀 (price-tag-atlas 약 1,939분). github.com → 오른쪽 위 프로필 → Settings → Billing and licensing → Budgets and alerts → Actions 예산을 $5 로 (결제 수단 등록 필요). 안 하면 01-01 09:00 KST 까지 멈춘 채로 있음. 공개 저장소는 그대로 돎 | ai-hq | https://github.com/settings/billing/budgets |
| 지금 | 본사 읽기 토큰(HQ_READ_TOKEN) 권한 추가 — github.com → Settings → Developer settings → Fine-grained tokens → HQ_READ_TOKEN → 저장소에 price-tag-atlas · price-tag-atlas-engine 추가 (Contents: Read-only), 권한에 Actions: Read-only 추가 → 저장. 안 하면 사이트의 유튜브 로드맵과 Actions 사용량이 자동으로 안 바뀜 (Claude 가 대시보드를 갱신할 때만 바뀜) | ai-hq | dashboard/README.md |
| 지금 | 외부 토큰 3개 범위 확인 (사용자만 가능, 11-25 전 권장이었음) | ai-securities | docs/승인_대기.md 2절 |
| 지금 | 2차 재점검 보류 사유 문구 고르기 (결론 '보류'는 같고 문구만 2가지) | ai-securities | reports/게이트_재점검2_2026-11-28.md |
| 2026-12-02 | #108 시세 신선도 검사 (수리 ④) — 할 일 없음: 채팅 승인(8e251d1) 끝, 오늘 일일 업무(09:15 현재 아직 안 돎) 정상이면 머지. 옛 예약(1afd997)은 무효 | ai-securities | https://github.com/lsyzxc123-tech/ai-securities/pull/108 |
| 2026-12-03 | #109 일일 업무 가드 (수리 ①, #108 뒤) | ai-securities | https://github.com/lsyzxc123-tech/ai-securities/pull/109 |
| 날짜 없음 | #10 GitHub Actions 사용량 경고 승인 여부 (대시보드 자료·화면만) | ai-hq | https://github.com/lsyzxc123-tech/ai-hq/pull/10 |
| 날짜 없음 | #118 본사 규칙 머리말 — 할 일 없음: 승인 받음, GitHub 결제 문제가 풀려 PR 시험이 통과하면 머지 | ai-securities | https://github.com/lsyzxc123-tech/ai-securities/pull/118 |
| 날짜 없음 | #100 예약 누락 대책 승인 여부 | ai-securities | https://github.com/lsyzxc123-tech/ai-securities/pull/100 |
| 날짜 없음 | #105 PR 시험 보강 승인 여부 | ai-securities | https://github.com/lsyzxc123-tech/ai-securities/pull/105 |
| 날짜 없음 | #114 점수 순서 비교 도구 — 할 일 없음: 3단계로 내려가 #108 머지 뒤 자동 머지 | ai-securities | https://github.com/lsyzxc123-tech/ai-securities/pull/114 |
| 날짜 없음 | oci-auto-retry PR #2·#3 검토 | oci-auto-retry | https://github.com/lsyzxc123-tech/oci-auto-retry/pulls |
| 날짜 없음 | momentum-bot v2 설계·합격 기준 "승인" 여부 | momentum-bot | docs/v2_설계.md |
| 날짜 없음 | SEC_USER_AGENT 저장소 변수 값 정하기 (별도 연락용 주소) | ai-securities | docs/승인_대기.md 2절 |
