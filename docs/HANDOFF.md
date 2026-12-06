# 공통 인수인계 (모든 AI)

Claude·ChatGPT(Codex)·이후 승인된 AI가 **지금 상태에서 바로 이어받기** 위한 한 장. 단계별 상세는 `docs/PHASE_*_HANDOFF.md`, 규칙 입구는 [AGENTS.md](../AGENTS.md).
이 문서의 SHA·PR 상태는 적은 시각 기준이다. 이어받는 AI는 먼저 `git log origin/main -1` 과 열린 PR 목록으로 다시 확인한다.

- 마지막 갱신: 2026-12-06 22:50 KST (Claude). 기준 main: 이 문서를 넣은 PR 의 머지 커밋 (`git log origin/main -1`).
- **담당 (12-06 22:33 KST 사용자 지시)**: 개발·기술 운영은 Claude 로 일원화. Codex 담당 #93 을 Claude 가 인수. ChatGPT 는 자문·설계 검토·보고서 분석만. 다른 AI 신규 개발 참여는 별도 지시 전까지 중단.

## 1. 목표
AI Enterprise OS: 본사가 여러 AI·계열사를 한 곳에서 목표 중심으로 운영한다. 사용자는 목표·예산·권한·위험 범위를 정하고, AI는 방법·순서·검증을 스스로 정한다. 단계(Phase 0~8)와 완료 기준은 [HQ_DEVELOPMENT_ROADMAP](HQ_DEVELOPMENT_ROADMAP.md), 진행률은 [roadmap.md](../roadmap.md) 'AI 본사' 8단계.

## 2. 지금 상태 (2026-12-06)
| Phase | 상태 | 근거 |
|---|---|---|
| 0 공동 개발 체계 | 완료 | #90, inbox #2 |
| 1A 합성 실행기 | 완료 (Windows 전용) | #91·#92 |
| 1B 워커·의존성·승인 재개·예산 | **Claude 인수 (12-06)**. Codex 마지막 커밋 `921877e`(08:08 UTC) 그대로 보존, 그 브랜치엔 push 안 함. 1B-1·1B-2 끝, 1B-3·1B-4 남음 | #93 (`phase-1b/isolated-development`) |
| 1B 이어서 개발 | Claude 작업 브랜치 = #99 (`claude/project-thread-1ao9fz-p1b-fixes`, base 위 브랜치) 에 계속 쌓음 | #99 |
| P0 보안(본사 밖 코드) | 완료 | #94 승인 fail-closed · #95 비용 모름 · #96 사이트 보기 전용 · #98 장부 받기 인증 |
| 공통 문서 | 완료 | #97 AGENTS·DECISIONS·KNOWN_ISSUES, #100 이 문서 |
| 목표 중심 자율 운영 | 완료 (사용자 12-06 '전부 승인') | 헌장 13장 inbox #4 · 승인 규칙 #102 · 보고 형식 #101·#103 · 계열사 CLAUDE.md 9곳·엔진 머리말 4곳 머지 |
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
1. **1B 마무리 (Claude, #99 브랜치)**: 1B-3(시계 이상 탐지·획득 중단·대조·재개) → 1B-4(Linux 로컬 파일시스템 판정 fail-closed). 지금 Linux 시험 186개 중 20개가 Windows 전용 경로 검사로 막힘(1B-4 대상).
2. **독립 검증**: 작성자와 다른 검토(ChatGPT 설계 검토 + 새 Claude 세션 재실행). Windows 실환경 시험은 사용자 PC 필요, 못 하면 NOT_RUN.
3. **#93 머지·운영 활성화**: 사용자 **별도 승인** 필요. 승인 전에 머지하지 않는다.
4. **ai-hq PR 시험 워크플로**: 공개 저장소라 무료. `python -m unittest discover -s tests` 를 PR 마다 (KNOWN_ISSUES).
5. **Phase 2 설계 착수**: 보안·승인·예산 통제. 근거는 Claude 프로젝트 파일 `design/AI_계정분리_설계`(저장소 밖이라 다른 AI는 사용자에게 받는다. 요지: GitHub App + 사용자 직접 승인) — **설계·검증까지만**, 앱 생성·권한 확대는 미승인.
6. **증권사 대시보드 실행 토큰**: 코드 경로 제거 끝(엔진 #20 `6ac7bfc`, 게시 전 토큰 칸 검사 포함). 남은 위험 = 12-02 이전 게시본의 옛 갱신 토큰이 아직 유효할 수 있음 → 폐기 승인됨(A2), **사용자가 직접** GitHub 토큰 Revoke + `ai-securities`(·엔진) 시크릿 `DASHBOARD_TRIGGER_TOKEN` 삭제. 어디서도 안 쓰여 영향 없음.
7. **사이트 게시 읽기 범위 (A4 조건부 승인)**: 사용자가 기존 `HQ_READ_TOKEN`(fine-grained)의 Repository access 에 `momentum-bot`·`bid-brief` 만 추가. 권한 종류는 그대로(Contents·Metadata 읽기). 그 외 확대 금지. 추가 뒤 다음 게시에서 두 칸이 '모름'에서 바뀌는지 확인.
8. **증권사 #126 동결 검증 (A5)**: CLAUDE.md 는 동결 경로(`freeze_path`) 밖, 4단계 경로. 판정 blocks 없음. `pr_level` 표시에서 엔진 `level4_extra.txt` 규칙이 '재점검 동결' 머리말 아래로 묶여 보이는 라벨 버그 → 엔진 `.github/level4_extra.txt` 에 구분 머리말 추가 제안(4단계 파일, 승인 필요). #126 은 유지(되돌리면 고친 고정 순서 규칙이 되살아남).

## 5. 승인 대기 / 미승인 (하지 않는 것)
- #93 머지·운영 활성화, GitHub App·AI 계정 실제 생성, 권한 확대, 비용 발생, 승인 워크플로 재활성화 → 전부 **미승인**.
- 헌장·정책·계열사 규칙 변경은 승인 요청으로만.

## 6. 시험 재현
```sh
python -m unittest discover -s tests          # Linux 에서는 hq_core 시험이 BLOCKED (Windows 볼륨 전용)
python -m hq_core.synthetic                   # Windows 에서 42 출력
```
Linux 참고 실행(지원 환경 검증 아님): `_queue_path` 만 로컬 디렉터리 검사로 바꾸는 sitecustomize 를 `PYTHONPATH` 에 두고 실행. 2026-12-06 #99 HEAD 에서 186개 통과. 결과를 적을 때는 반드시 "참고 실행"으로 구분.

```yaml
handoff:
  current_phase: 1B (Claude 인수, 1B-3·1B-4 남음) / P0 보안 완료
  objective: 중앙 실행 엔진 1B 완료 후 Phase 2 통제 설계
  owner: Claude (#93 인수·#99·문서). Codex 참여 중단 (12-06)
  base_commit: 36d01fb
  current_commit: 36d01fb
  working_branch: claude/project-thread-1ao9fz-p1b-fixes (Claude, base phase-1b/isolated-development @921877e 보존)
  pull_request: "#93, #99"
  owned_files: 위 3절 표
  completed_tasks: [Phase 0, 1A, P0 #94 #95 #96 #98, 공통 문서 #97, 헌장 inbox #3]
  remaining_tasks: 위 4절
  tests_passed: "#99 회귀 8개(옛 코드에선 6개 실패), 참고 실행 186개, hq_core 시험 5회 반복 모두 통과(참고), 엔진 #20 smoke·dashboard_folders 61개·pr_level, 엔진 main smoke 36개(머지 뒤), 증권사 게시 run 47655332161 성공"
  tests_failed: []
  tests_not_run: [Windows 전체 시험, ai-hq 필수 CI(없음), 실사이트 로그인(프록시가 github.io 막음)]
  known_issues: docs/KNOWN_ISSUES.md
  pending_approvals: [#93 머지·운영 활성화 (실환경 시험·독립 검증 뒤 요청), 엔진 level4_extra.txt 라벨 머리말(4단계)]
  user_actions: [옛 갱신 토큰 Revoke·DASHBOARD_TRIGGER_TOKEN 삭제 (A2 승인됨), HQ_READ_TOKEN 에 momentum-bot·bid-brief 추가 (A4, 읽기만)]
  next_action: Claude 가 #99 브랜치에서 1B-3 → 1B-4
  resume_conditions: 최신 main·#93 HEAD 를 다시 읽고 3절 소유 표를 지킬 것
```
