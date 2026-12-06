# 미해결 문제

해결되면 줄을 지우지 말고 "해결" 칸에 PR을 적는다. 비공개 내용(수치·업무 내용)은 적지 않는다.

| 발견일 | 문제 | 영향 | 담당·상태 | 해결 |
|---|---|---|---|---|
| 2026-12-06 | `hq_core` 가 Windows 고정 볼륨이 아니면 DB 열기를 거부해서, Linux에서 시험 10개가 실패한다 | Linux·OCI 운영 불가 | Phase 1B-4 | [#99](https://github.com/lsyzxc123-tech/ai-hq/pull/99) 해결 (ext4·xfs 로컬 볼륨 허용, CI linux 251 PASS, 머지 191c04b) |
| 2026-12-06 | 시계 역행·급전진 때 lease 회수가 늦거나 이르게 될 수 있다 | 운영 전환 차단 조건 | Phase 1B-3 | [#99](https://github.com/lsyzxc123-tech/ai-hq/pull/99) 해결 (탐지·멈춤·승인된 재개, 독립 검증 2회, 머지 191c04b) |
| 2026-12-06 | 지시 큐 `처리 중` 상태에 소유자·임대 정보가 없다 | 예약 회차가 여럿이 되면 같은 지시를 두 번 처리할 수 있음 | 미배정 (Phase 2 큐로 옮길 때) | |
| 2026-12-06 | AI가 사용자 계정 권한으로 저장소에 쓰기 때문에, GitHub 기록만으로는 사람 승인과 AI 기록을 완전히 구분할 수 없다 | 승인 사칭 가능성 | 설계만 (AI 전용 계정 분리, 승인 필요) | |
| 2026-12-06 | `rules/development.md`·`CLAUDE.md` 가 "GPT·Claude"만 적고 있어, 이후 승인된 AI가 빠져 있다 | 헌장 변경과 문구 불일치 | #93 끝난 뒤 | |
| 2026-12-06 | `hq_core` 첫 DB 게시가 Windows rename 동작에 기대, Linux에선 이미 게시된 DB를 덮을 수 있다 | Linux 이식 시 자료 유실 | Claude | [#99](https://github.com/lsyzxc123-tech/ai-hq/pull/99) 해결 (머지 191c04b) |
| 2026-12-06 | 등록 안 된 워커 이름으로도 `claim` 이 된다 | 용량·상태·heartbeat 검사 우회 | Claude 제안 (#93 위) | [#99](https://github.com/lsyzxc123-tech/ai-hq/pull/99) 해결 (머지 191c04b) |
| 2026-12-06 | 부모 실패·취소 때 `retry_wait`·`blocked` 자손이 남는다 (지금 API로는 도달 경로 없음 → 방어 수정) | 고아 작업 | Claude 제안 (#93 위) | [#99](https://github.com/lsyzxc123-tech/ai-hq/pull/99) 해결 (머지 191c04b) |
| 2026-12-06 | 대시보드 게시가 비공개 장부 브랜치를 인증 없이 받아 못 읽고, 그 비용이 0원처럼 보였다 | 비용 과소 표시 | Claude | [#95](https://github.com/lsyzxc123-tech/ai-hq/pull/95)·[#98](https://github.com/lsyzxc123-tech/ai-hq/pull/98) 해결 (run 47650847442 경고 사라짐) |
| 2026-12-06 | 사이트 게시가 `bid-brief`·`momentum-bot` 을 못 받는다 (읽기 토큰 범위) | 두 부서 칸이 '모름' | 사용자: `HQ_READ_TOKEN` 저장소 2개 추가(A4 조건부 승인, 읽기만). momentum-bot 명부 공개→비공개 정정 [#105](https://github.com/lsyzxc123-tech/ai-hq/pull/105) | momentum-bot 추가 끝(사용자 12-06), bid-brief 는 저장소 없음 → 명부 보관 [#107](https://github.com/lsyzxc123-tech/ai-hq/pull/107). 다음 게시에서 확인 |
| 2026-12-06 | 증권사 대시보드: 12-02 이전 공개 게시본에 갱신용 실행 토큰이 암호화돼 실렸다 (지금 게시본엔 없음) | 옛 게시본을 저장한 사람이 비밀번호를 풀면 실행 요청 가능(유료 AI 회의 실행 → 비용) | 토큰 폐기·시크릿 삭제는 사용자 (A2 승인됨) | 코드 경로 제거 엔진 [#20](https://github.com/lsyzxc123-tech/ai-securities-engine/pull/20) `6ac7bfc` · 토큰 삭제 + ai-securities 시크릿 없음 확인(사용자 12-07 00:13 KST) → 해결 |
| 2026-12-06 | ai-hq에 PR 시험 워크플로가 없다. 시험은 직접 실행한 결과뿐이다 | 필수 CI NOT_RUN | Claude | [#107](https://github.com/lsyzxc123-tech/ai-hq/pull/107) 해결 (Linux+Windows) |
| 2026-12-06 | 증권사 `pr_level` 표시: 엔진 `level4_extra.txt` 규칙이 '재점검 동결' 머리말 아래로 묶여, 동결이 아닌 4단계 파일(CLAUDE.md 등)이 동결처럼 보인다. 판정(blocks)은 정상 | 판단 착오 가능 | 엔진 `.github/level4_extra.txt` 구분 머리말 추가 (4단계, 승인 필요) | |
| 2026-12-06 | 증권사 대시보드 `folders.js` 에 지운 `refreshNow` 참조가 남음 (버튼이 안 그려져 동작 영향 없음) | 없음 (정리 대상) | Claude, 다음 엔진 작업 때 | |
| 2026-12-06 | `hq_core` 는 DB 백업 복원·VM 스냅샷·복제를 스스로 알아채지 못한다 | 복원된 승인 재사용·중복 실행 가능 | 운영 전환 차단 조건 (복원 뒤 `halt_clock` 필수, 단일 호스트) — `docs/PHASE_1B_HANDOFF.md` | |
| 2026-12-06 | `hq_core` 일반 임대 만료(`recover`)는 재시도한다. 외부 부작용 작업의 결과 확인이 없다 | 외부 작업 중복 실행 | 운영 전환 차단 조건 (Phase 2 이후 멱등키·결과 확인) | |
| 2026-12-06 | Windows 는 부팅 ID 가 없어 짧은 재부팅을 늦게 관측하면 놓칠 수 있고, 절전 복귀 때마다 멈춘다 | 탐지 약함 / 가용성 | 운영 전환 전 실제 PC 확인 | |
| 2026-12-06 | Phase 2 통제는 같은 프로세스 안의 파이썬 코드다. Controller 를 띄우는 쪽이 검증 키를 넘기고, 같은 프로세스 호출자는 DB·키에 직접 손댈 수 있다 | 승인 사칭·우회 가능 (운영 시) | 운영 전환 차단 조건: 승인 키·통제 프로세스를 AI 실행 계정과 분리 (`docs/PHASE_2_CONTROL.md`) | |
| 2026-12-06 | Phase 2: DB 복원 시 사용된 nonce 도 되돌아가 옛 서명 재사용 가능, 감사 사슬은 같은 파일 쓰기 권한자가 통째로 다시 만들 수 있음 | 승인 재사용·감사 변조 | 운영 전환 차단 조건: 복원 절차(halt + 정책 버전 올림)·감사 머리 외부 보관 | |
| 2026-12-06 | Phase 2 독립 검증 2차·3차 결함 (감시 없는 연결의 시계 우회, 통제 전 작업 재실행, 요청자 사칭, 계열사의 본사 결정 뒤집기 등 14개) | 무단 실행·예산 우회 | Claude | [#109](https://github.com/lsyzxc123-tech/ai-hq/pull/109) 해결 (회귀 시험 Round2·Round3) |
| 2026-12-07 | 자율 루프 원장 줄에 서명이 없어 보관함 쓰기 권한자가 형식이 맞는 거짓 줄(거짓 verified·과거 시각·남의 회차 id)을 쓸 수 있다 | 거짓 완료·순서 조작 | A4 차단 조건 (원장을 hq_core 서명·감사로 옮기기 전엔 gate=auto 만 자동) | |
| 2026-12-07 | 자율 루프 `may_execute` 확인과 실제 부작용 사이 틈(TOCTOU). 그림자(A2)는 실행이 없어 영향 없음 | A3 에서 중복 실행 | A3 차단 조건: 실행 직전 원장 push(CAS) 성공을 부작용 조건으로 묶기 | |
| 2026-12-07 | 자율 루프: 바뀔 파일(paths)을 모르는 후보는 소유 파일 검사를 통과한다 | 다른 담당 파일 침범 | A3 전 Claude (실행 전 파일 목록 필수) | |
