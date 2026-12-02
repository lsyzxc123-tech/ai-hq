# 내가 할 일 (대시보드 '내가 할 일' 칸의 원본)

- 대시보드를 갱신할 때 Claude 가 각 저장소의 승인 대기 문서(예: ai-securities `docs/승인_대기.md`)를 다시 읽고 이 표를 고친다.
- 날짜 칸: `YYYY-MM-DD` (그날 할 일, KST) · `지금` (날짜가 지났거나 언제든 바로) · `날짜 없음`.
- 표에 없는 '승인 대기' PR 은 build.py 가 `날짜 없음` 으로 자동 추가한다.
- 마지막 정리: 2026-12-02 19:58 KST (새 저장소 5개 연결 — PR 4개 열림, 전부 문서·본사 쪽 자료)

| 날짜 | 할 일 | 저장소 | 근거 |
|---|---|---|---|
| 지금 | GitHub 결제 문제 풀기 — Actions 작업이 12-02 14:33 KST 부터 전부 시작 안 됨 (예약 실행·PR 시험·사이트 게시 포함). github.com → 오른쪽 위 프로필 → Settings → Billing and licensing 에서 결제 수단·지출 한도 확인 | ai-securities | https://github.com/lsyzxc123-tech/ai-securities/actions/runs/46863326044 |
| 지금 | 외부 토큰 3개 범위 확인 (사용자만 가능, 11-25 전 권장이었음) | ai-securities | docs/승인_대기.md 2절 |
| 지금 | 2차 재점검 보류 사유 문구 고르기 (결론 '보류'는 같고 문구만 2가지) | ai-securities | reports/게이트_재점검2_2026-11-28.md |
| 2026-12-02 | #108 시세 신선도 검사 (수리 ④) — 할 일 없음: 채팅 승인(8e251d1) 끝, 오늘 일일 업무(09:15 현재 아직 안 돎) 정상이면 머지. 옛 예약(1afd997)은 무효 | ai-securities | https://github.com/lsyzxc123-tech/ai-securities/pull/108 |
| 2026-12-03 | #109 일일 업무 가드 (수리 ①, #108 뒤) | ai-securities | https://github.com/lsyzxc123-tech/ai-securities/pull/109 |
| 날짜 없음 | #8 로드맵 자동 연결 (부서 3개 추가, #7 포함) 승인 여부 | ai-hq | https://github.com/lsyzxc123-tech/ai-hq/pull/8 |
| 날짜 없음 | #9 새 프로젝트 2개(유튜브·공고브리프) 로드맵·명단·대시보드 추가 승인 여부 (#8·#7 포함 — 이것만 승인해도 됨) | ai-hq | https://github.com/lsyzxc123-tech/ai-hq/pull/9 |
| 날짜 없음 | #47 본사 규칙 머리말 승인 여부 (문서만) | price-tag-atlas | https://github.com/lsyzxc123-tech/price-tag-atlas/pull/47 |
| 날짜 없음 | #1 본사 규칙 CLAUDE.md 승인 여부 (문서만) | price-tag-atlas-site | https://github.com/lsyzxc123-tech/price-tag-atlas-site/pull/1 |
| 날짜 없음 | #5 본사 규칙 CLAUDE.md 승인 여부 (문서만) | bid-brief | https://github.com/lsyzxc123-tech/bid-brief/pull/5 |
| 날짜 없음 | 본사 읽기 토큰(HQ_READ_TOKEN)에 price-tag-atlas 읽기 권한 추가 — 안 하면 사이트의 유튜브 로드맵이 자동 갱신 안 됨. github.com → Settings → Developer settings → Fine-grained tokens → 그 토큰 → Repository access 에 price-tag-atlas 추가 | ai-hq | dashboard/tokens.md |
| 날짜 없음 | #118 본사 규칙 머리말 승인 여부 (문서만) | ai-securities | https://github.com/lsyzxc123-tech/ai-securities/pull/118 |
| 날짜 없음 | #10 본사 규칙 머리말 + 로드맵 문서 승인 여부 | chart-ai | https://github.com/lsyzxc123-tech/chart-ai/pull/10 |
| 날짜 없음 | #1 본사 규칙 CLAUDE.md + 로드맵 문서 승인 여부 | earnings-ai | https://github.com/lsyzxc123-tech/earnings-ai/pull/1 |
| 날짜 없음 | #6 본사 규칙 머리말 + 로드맵 문서 승인 여부 | swing-lab | https://github.com/lsyzxc123-tech/swing-lab/pull/6 |
| 날짜 없음 | #3 본사 규칙 머리말 승인 여부 (문서만, 실행 없음) | momentum-bot | https://github.com/lsyzxc123-tech/momentum-bot/pull/3 |
| 날짜 없음 | #5 본사 규칙 CLAUDE.md 승인 여부 | oci-auto-retry | https://github.com/lsyzxc123-tech/oci-auto-retry/pull/5 |
| 날짜 없음 | #100 예약 누락 대책 승인 여부 | ai-securities | https://github.com/lsyzxc123-tech/ai-securities/pull/100 |
| 날짜 없음 | #105 PR 시험 보강 승인 여부 | ai-securities | https://github.com/lsyzxc123-tech/ai-securities/pull/105 |
| 날짜 없음 | #114 점수 순서 비교 도구 — 할 일 없음: 3단계로 내려가 #108 머지 뒤 자동 머지 | ai-securities | https://github.com/lsyzxc123-tech/ai-securities/pull/114 |
| 날짜 없음 | oci-auto-retry PR #2·#3 검토 | oci-auto-retry | https://github.com/lsyzxc123-tech/oci-auto-retry/pulls |
| 날짜 없음 | momentum-bot v2 설계·합격 기준 "승인" 여부 | momentum-bot | docs/v2_설계.md |
| 날짜 없음 | SEC_USER_AGENT 저장소 변수 값 정하기 (별도 연락용 주소) | ai-securities | docs/승인_대기.md 2절 |
