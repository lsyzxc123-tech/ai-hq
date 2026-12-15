# AGENTS.md — 모든 AI 공통 입구

Claude, ChatGPT/Codex, 그리고 이후 승인된 AI가 이 저장소에서 서로의 작업을 이어받을 때 **가장 먼저 읽는 파일**이다.
규칙은 여기에 복사하지 않고, 원본 파일을 가리키기만 한다. Claude 전용 입구는 [CLAUDE.md](CLAUDE.md)이며 내용은 같다.

> **개발 담당 일원화 (사용자 2026-12-06 22:33 KST)**: 별도 지시가 있을 때까지 실제 개발·기술 운영은 **Claude·Claude Code 만** 한다. 다른 AI(ChatGPT/Codex 등)는 신규 개발에 참여하지 않고, ChatGPT 는 전략 자문·설계 검토·독립 보고서 분석만 한다. 멀티 AI 협력 헌장과 이 공통 문서는 그대로 유지해, 다시 참여할 때 이 규칙대로 이어받는다. 이 일원화는 미승인 머지·운영 활성화·권한 확대·비용을 승인하지 않는다.

## 1. 시작 전에 확인할 것 (매번)
0. **구조를 설명하기 전에** [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (천축 공식 아키텍처: 목표 구조·현재 구조·변경 이력). 목표와 현재를 섞지 않는다
1. 최신 `main` HEAD, 내 작업 브랜치의 base SHA
2. 열린 PR 전체: 누가(어느 AI) 어떤 파일을 고치는지. **다른 AI가 고치는 파일은 건드리지 않는다**
3. 현재 단계와 남은 일: [roadmap.md](roadmap.md)의 AI 본사 칸, [공동 개발 로드맵](docs/HQ_DEVELOPMENT_ROADMAP.md)
4. 최신 인수인계: [docs/HANDOFF.md](docs/HANDOFF.md) (지금 상태·파일 소유·다음 작업). 단계 상세는 `docs/PHASE_*_HANDOFF.md`
5. 승인 상태와 범위: [승인 규칙](rules/approval.md), 열린 승인 요청
6. 기존 시험 결과와 미해결 문제: [KNOWN_ISSUES](docs/KNOWN_ISSUES.md), 각 PR 본문의 시험 칸
7. 기술 결정: [DECISIONS](docs/DECISIONS.md)

인수인계 기록을 그대로 믿지 말고, 실제 코드와 시험 결과에 대조한다.

## 2. 모든 AI가 같은 규칙을 따른다
- 운영 방식은 **목표 중심 자율 운영**이다: 사용자가 목표·성공 기준·예산·권한·위험 범위를 정하고, 방법·도구·순서·검증은 AI가 근거를 갖고 스스로 정한다. 구현 방법이 지정되지 않았다는 이유로 멈추거나 묻지 않는다. 권한·정보가 부족한 일만 보류하고 독립된 다른 일은 계속한다.
- 승인 [rules/approval.md](rules/approval.md) · 비용 [rules/cost.md](rules/cost.md) · 보안 [rules/agent-security.md](rules/agent-security.md) · 저장소·Actions [rules/repos.md](rules/repos.md) · 보고 [rules/report.md](rules/report.md) · 공통 개발 절차 [rules/development.md](rules/development.md) · 위험 관리 [rules/risk.md](rules/risk.md)
- 개발 참여가 허용됐다고 해서 운영 시스템·비밀값·계정·유료 API 권한이 생기지 않는다. 각각 따로 승인을 받아야 한다.
- AI는 스스로 권한을 키우지 않는다. 사용자 승인을 만들거나 사칭하지 않는다. 자기 결과를 최종 승인하지 않는다.
- 이 저장소는 **공개**다. 비밀값, 실제 업무 내용, 재무 수치, 개인 정보, 비공개 헌장 원문을 커밋·PR·로그에 넣지 않는다.
- 필수 시험을 건너뛰거나 기준을 낮추지 않는다. 못 돌린 시험은 PASS가 아니라 `NOT_RUN`/`BLOCKED`로 적는다.

## 3. 문서 역할표 (새 문서를 만들기 전에 여기서 찾는다)
| 역할 | 쓰는 파일 |
|---|---|
| 입구·규칙 링크 | 이 파일, [CLAUDE.md](CLAUDE.md) |
| 로드맵·진행률 | [roadmap.md](roadmap.md) (대시보드가 읽음), 단계 기준은 [HQ_DEVELOPMENT_ROADMAP](docs/HQ_DEVELOPMENT_ROADMAP.md) |
| 아키텍처 | **공식 단일 문서 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)**, 단계별 설계 문서 `docs/PHASE_*`, 실행 엔진 코드 `hq_core/`, 조직 명부 [registry/units.yaml](registry/units.yaml) |
| 인수인계 | 공통 [docs/HANDOFF.md](docs/HANDOFF.md) (항상 최신), 단계 상세 `docs/PHASE_*_HANDOFF.md` |
| 기술 결정 | [docs/DECISIONS.md](docs/DECISIONS.md) |
| 시험 결과 | 각 PR 본문의 "시험" 칸 (대상 SHA, 직접 실행 여부, NOT_RUN 표시) |
| 미해결 문제 | [docs/KNOWN_ISSUES.md](docs/KNOWN_ISSUES.md) |
| 변경 이력 | 머지된 PR 목록과 git 이력 (CHANGELOG 파일은 따로 두지 않음) |

## 4. 끝날 때
- PR 본문에 다음을 남긴다: 대상 SHA, 바뀐 파일, 직접 실행한 시험과 결과, 인용한 결과(누가 돌렸는지), NOT_RUN과 그 이유, 남은 일, 승인이 필요한 것.
- [docs/HANDOFF.md](docs/HANDOFF.md) 의 상태표·소유 표·다음 작업을 고친다. 단계 작업이면 단계 인수인계 문서도 갱신한다(아래 규격). 새로 생긴 미해결 문제는 KNOWN_ISSUES에, 결정은 DECISIONS에 한 줄씩 추가한다.

```yaml
handoff:
  current_phase:
  objective:
  owner:            # 어느 AI
  base_commit:
  current_commit:
  working_branch:
  pull_request:
  owned_files:      # 이 작업이 잡고 있는 파일 (다른 AI는 수정 금지)
  completed_tasks:
  remaining_tasks:
  tests_passed:
  tests_failed:
  tests_not_run:
  known_issues:
  pending_approvals:
  next_action:
  resume_conditions:
```
