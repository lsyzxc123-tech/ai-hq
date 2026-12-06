# 공통 인수인계 (모든 AI)

Claude·ChatGPT(Codex)·이후 승인된 AI가 **지금 상태에서 바로 이어받기** 위한 한 장. 단계별 상세는 `docs/PHASE_*_HANDOFF.md`, 규칙 입구는 [AGENTS.md](../AGENTS.md).
이 문서의 SHA·PR 상태는 적은 시각 기준이다. 이어받는 AI는 먼저 `git log origin/main -1` 과 열린 PR 목록으로 다시 확인한다.

- 마지막 갱신: 2026-12-06 22:30 KST (Claude). 기준 main: 이 문서를 넣은 PR 의 머지 커밋 (`git log origin/main -1`).

## 1. 목표
AI Enterprise OS: 본사가 여러 AI·계열사를 한 곳에서 목표 중심으로 운영한다. 사용자는 목표·예산·권한·위험 범위를 정하고, AI는 방법·순서·검증을 스스로 정한다. 단계(Phase 0~8)와 완료 기준은 [HQ_DEVELOPMENT_ROADMAP](HQ_DEVELOPMENT_ROADMAP.md), 진행률은 [roadmap.md](../roadmap.md) 'AI 본사' 8단계.

## 2. 지금 상태 (2026-12-06)
| Phase | 상태 | 근거 |
|---|---|---|
| 0 공동 개발 체계 | 완료 | #90, inbox #2 |
| 1A 합성 실행기 | 완료 (Windows 전용) | #91·#92 |
| 1B 워커·의존성·승인 재개·예산 | **Codex 진행 중 (Draft)** | #93 (`phase-1b/isolated-development`, HEAD 921877e) |
| 1B 결함 수정 제안 | Claude Draft, #93 위에 얹음 | #99 |
| P0 보안(본사 밖 코드) | 완료 | #94 승인 fail-closed · #95 비용 모름 · #96 사이트 보기 전용 · #98 장부 받기 인증 |
| 공통 문서 | 완료 | #97 AGENTS·DECISIONS·KNOWN_ISSUES, #100 이 문서 |
| 목표 중심 자율 운영 | 완료 (사용자 12-06 '전부 승인') | 헌장 13장 inbox #4 · 승인 규칙 #102 · 보고 형식 #101·#103 · 계열사 CLAUDE.md 9곳·엔진 머리말 4곳 머지 |
| 증권사 대시보드 | 비밀번호 기억 제거 머지(엔진 #19). 갱신 버튼·토큰 경로 제거 엔진 #20, 엔진 머리말 #21 은 **사용자 머지 대기** | 아래 4절 |
| 헌장 멀티 AI 문구 | 완료 | inbox #3 (`5b10075`) |
| 2 이후 | 시작 전 | 1B 완료·승인 뒤 |

### 보안 조치 (사용자가 직접, 12-06 확인)
- 예전 승인 토큰 폐기, `HQ_DECISION_TOKEN` 시크릿 삭제, 대시보드 비밀번호 교체.
- `hq-decision.yml`·`hq-order.yml` 워크플로는 꺼 둠(`disabled_manually`). **다시 켜지 않는다** (사용자 미승인).
- 사이트는 보기 전용. 승인·지시는 Claude 채팅으로만.

## 3. 파일 소유 (다른 AI는 수정 금지)
| 소유 | 파일 | 기간 |
|---|---|---|
| Codex (#93) | `hq_core/*`, `CLAUDE.md`, `rules/development.md`, `docs/HQ_DEVELOPMENT_ROADMAP.md`, `docs/PHASE_1B_*`, `tests/test_hq_tasks.py`, `tests/test_hq_workers.py` | #93 머지·닫힘까지 |
| Claude (#99) | `tests/test_hq_p1b_fixes.py` (+ #93 위 수정 제안) | #99 처리까지 |
| 공용 | `AGENTS.md`, 이 문서, `docs/DECISIONS.md`, `docs/KNOWN_ISSUES.md`, `roadmap.md` | 덧붙이기 위주, 지난 줄 지우지 않음 |

## 4. 다음 작업 (위에서부터)
1. **#93 마무리 (Codex)**: #99 의 결함 3개를 받아들이거나 같은 효과로 직접 고침 → 1B-3(시계 이상)·1B-4(Linux 이식) → 완료 표시. 1B-4 에서 `_queue_path` 의 Linux 판정을 fail-closed 로.
2. **#93 독립 검증 (Claude)**: 완료 표시 뒤 최신 HEAD 로 전체 시험 재실행, Windows 는 NOT_RUN 표시 유지. 결과는 PR 댓글이 아니라 KNOWN_ISSUES·이 문서에.
3. **#93 머지·운영 활성화**: 사용자 **별도 승인** 필요. 승인 전에 머지하지 않는다.
4. **ai-hq PR 시험 워크플로**: 공개 저장소라 무료. `python -m unittest discover -s tests` 를 PR 마다 (KNOWN_ISSUES).
5. **Phase 2 설계 착수**: 보안·승인·예산 통제. 근거는 Claude 프로젝트 파일 `design/AI_계정분리_설계`(저장소 밖이라 다른 AI는 사용자에게 받는다. 요지: GitHub App + 사용자 직접 승인) — **설계·검증까지만**, 앱 생성·권한 확대는 미승인.
6. **증권사 대시보드 실행 토큰**: 평가 끝(2026-12-06). 현재 게시본에는 토큰 없음(게시 워크플로가 12-02부터 안 넘김, 생성 코드 확인). 남은 위험 = 12-02 이전 게시본에 암호화돼 실렸던 갱신 토큰이 아직 유효할 수 있음. 엔진 #20 이 코드 경로를 없애고 게시 전 토큰 칸 검사를 넣음(시험 통과, 머지는 사용자). 토큰 폐기·시크릿 삭제는 사용자 승인 대상.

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
  current_phase: 1B (Codex) / P0 보안 완료
  objective: 중앙 실행 엔진 1B 완료 후 Phase 2 통제 설계
  owner: Codex(#93), Claude(#99·문서)
  base_commit: 36d01fb
  current_commit: 36d01fb
  working_branch: phase-1b/isolated-development (Codex), claude/project-thread-1ao9fz-p1b-fixes (Claude)
  pull_request: "#93, #99"
  owned_files: 위 3절 표
  completed_tasks: [Phase 0, 1A, P0 #94 #95 #96 #98, 공통 문서 #97, 헌장 inbox #3]
  remaining_tasks: 위 4절
  tests_passed: "#99 회귀 8개(옛 코드에선 6개 실패), 참고 실행 186개, hq_core 시험 5회 반복 모두 통과(참고), 엔진 #20 smoke·dashboard_folders 61개·pr_level"
  tests_failed: []
  tests_not_run: [Windows 전체 시험, ai-hq 필수 CI(없음), 실사이트 로그인(프록시가 github.io 막음)]
  known_issues: docs/KNOWN_ISSUES.md
  pending_approvals: [#93 머지·운영 활성화, 엔진 #20·#21 머지, 옛 갱신 토큰 폐기·시크릿 삭제]
  next_action: Codex 가 #99 검토 → #93 완료 표시
  resume_conditions: 최신 main·#93 HEAD 를 다시 읽고 3절 소유 표를 지킬 것
```
