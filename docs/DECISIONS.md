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
| 2026-12-06 | 개발·기술 운영은 Claude 로 일원화(사용자). #93 은 기록 보존, 통합은 #99(base main)에서 | [#106](https://github.com/lsyzxc123-tech/ai-hq/pull/106), [#99](https://github.com/lsyzxc123-tech/ai-hq/pull/99) |
| 2026-12-06 | 시계 이상 뒤 진행 중이던 작업은 자동 재시도하지 않고 `blocked`(승인 필요). 시계 안정만으로 재개하지 않고 `resume_clock` 으로 대조·승인 무효·큐 시간 재설정 | [#99](https://github.com/lsyzxc123-tech/ai-hq/pull/99) |
| 2026-12-06 | 시계 오차 허용: 한 번 2초, 누적은 10분 창마다 2초 또는 100 ppm. 창을 굴려 오래 켜 둬도 허용치가 커지지 않게 | [#99](https://github.com/lsyzxc123-tech/ai-hq/pull/99) |
| 2026-12-06 | Linux 큐 DB 는 ext4·xfs + 로컬 블록 장치 + rw + st_dev 일치만. 나머지(네트워크·tmpfs·overlay·FUSE·btrfs·loop·nbd·rbd)는 DB 생성 전 거부 | [#99](https://github.com/lsyzxc123-tech/ai-hq/pull/99) |
| 2026-12-06 | PR 시험은 공개 저장소 Actions(무료)에서 Linux+Windows 둘 다. Windows 칸이 hq_core 실환경 시험 | [#107](https://github.com/lsyzxc123-tech/ai-hq/pull/107) |
| 2026-12-06 | 개발과 검증 분리: 큰 코드 변경은 별도 에이전트가 적대 시험으로 검증하고, 찾은 결함은 회귀 시험으로 남긴다 | [#99](https://github.com/lsyzxc123-tech/ai-hq/pull/99) |
| 2026-12-06 | Phase 2 통제는 큐와 같은 SQLite 트랜잭션 안에서 판정(요청·실행 직전·임대 연장 3번). 서명은 HMAC + 1회용 nonce(서명자별) + 배치 id, 검증 키는 DB 밖 | [#109](https://github.com/lsyzxc123-tech/ai-hq/pull/109) |
| 2026-12-06 | 비용 모름·초과·임대 유실은 0원 처리하지 않고 계열사 신규 실행을 얼림. 본사 서명 정산으로만 풂 | [#109](https://github.com/lsyzxc123-tech/ai-hq/pull/109) |
| 2026-12-06 | 요청자도 자기 키로 서명. 계열사 승인자는 자기가 만들거나 권한 준 주체의 요청을 승인 못 함. 계열사는 본사 결정을 낮추기·끄기만 가능 | [#109](https://github.com/lsyzxc123-tech/ai-hq/pull/109) |
| 2026-12-06 | Phase 3 라우터: 모델 이름은 코드가 아니라 본사 서명 명부의 자료. 정형 코드로 되는 업무는 모델을 쓰지 않음. 고른 자원·버전·업무를 승인 digest 에 넣어 모델 바꿔치기 차단 | [#110](https://github.com/lsyzxc123-tech/ai-hq/pull/110) |
| 2026-12-06 | 자료 등급·위험 하한이 없으면 비밀·위험 3(fail closed). 돈 드는 경로는 그 달 본사 전체 한도 줄이 있어야 실행 | [#110](https://github.com/lsyzxc123-tech/ai-hq/pull/110) |
| 2026-12-06 | 자율 운영은 새 시스템 대신 기존 감지 스크립트 → 업무 후보(한 모양) → 결정론 점수 → 기존 예약 회차 처리로 만든다. AI 는 원인 조사·작성·독립 검증에만. 완료 = 검증 증거(V0~V2). 보고는 예외·하루 1번 다이제스트·승인 묶음만 | [AUTONOMY_LOOP](AUTONOMY_LOOP.md) |
| 2026-12-07 | 자율 루프 원장은 덧붙이기 전용 + 엄격함(심각도·gate·risk·비용 모름·되돌릴 수 없음·검증 수준) 단조 증가, 오류 한 줄이면 전체 멈춤(fail closed). gate(승인 종류)와 risk(피해 범위)는 따로, 검증 수준은 위험 기준 | [AUTONOMY_LOOP](AUTONOMY_LOOP.md) 13절 |
| 2026-12-07 | Phase 4 콘솔은 읽기 전용 한 트랜잭션 스냅샷 하나를 채팅·화면이 같이 쓴다. 키를 갖지 않고 승인 의도만 만들며, Router 가 서명을 다시 검사 | [#114](https://github.com/lsyzxc123-tech/ai-hq/pull/114) |
| 2026-12-07 | 호출 수 초과·미보고는 그 작업 비용을 ‘모름’으로 두고 동결. 그 작업 정산으로만 풀림(다른 작업 정산이 풀지 못함) | [#114](https://github.com/lsyzxc123-tech/ai-hq/pull/114) |
| 2026-12-07 | 유료 자원은 요청자가 서명에 allow_paid 를 넣어야 후보, 무료→유료 넘어감은 항상 사람 승인 | [#114](https://github.com/lsyzxc123-tech/ai-hq/pull/114) |
| 2026-12-07 | 대시보드 디자인 시스템 v1: 어두운 바탕·파랑 강조 하나·상태색은 상태에만·장식 움직임 없음. 카드마다 출처·자료 시각·실제/합성/추정 표시, 모름을 0·정상으로 그리지 않음. 계열사 공용 | [DESIGN_SYSTEM](DESIGN_SYSTEM.md) |
| 2026-12-07 | Phase 5 연결은 명부 계획을 HQ 서명 한 번으로 적용하고(계획 시점 digest 확인), 격리 해제는 별도 reconnect 만. 부서 간 작업 의존은 금지(격리가 남의 작업을 지우지 않게) | [#116](https://github.com/lsyzxc123-tech/ai-hq/pull/116) |
| 2026-12-07 | A2 기준선 동안 측정 대상 파일은 Phase 개발에서 안 바꾼다. 단계 자료는 build.py 대신 publish.py 가 registry/stages.json 을 직접 읽음 | [#116](https://github.com/lsyzxc123-tech/ai-hq/pull/116) |
| 2026-12-07 | 장애 귀책은 실행 기록으로만 판단(실패 글·AI 주장 안 봄). 증명 못 하면 UNKNOWN 으로 자원 쪽 보류, 부서 격리는 UNIT 만. HALF-OPEN 시험은 회로를 연 부서가 한 번 양보 | [#118](https://github.com/lsyzxc123-tech/ai-hq/pull/118) |
| 2026-12-07 | Phase 6 장부 기간은 Hub 예산 월(UTC 달력 월)과 같게, 금액은 Hub 비용 단위 정수, 모름은 null. 정정은 대체만(삭제 없음) | Phase 6 PR |
| 2026-12-07 | 트랙 분리: 기반 구축(Phase 0~8·A1~A4) / 사업 성장(Phase 9~14, 향후 계획만, 실제 매출·순이익·현금 흐름으로 평가, KPI 는 자료 확보 뒤). Phase 6 장부는 v2(kind·cash_at·currency)로 확장 예정, 지금은 만들지 않음 | 사용자 장기 경영 방향 |
| 2026-12-07 | 청구서: Hub 가 정산하는 분류는 근거로만, Hub 밖 독립 비용은 합계에. 내부 기간 UTC 유지, KST 보고 시 기간 기준 명시 | 사용자 Phase 5·6 검토 |
| 2026-12-07 | 관문 증거는 stages.json 에 기록(수준 합성/실제/승인·결과·커밋·환경·방법·근거·검증자·재검증). 합성 PASS 로는 관문을 못 닫고 NOT_RUN 은 PASS 아님. 운영 전환은 C1 합성 → C2 실제 호스트 격리 → C3 제한 시범 → C4 전환, 단계마다 승인 | Phase 8 PR |
| 2026-12-07 | 개선 평가는 사전 등록(부서·기간 고정, 기간 안 모든 결과)만 교훈 근거. 품질·위험·비용 함께 판정. 실행 결과 90일 보존. Hub 실행기는 부서 간 차례 분배(작업 보존) | Phase 8 PR |
| 2026-12-07 | 관문은 시점(진입·최초 실행·종료·기능 활성화)과 수준(합성·실제·서명)을 따로 요구. C2 진입은 합성+계획+호스트 승인, 실제 증거는 최초 실행·종료 전. 기능 활성화마다 서명 승인 관문(C4 승인과 별개). 자동 격리는 귀책 증거 검증 전 제한 범위. 실제 PASS 는 보관함 결과 파일 지문·환경 지문 확인 | 사용자 Phase 8 독립 검토 |
| 2026-12-07 | 실제 증거는 관문 전용 점검 종류로만(suite 는 합성 회귀 관문만). 최초 실행 전은 정적 점검만. 증거 신뢰 = 생성 도구 지문·검사 범위·환경 지문. 사용자 승인 서명은 사용자만 가진 Ed25519 키(HMAC 감사 서명은 승인 증명 아님). 호스트는 OCI A1 오사카 우선, PC 사전 시험은 OCI 를 대신하지 않음 | 사용자 #123 독립 검토 |
| 2026-12-07 | 서명 승인은 대상·환경·버전(정의 지문)·만료(최대 90일)에 묶고, 지문 고정값 없으면 전부 불인정. 실제 증거는 환경을 섞지 않고 단계 승인 환경의 것만 셈. C2 호스트는 운영과 완전 분리 | 사용자 #124 독립 검토 |
| 2026-12-09 | 수익 창출 금지 기간: 2027-11-25 까지 수익화·유료 판매/서비스·광고·결제 수취·실매매·타인 명의 우회·승인 없는 상업 활동 금지. 평가는 매출 대신 안정성·기능·개입 시간·자동화·품질·수요 근거·수익화 준비도·비용·보안. 날짜 뒤에도 법적 요건 확인·명시 승인 뒤에만. 사업 성장 Phase 9·10·12 이름 변경 | 사용자 12-09 22:23 KST · `rules/approval.md` |
| 2026-12-10 | PTA 청중축 실험 A안 승인: 롱폼 exp008 판정 보고에 청중축 열만 추가. 쇼츠 교대 배정·수집 코드 변경 보류. 기존 동결·배정·판정 기준 유지, 사후 분석은 탐색적(인과·우위 확정 금지) | 승인(사용자 12-09 22:37Z, 원문 cmsg_011KNf4YMzqt3h8gs45bJ8CPTvoudAbbDnxypgNhUexVsC §1) |
| 2026-12-10 | 블로그 비공개 저장소 조건부 승인: 생성·비민감 코드/문서 버전 관리·백업·본사 기본 정보 등록만. 첫 커밋 전 비밀 검사. 읽기 토큰·권한·자동 실행·운영 연결은 별도 승인, 외부 게시·수익화 제외 | 조건부 승인(원문 cmsg_011KNf4YMzqt3h8gs45bJ8CPTvoudAbbDnxypgNhUexVsC §2) |
| 2026-12-10 | A4 D2 조건부 승인: 승인 기록 assurance 필드와 표시만. 상태 UNKNOWN·UNSIGNED·SIGNED_UNVERIFIED·VERIFIED·INVALID 중 입증 가능한 것만 사용, 과거 기록 근거 없는 UNSIGNED 소급 금지, 기존 승인·실행 동작 불변, 하위 호환·롤백 검증 | 조건부 승인(원문 cmsg_011KNf4YMzqt3h8gs45bJ8CPTvoudAbbDnxypgNhUexVsC §3) |
| 2026-12-10 | A4 D3 재심사 대기: D2 구현·검증 뒤 별도 승인 요청. 설계 검토만 가능(구현 아님). S4 우회 차단 전까지 A4 P0 PARTIAL, 키 등록·강제 모드·운영 적용 금지 | 보류(원문 cmsg_011KNf4YMzqt3h8gs45bJ8CPTvoudAbbDnxypgNhUexVsC §4) |
| 2026-12-10 | inbox #10 조건부 머지 승인: 야간 실제 결과 반영(계획과 실제 구분·변경 이유·미완료·차단 사유), 다른 세션 독립 검토 1회 뒤 머지 | 조건부 승인(원문 cmsg_011KNf4YMzqt3h8gs45bJ8CPTvoudAbbDnxypgNhUexVsC §5) |
| 2026-12-10 | 재무 원장: 12-05~09 누락은 UNKNOWN 인정, 근거 없는 소급 복구 금지, 수집 장애 여부 NOT_RUN 유지. 신뢰할 원본 증거가 생길 때만 출처 명시 복구 검토. 지시·승인 기록은 AI 수동 호출에 의존하지 않는 결정론적 경로로 설계 | 승인(원문 cmsg_011KNf4YMzqt3h8gs45bJ8CPTvoudAbbDnxypgNhUexVsC §6) |
