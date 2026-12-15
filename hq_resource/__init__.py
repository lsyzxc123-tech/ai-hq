"""전사 자원·사용량 관리 모의 (합성·격리 — 운영 연결 없음, 비용 $0, 유료 호출 없음).

구성: collect(수집 범위·수동 입력 검증) · server(서버 자원 기록 해석) · workload(중복·정형 코드 대체 후보) ·
planner(우선순위·예산 계층·소진 시 재배정) · sim(합성 시나리오). 설계 docs/RESOURCE_MANAGER_DESIGN.md.
"""
