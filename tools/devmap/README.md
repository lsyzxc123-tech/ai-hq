# tools/devmap — 코드 지도·인수인계 카드 생성기 (읽기 전용, 운영 연결 없음)

- `codemap.py`: 저장소의 `.py` 파일별 한 줄 지도(경로|문서 첫 줄|공개 함수·클래스|import 관계). 헤더에 기준 commit SHA·생성 시각·파싱 실패·누락 범위를 적고, 문서줄의 시크릿·수치 의심은 `[가림]` 처리한다. `--check <지도> [--ref origin/main]` 은 SHA 불일치·24시간 초과를 STALE(종료코드 1)로 낸다. 금액·% ·소수·큰 숫자·IP·OCID·시크릿 모양은 가린다(오탐은 안전한 쪽으로 허용, 시험 목록으로 고정).
- `statecard.py`: 기본 브랜치 HEAD·열린 PR head·draft·결정 기록 최근 줄(원문 인용)을 자동으로, 다음 작업·미해결 결함·HOLD 는 사람 입력 파일(`--notes`)로 받아 한 장으로 만든다. `--verify <카드>` 는 실행 직전 HEAD 재확인(불일치면 종료코드 1). 승인 원장(`ledger.jsonl`)의 열린 항목(QUEUED·BLOCKED)을 자동 인용하고, 사람 칸의 `ref`(결정 id·원장 task·`owner/repo#N`)를 원장·결정 기록·PR 상태와 대조해 어긋나면 `⚠` 로 경고한다(자동 수정 없음).
- 쓰지 않는 것: 저장소 쓰기, 예약·워크플로 연결, 비밀값, 유료 호출. 생성물(지도·카드)은 커밋하지 않는다. **지도·카드는 승인·권한의 근거가 아니다** (원본 = 코드·PR·결정 기록).
- 사용: `python -I tools/devmap/codemap.py <저장소경로> > /tmp/map.txt` / `python -I tools/devmap/statecard.py [--notes n.json] owner/repo ...` (`gh` 로그인 필요)
- 시험: `python -m unittest tests.test_devmap` (임시 저장소·가짜 gh, 네트워크 없음)
