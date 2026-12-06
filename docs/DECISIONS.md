# 기술 결정 기록

한 줄에 결정 하나. 근거는 PR 링크로 남긴다. 결정을 뒤집을 때는 줄을 지우지 말고, 새 줄을 추가하고 이전 줄에 "대체됨"을 적는다.

| 날짜 | 결정 | 근거 |
|---|---|---|
| 2026-12-06 | 실행 엔진은 Python 표준 라이브러리 + 로컬 SQLite(WAL, BEGIN IMMEDIATE, lease·세대 번호)로 만든다. 여러 서버가 한 DB 파일을 공유하지 않는다 | [#92](https://github.com/lsyzxc123-tech/ai-hq/pull/92) |
| 2026-12-06 | 조직 명부의 단일 원본은 `registry/units.yaml`이다. DB에는 복사하지 않는다 | [#14](https://github.com/lsyzxc123-tech/ai-hq/pull/14) |
| 2026-12-06 | 승인 확인은 표시용과 실행용을 나눈다. 실행용은 하나라도 확인 못 하면 막는다(fail-closed). 사람이 한 승인 줄만 인정한다 | [#94](https://github.com/lsyzxc123-tech/ai-hq/pull/94) |
| 2026-12-06 | 비용을 모르는 줄은 0원이 아니라 '모름'으로 따로 센다. 무료는 장부에 0이라고 적힌 줄뿐이다 | [#95](https://github.com/lsyzxc123-tech/ai-hq/pull/95) |
| 2026-12-06 | 공개 대시보드 사이트는 보기 전용이다. 실행·승인 토큰을 브라우저에 넘기지 않는다 | [#96](https://github.com/lsyzxc123-tech/ai-hq/pull/96) |
| 2026-12-06 | 공동 개발 문서는 새로 늘리지 않고 기존 파일을 재사용한다. 역할표는 `AGENTS.md`에 둔다 | [#97](https://github.com/lsyzxc123-tech/ai-hq/pull/97) |
| 2026-12-06 | 공통 인수인계는 `docs/HANDOFF.md` 한 장으로 항상 최신 유지, 단계 상세는 `PHASE_*_HANDOFF` | 이 PR |
| 2026-12-06 | 다른 AI가 소유한 PR의 결함은 그 브랜치에 직접 push 하지 않고, 그 브랜치를 base 로 한 Draft PR로 제안한다 | [#99](https://github.com/lsyzxc123-tech/ai-hq/pull/99) |
| 2026-12-06 | `hq_core` 는 등록된 워커만 작업을 가져간다. 옛 동작은 `allow_unregistered=True` 로 명시할 때만 (시험 전용) | [#99](https://github.com/lsyzxc123-tech/ai-hq/pull/99) 제안 |
| 2026-12-06 | 브라우저(공개 사이트)에 비밀번호·토큰을 저장하지 않는다. 같은 `*.github.io` 주소의 다른 사이트가 읽을 수 있다 | [#96](https://github.com/lsyzxc123-tech/ai-hq/pull/96), 엔진 [#19](https://github.com/lsyzxc123-tech/ai-securities-engine/pull/19) |
