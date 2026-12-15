# 프로젝트 명단

모르는 칸은 비워 둔다. 부서·저장소의 원본은 조직 명부 `registry/units.yaml` 이다 — 저장소 칸은 명부와 같아야 한다 (`python dashboard/registry.py check` 가 확인).

| 이름 | 저장소 | 상태 | 월 비용 한도 | 다음 할 일 | 만드는 이유 | 마지막 점검일 |
|---|---|---|---|---|---|---|
| AI 본사 | lsyzxc123-tech/ai-hq, lsyzxc123-tech/ai-hq-dashboard, lsyzxc123-tech/ai-hq-inbox | 진행 중 | | 실행 저장소 연결 PR 승인 (본사 #12 포함 PR · 엔진 4개 · 파이프라인 #3), 12-03 공개 실행 첫 정기 실행 확인 | 모든 AI 프로젝트의 공통 규칙·명단·대시보드를 한곳에서 관리 | 2026-12-02 |
| AI 증권사 | lsyzxc123-tech/ai-securities, lsyzxc123-tech/ai-securities-engine, lsyzxc123-tech/chart-ai, lsyzxc123-tech/chart-ai-engine, lsyzxc123-tech/earnings-ai, lsyzxc123-tech/earnings-ai-engine, lsyzxc123-tech/swing-lab, lsyzxc123-tech/swing-lab-engine, lsyzxc123-tech/ai-securities-dashboard, lsyzxc123-tech/momentum-bot | 진행 중 | $10 | 수리 PR #107 → #108 → #109 승인, 3차 재점검 기준 고정 (12-06 까지) | 섀도 매매로 수익률을 검증 (낙폭이 SPY 의 2.5배를 넘으면 중지). 부서: 차트·실적·스윙·모멘텀 봇(멈춤, 논리 소속만 12-11) | 2026-11-29 |
| AI 신사업개발본부 | lsyzxc123-tech/ai-venture-studio | 격리 (등록만, 시험·검토 전) | | 읽기 검토 결과 확인 뒤 활성화 여부 결정 | 사업 기회를 발굴·평가하는 연구용 시스템 (수익화·출시 금지) | 2026-12-08 |
| AI 블로그 | lsyzxc123-tech/digital-living-notes | 진행 중 | | | | |
| 유튜브 | lsyzxc123-tech/price-tag-atlas, lsyzxc123-tech/price-tag-atlas-pipeline, lsyzxc123-tech/price-tag-atlas-site | 진행 중 | $70 (API 전용 상한, 영상당 $5, 오너 승인 12-15 · pipeline #71) | 12-09 뒤 첫 지표 판정 | 유튜브 채널 운영 부서. 첫 채널 = Price Tag Atlas (공공 통계로 생활 물가 해설, 자동 운영) | 2026-12-02 |
| 공고브리프 | lsyzxc123-tech/bid-brief | 종료 (12-08 사용자가 저장소 삭제, 이력 보존) | | 방문 집계 PR #4 승인 여부, 12-03 신청 중간 집계 | 나라장터 공고를 참가자격으로 걸러 아침 메일로 보내는 서비스 (지금은 베타 신청 페이지) | 2026-12-02 |
| Bybit 선물 봇 | 없음 | 아이디어 | | | | |
| 초단타 봇 | 없음 | 아이디어 | | | | |
| 주식 분석 AI | 없음 | 아이디어 | | | | |
| 12 자아 재판 | 없음 | 아이디어 | | | | |
| 모멘텀 봇 | lsyzxc123-tech/momentum-bot | 중단 (v1 탈락, v2 설계) · 12-11 증권사 산하(논리 소속, 권한·시크릿·스케줄 이전 X) | | v2 설계·합격 기준 승인 여부 정하기 | AI 가 종목을 고르고 규칙은 리스크 관리만 하는 봇 (v2 방향) | 2026-11-29 |
| OCI 무료 서버 확보 | lsyzxc123-tech/oci-auto-retry | 진행 중 | | 초안 PR #2·#3 검토 | 오사카 무료 ARM 서버를 자리가 날 때까지 자동으로 다시 시도해 확보 (OCI 비용 0원 목표) | 2026-11-29 |
