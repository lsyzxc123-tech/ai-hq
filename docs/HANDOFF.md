# 공통 인수인계 (모든 AI)

Claude·ChatGPT(Codex)·이후 승인된 AI가 **지금 상태에서 바로 이어받기** 위한 한 장. 단계별 상세는 `docs/PHASE_*_HANDOFF.md`, 규칙 입구는 [AGENTS.md](../AGENTS.md).
이 문서의 SHA·PR 상태는 적은 시각 기준이다. 이어받는 AI는 먼저 `git log origin/main -1` 과 열린 PR 목록으로 다시 확인한다.

- ⚠️ **낡음 주의 (12-18 점검)**: 아래 상태표는 12-07 기준이다. 그 뒤 머지된 것(예: 1B 통합 #99 는 12-06 머지됨)이 반영되지 않았다. 지금 상태는 [roadmap.md](../roadmap.md) AI 본사 칸과 [ARCHITECTURE.md](ARCHITECTURE.md) 를 먼저 본다.
- 마지막 갱신: 2026-12-07 02:30 KST (Claude). 기준 main: 이 문서를 넣은 PR 의 머지 커밋 (`git log origin/main -1`).
- **담당 (12-06 22:33 KST 사용자 지시)**: 개발·기술 운영은 Claude 로 일원화. Codex 담당 #93 을 Claude 가 인수. ChatGPT 는 자문·설계 검토·보고서 분석만. 다른 AI 신규 개발 참여는 별도 지시 전까지 중단.

## 1. 목표
AI Enterprise OS: 본사가 여러 AI·계열사를 한 곳에서 목표 중심으로 운영한다. 사용자는 목표·예산·권한·위험 범위를 정하고, AI는 방법·순서·검증을 스스로 정한다. 단계(Phase 0~8)와 완료 기준은 [HQ_DEVELOPMENT_ROADMAP](HQ_DEVELOPMENT_ROADMAP.md), 진행률은 [roadmap.md](../roadmap.md) 'AI 본사' 8단계.

## 2. 지금 상태 (2026-12-06)
| Phase | 상태 | 근거 |
|---|---|---|
| 0 공동 개발 체계 | 완료 | #90, inbox #2 |
| 1A 합성 실행기 | 완료 (Windows 전용) | #91·#92 |
| 1B 워커·의존성·승인 재개·예산·시계·실행 환경 | **1B-1~1B-4 구현·검증 완료, 머지·운영 활성화 승인 대기**. 통합 PR #99 (base main, head `78dcedf`): #93(`921877e`, Codex 기록 보존) + 결함 수정 + 1B-3 시계 이상 방어 + 1B-4 Linux 볼륨. 독립 검증 2회(결함 8개 수정), CI Linux·Windows 각 251개 PASS | #99 (#93 은 기록용 Draft) |
| P0 보안(본사 밖 코드) | 완료 | #94 승인 fail-closed · #95 비용 모름 · #96 사이트 보기 전용 · #98 장부 받기 인증 |
| 공통 문서 | 완료 | #97 AGENTS·DECISIONS·KNOWN_ISSUES, #100 이 문서 |
| 목표 중심 자율 운영 | 완료 (사용자 12-06 '전부 승인') | 헌장 13장 inbox #4 · 승인 규칙 #102 · 보고 형식 #101·#103 · 계열사 CLAUDE.md 9곳·엔진 머리말 4곳 머지 |
| PR 시험 CI | 완료: PR·main 마다 Linux+Windows 전체 시험 + 합성 데모 (무료) | #107 `fae2b2f` |
| 증권사 대시보드 | 완료: 비밀번호 기억 제거 엔진 #19 `35773a5`, 갱신 버튼·토큰 경로 제거 + 게시 전 토큰 칸 검사 엔진 #20 `6ac7bfc`, 엔진 머리말 #21 `8c391ef` (사용자 A1 승인, 12-06). 게시 run 47655332161 성공 확인. 옛 토큰 폐기는 **사용자** | 아래 4절 |
| 헌장 멀티 AI 문구 | 완료 | inbox #3 (`5b10075`) |
| 2 이후 | 시작 전 | 1B 완료·승인 뒤 |
| 2 합성 통제 · 3 모델 라우터 | 머지 (합성, 운영 연결 없음) | #109 `a89d673` · #110 `e4a3d9c` |
| 4 통합 콘솔·대시보드 | 합성 구현 + 독립 검증 2회 + 디자인 시스템 v1, PR 진행 | [#114](https://github.com/lsyzxc123-tech/ai-hq/pull/114), `docs/PHASE_4_CONSOLE.md`, `docs/DESIGN_SYSTEM.md` |
| 자율 운영 루프 | A1 합성·독립 검증 3회 끝. **A2 그림자 기준선 1~3차 FAIL, 12-28 3차 조기 종료·고정 해제** (4차는 새 사전 등록 + 사용자 승인 뒤에만, A3 보류. 그림자 단계 `discover.py shadow` 는 기록만 계속, 실행 없음) | docs/AUTONOMY_LOOP.md 13절, `hq_core/agenda.py`, `dashboard/discover.py`, `tests/test_agenda.py` |

### 보안 조치 (사용자가 직접, 12-06 확인)
- 예전 승인 토큰 폐기, `HQ_DECISION_TOKEN` 시크릿 삭제, 대시보드 비밀번호 교체.
- `hq-decision.yml`·`hq-order.yml` 워크플로는 꺼 둠(`disabled_manually`). **다시 켜지 않는다** (사용자 미승인).
- 사이트는 보기 전용. 승인·지시는 Claude 채팅으로만.

## 3. 파일 소유 (다른 AI는 수정 금지)
| 소유 | 파일 | 기간 |
|---|---|---|
| Claude (#93 인수 + #99) | `hq_core/*`, `CLAUDE.md`, `rules/development.md`, `docs/HQ_DEVELOPMENT_ROADMAP.md`, `docs/PHASE_1B_*`, `tests/test_hq_tasks.py`, `tests/test_hq_workers.py`, `tests/test_hq_p1b_fixes.py` | #93 머지·닫힘까지. 고치는 곳은 #99 브랜치만 (`phase-1b/isolated-development` 는 Codex 성과 보존용, 덮어쓰기·강제 push 금지) |
| 공용 | `AGENTS.md`, 이 문서, `docs/DECISIONS.md`, `docs/KNOWN_ISSUES.md`, `roadmap.md` | 덧붙이기 위주, 지난 줄 지우지 않음 |

## 4. 다음 작업 (위에서부터)
1. (끝) #99 머지 `191c04b` (12-06, 사용자 조건부 승인 조건 재확인 뒤), #93 기록 보존 후 닫음.
2. (끝) Phase 2 합성 통제 구현 + 독립 검증 3회 + CI Linux·Windows PASS — [#109](https://github.com/lsyzxc123-tech/ai-hq/pull/109), 설계·차단 조건 `docs/PHASE_2_CONTROL.md`.
3. (끝) #109 머지 `a89d673` (사용자 승인, 12-06).
4. (끝) Phase 3 모델 라우터 합성 — [#110](https://github.com/lsyzxc123-tech/ai-hq/pull/110) 머지 `e4a3d9c`, 설계 `docs/PHASE_3_ROUTER.md`. 다음 = Phase 4 설계. 실제 모델 호출·유료 API·비용은 미승인.
4-1. **자율 운영 루프** ([AUTONOMY_LOOP](AUTONOMY_LOOP.md)): A1 합성 끝(독립 검증 3회). **A2 그림자 기준선 1~3차 FAIL(12-28 3차 조기 종료, 고정 해제, 4차 자동 재개 없음)** — 기준·라벨 절차 [AUTONOMY_A2_BASELINE](AUTONOMY_A2_BASELINE.md). 회차마다 보관함 `agenda.jsonl`(감지 줄만)·`agenda_shadow.jsonl`. 36회차·12일 뒤 `agenda.judge`. A3 전환은 별도 승인, 차단 조건 = TOCTOU(원장 push 를 부작용 조건으로)·원장 서명(A4).
4-2. **Phase 4** ([PHASE_4_CONSOLE](PHASE_4_CONSOLE.md)): 콘솔·실행기 결합·호출 한도·무료→유료 통제·대시보드 디자인 시스템 v1 — [#114](https://github.com/lsyzxc123-tech/ai-hq/pull/114). 다음 = 콘솔 화면 토큰 맞추기, Phase 5 연결 인터페이스. 실제 인증·호스팅·모델 연결은 미승인.
4-3. **Phase 5** ([PHASE_5_CONNECT](PHASE_5_CONNECT.md)): 명부 기반 연결(Hub)·보고 계약 hq.report.v1·격리·해제 — [#116](https://github.com/lsyzxc123-tech/ai-hq/pull/116). 다음 = Phase 6 통합 재무·사업 관리(합성). 실제 계열사 연결은 G-P5-REAL(승인), 공용 자원 장애 책임은 G-P5-BLAME. **A2 기준선 동안 dashboard/build.py·discover.py·alerts.py·runs.py·usage.py·expiry.py·status.py·scorecard.py·registry.py·hq_core/agenda.py 는 건드리지 않음** (바꿔야 하면 기준선 영향 먼저 평가, 보안 수정은 예외).
4-4. **G-P5-BLAME** 귀책 분류 합성 [#118](https://github.com/lsyzxc123-tech/ai-hq/pull/118) 머지 `eb8cb95` (PHASE_5_CONNECT 7절). 운영 차단 조건은 유지.
4-5. **Phase 6** ([PHASE_6_FINANCE](PHASE_6_FINANCE.md)): 장부 계약·집계·정정·대조·사업 요약 (합성). 관문 G-P6-SIGN·G-P6-REAL.
4-6. **트랙 분리** [#120](https://github.com/lsyzxc123-tech/ai-hq/pull/120): 기반 구축(Phase 0~8·A1~A4) / 사업 성장(Phase 9~14, 향후 계획만 — registry/stages.json track growth). KPI 는 실제 자료 뒤.
4-7. **Phase 7** ([PHASE_7_MEMORY](PHASE_7_MEMORY.md)): 근거 있는 교훈만·비밀값 제외·지시문 거부·정정·개선 효과 재현 (합성). 관문 G-P7-STORE·G-P7-APPLY.
4-8. **Phase 8** ([PHASE_8_VERIFY](PHASE_8_VERIFY.md)): 관문 증거(stages.json)·판정기 `dashboard/gates.py`·검증 8개 합성 시험(tests/test_hq_phase8.py)·Phase 7 후속·운영 전환 C1~C4. 새 관문 G-P8-INTEGRITY·G-P8-LEAK·G-P8-ALERT. 실제 운영 전환은 단계마다 승인.
   - 12-07 검토 반영(8절): 관문 시점 분리(entry·first_run·exit + 기능 활성화 A3·A4·REAL·LESSON·ISOLATION), 실제 PASS = 결과 파일 지문·환경 지문·검증 항목 전체, FAIL 대체 이력, 승인 = cmsg/서명. 자동 격리 limited. C1 완료. **C2 진입은 사용자 호스트 승인만 남음** — 절차 docs/C2_HOST_RUNBOOK.md, 도구 tools/c2_host.py. 다음 개발: C3 진입 관문 합성(G-P5-BACKOFF 미구현, G-P6-SIGN), 운영 DB 서명 승인 확인(SIGNED_CHECK).
   - #123 검토 반영(9절): 관문별 전용 점검 종류(accepts·require, suite 는 G-C2-SUITE 만), C2 도구 keys·restore·soak·reboot·precall·leak, 증거 = 생성 도구 지문·검사 범위·환경 지문, 서명 승인 = 사용자 Ed25519 키(tools/approve.py, registry/approver.pub 아직 없음), G-P5-BACKOFF 합성. G-P2-RESTORE·MIGRATE·P4-SINGLE 은 C3 진입으로(도구 없음). 남은 것: 사용자 호스트 결정(OCI A1 오사카 우선)·C2 승인·공개 키 등록.
   - #124 검토 반영(10절): 서명 v2(대상·scope 환경·version 정의 지문·until 최대 90일), HQ_APPROVER_FP 없으면 불인정, 단계 승인 env·증거 환경 혼합 금지, preflight separation.
5. Phase 2 운영 차단 조건(승인 키 분리 등)은 계정·권한이 걸려 승인 대상 — 설계만.
6. **증권사 대시보드 실행 토큰**: 코드 경로 제거 끝(엔진 #20 `6ac7bfc`, 게시 전 토큰 칸 검사 포함). 남은 위험 = 12-02 이전 게시본의 옛 갱신 토큰이 아직 유효할 수 있음 → 폐기 승인됨(A2), **사용자가 직접** GitHub 토큰 Revoke + `ai-securities`(·엔진) 시크릿 `DASHBOARD_TRIGGER_TOKEN` 삭제. 어디서도 안 쓰여 영향 없음.
7. **사이트 게시 읽기 범위 (A4)**: `HQ_READ_TOKEN` 에 `momentum-bot` 추가 끝(사용자, 12-06). `bid-brief` 는 계정에 저장소가 없어 명부에서 보관 처리(#107). 다음 게시에서 momentum-bot 칸이 '모름'에서 바뀌는지 확인.
8. **증권사 #126 동결 검증 (A5)**: CLAUDE.md 는 동결 경로(`freeze_path`) 밖, 4단계 경로. 판정 blocks 없음. `pr_level` 표시에서 엔진 `level4_extra.txt` 규칙이 '재점검 동결' 머리말 아래로 묶여 보이는 라벨 버그 → 엔진 `.github/level4_extra.txt` 에 구분 머리말 추가 제안(4단계 파일, 승인 필요). #126 은 유지(되돌리면 고친 고정 순서 규칙이 되살아남).

## 5. 승인 대기 / 미승인 (하지 않는 것)
- #93 머지·운영 활성화, GitHub App·AI 계정 실제 생성, 권한 확대, 비용 발생, 승인 워크플로 재활성화 → 전부 **미승인**.
- 헌장·정책·계열사 규칙 변경은 승인 요청으로만.

## 6. 시험 재현
```sh
python -m unittest discover -s tests          # Linux 에서는 hq_core 시험이 BLOCKED (Windows 볼륨 전용)
python -m hq_core.synthetic                   # Windows 에서 42 출력
```
Linux: 1B-4 뒤 우회 없이 지원 환경(ext4·xfs 로컬 볼륨)에서 실행된다. CI `linux` 칸(ubuntu, ext4)과 `windows` 칸이 지원 환경 시험이다. OCI 실제 인스턴스·실제 절전/재부팅·여러 프로세스의 동시 시계 이상은 NOT_RUN.

```yaml
handoff:
  current_phase: Phase 8 합성 범위 전체 검증 / Phase 7 #121
  objective: Phase 8 합성 범위 전체 검증 (운영 전환은 승인 대상, A2 고정 파일 보호)
  owner: Claude (#93 인수·#99·문서). Codex 참여 중단 (12-06)
  base_commit: fae2b2f (#107)
  current_commit: "Phase 7 PR head"
  working_branch: claude/project-thread-1ao9fz-phase7 (#93 브랜치 921877e 보존)
  pull_request: "Phase 7 PR"
  owned_files: 위 3절 표
  completed_tasks: [Phase 0, 1A, 1B-1~1B-4 (#99 머지 191c04b), Phase 2 합성 통제 (#109 머지 a89d673), Phase 3 라우터 합성 (#110), P0 #94 #95 #96 #98, 공통 문서 #97, 헌장 inbox #3, PR 시험 CI #107]
  remaining_tasks: 위 4절
  tests_passed: "#119 Phase 6 CI PASS · 독립 검증 2회 결함 8·10개 | #118 귀책 분류 CI PASS · 독립 검증 2회 결함 3·4개 | #116 로컬 전체 OK · 독립 검증 2회 (결함 7·5개 수정, 1개 관문 G-P5-BLAME) | #114 로컬 460 OK · 독립 검증 적대 시험 14·15개 (결함 5·4개 수정) · 대시보드 PC 1440·폰 390 렌더 콘솔 오류 0 | #110 로컬 360 OK · 모의 실행 python -m hq_core.router · 독립 검증 적대 시험 48·23개 (결함 14개 수정) | #109 로컬 315 OK · CI linux·windows PASS · 독립 검증 2·3차 적대 시험 51·42개 (결함 수정 뒤 보안 시험 전부 통과) | #99 CI linux 251 PASS (ext4, 실제) · windows 251 PASS (고정 볼륨, 실제) · 합성 데모 42 · 시계 시험 30 · 볼륨 시험 10 · 독립 검증 적대 시험 44 (찾은 결함 8개 수정)"
  tests_failed: []
  tests_not_run: [OCI 실제 인스턴스, 실제 절전·재부팅, 여러 프로세스 동시 시계 이상, 사용자 PC Windows, 실사이트 로그인(프록시가 github.io 막음)]
  known_issues: docs/KNOWN_ISSUES.md
  pending_approvals: [운영 활성화(별도), 엔진 level4_extra.txt 라벨 머리말(4단계), 명부 밖 토큰 ai-securities-dashboard 폐기]
  user_actions: []  # A2 끝: 토큰 삭제 + ai-securities 시크릿 없음 확인 (12-07 00:13 KST)  # HQ_READ_TOKEN 에 momentum-bot 추가 끝(12-06), bid-brief 는 저장소 없음 → 명부 보관(#107)
  next_action: "#114 CI 확인·머지 → 콘솔 render_page 디자인 토큰 → Phase 5 연결 인터페이스"
  resume_conditions: 최신 main·#93 HEAD 를 다시 읽고 3절 소유 표를 지킬 것
```
