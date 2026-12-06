# 공통 인수인계 (모든 AI)

Claude·ChatGPT(Codex)·이후 승인된 AI가 **지금 상태에서 바로 이어받기** 위한 한 장. 단계별 상세는 `docs/PHASE_*_HANDOFF.md`, 규칙 입구는 [AGENTS.md](../AGENTS.md).
이 문서의 SHA·PR 상태는 적은 시각 기준이다. 이어받는 AI는 먼저 `git log origin/main -1` 과 열린 PR 목록으로 다시 확인한다.

- 마지막 갱신: 2026-12-06 23:10 KST (Claude). 기준 main: 이 문서를 넣은 PR 의 머지 커밋 (`git log origin/main -1`).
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
1. **#99 머지 (Phase 1B 코드 main 반영)**: 사용자 **별도 승인** 필요. 머지는 합성 실행기 코드만 main 에 넣는 것이고, 실제 업무 연결·예약·OCI 배포(=운영 활성화)는 또 별도 승인. 운영 전환 차단 조건은 `docs/PHASE_1B_HANDOFF.md`(#99).
2. **#93 닫기**: #99 머지 뒤 '#99 에 포함'으로 닫음(브랜치는 지우지 않음).
3. (끝) 독립 검증 2회·PR 시험 CI(#107) 완료.
4. **Phase 2 범위**: 정책 인터페이스(권한·승인·예산 판정)를 합성 데이터로 — 아래 5.
5. **Phase 2 설계 착수**: 보안·승인·예산 통제. 근거는 Claude 프로젝트 파일 `design/AI_계정분리_설계`(저장소 밖이라 다른 AI는 사용자에게 받는다. 요지: GitHub App + 사용자 직접 승인) — **설계·검증까지만**, 앱 생성·권한 확대는 미승인.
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
  current_phase: 1B 구현·검증 완료, #99 머지 승인 대기 / P0 보안 완료
  objective: 중앙 실행 엔진 1B 완료 후 Phase 2 통제 설계
  owner: Claude (#93 인수·#99·문서). Codex 참여 중단 (12-06)
  base_commit: fae2b2f (#107)
  current_commit: 78dcedf (#99 head)
  working_branch: claude/project-thread-1ao9fz-p1b-fixes (#99, base main. #93 브랜치 921877e 는 보존)
  pull_request: "#99 (통합), #93 (기록용)"
  owned_files: 위 3절 표
  completed_tasks: [Phase 0, 1A, 1B-1~1B-4 (#99, 미머지), P0 #94 #95 #96 #98, 공통 문서 #97, 헌장 inbox #3, PR 시험 CI #107]
  remaining_tasks: 위 4절
  tests_passed: "#99 CI linux 251 PASS (ext4, 실제) · windows 251 PASS (고정 볼륨, 실제) · 합성 데모 42 · 시계 시험 30 · 볼륨 시험 10 · 독립 검증 적대 시험 44 (찾은 결함 8개 수정)"
  tests_failed: []
  tests_not_run: [OCI 실제 인스턴스, 실제 절전·재부팅, 여러 프로세스 동시 시계 이상, 사용자 PC Windows, 실사이트 로그인(프록시가 github.io 막음)]
  known_issues: docs/KNOWN_ISSUES.md
  pending_approvals: [#99 머지 (1B 코드 main 반영), 운영 활성화(별도), 엔진 level4_extra.txt 라벨 머리말(4단계), 명부 밖 토큰 ai-securities-dashboard 폐기]
  user_actions: [옛 갱신 토큰 Revoke·DASHBOARD_TRIGGER_TOKEN 삭제 (A2 승인됨)]  # HQ_READ_TOKEN 에 momentum-bot 추가 끝(12-06), bid-brief 는 저장소 없음 → 명부 보관(#107)
  next_action: 사용자 #99 머지 승인 → 머지 → #93 닫기 → Phase 2 정책 인터페이스 설계
  resume_conditions: 최신 main·#93 HEAD 를 다시 읽고 3절 소유 표를 지킬 것
```
