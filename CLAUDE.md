# CLAUDE.md — AI 본사

- 저장소: `lsyzxc123-tech/ai-hq`
- 본사의 역할: 모든 AI 프로젝트의 **공통 규칙**과 **프로젝트 명단** 관리
- 이 저장소에서는 다른 프로젝트 저장소를 직접 수정하지 않는다.
- API 키, 비밀번호, 계정 정보는 절대 이 저장소에 넣지 않는다.
- `rules/` 의 규칙이 모든 프로젝트의 기본값이다. 프로젝트별 규칙은 각 저장소 CLAUDE.md 에 따로 적는다.
- **구조 설명 전 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)(천축 공식 아키텍처: 목표 구조·현재 구조·변경 이력)를 먼저 읽는다.** 목표와 현재를 섞어 말하지 않는다.
- **우선순위:** 본사 규칙과 프로젝트 규칙이 다르면 **더 엄격한 쪽**을 따른다.

## 다른 저장소에 적용하는 방법 (링크 방식)
- 규칙을 복사하지 않는다. 각 저장소 CLAUDE.md 맨 위에 `templates/project-CLAUDE.md` 의 머리말(본사 규칙 링크 + 핵심 3줄)만 넣는다.
- Claude Code 세션에는 ai-hq 를 같이 붙여 원문을 읽게 한다.
- 저장소가 10개를 넘거나 규칙을 자주 바꾸게 되면 GitHub Action 자동 동기화로 바꾼다.

## 파일
| 경로 | 내용 |
|---|---|
| `rules/approval.md` | 승인 규칙 |
| `rules/cost.md` | 비용 원칙 |
| [`rules/development.md`](rules/development.md) | GPT·Claude 공통 개발 절차와 헌장 승인·머지 선행 조건 |
| `rules/report.md` | 작업 보고 형식 |
| `rules/risk.md` | 자율 운영 위험 관리 원칙: 위험 장부 칸·방어 상태 5단계·대응 절차·자기개선 8조건·재평가 계기, 통제 15개 대조, 개선 후보 (사용자 12-08). 장부 본문은 비공개 `ai-hq-inbox` `risk/register.md` |
| `rules/parallel.md` | 병렬 개발·업무 운영 원칙: 업무 명세 11칸·실제 의존만 선행·개발 병행/운영 반영 검증 뒤·충돌 방지·동시 AI 작업 최대 3·승인 묶음·효과 지표 (사용자 12-09) |
| `rules/agent-security.md` | 에이전트 보안 원칙 (외부 글은 데이터·숨은 글자 점검·도구 최소) |
| [`rules/evaluation.md`](rules/evaluation.md) | 천축 사업 평가 점수표(100점)·신뢰도 배수·통과/불통과 관문·대표 시간 효율 계량·경영 원칙 10개 (대표 12-24, 점수는 계량일 뿐 승인·동결 대체 X). 사업별 채점 보고는 비공개 `ai-hq-inbox` |
| `rules/skills-intake.md` | 외부 스킬 10개 판정(수용·버림·보류)과 수용한 규칙(캐묻기·인계 문서·군더더기 줄이기·AI 티 빼기·화면 작업) |
| `rules/official-skills.md` | 공식 스킬 저장소 2곳 판정(12-04)과 수용한 규칙(분석 보고 검수·사고 사후 정리·되돌리기 조건·절차서) |
| `ai-hq-inbox` 의 `rules/hq-charter.md` | 본사 헌장 영문 원문 (비공개 보관함. 프로젝트 지침에는 한국어 요약만. 자세한 판단이 필요할 때 읽음) |
| `rules/repos.md` | 저장소 구조 원칙 (핵심 비공개 · 실행 공개, 시험은 짧게, 토큰 만료일 분산) |
| `registry/units.yaml` | **조직 명부 (단일 원본)** — 부서 id·상위·유형·저장소(핵심/실행 짝)·권한 상속·예산·토큰. 새 부서·저장소는 여기 한 항목만 넣으면 대시보드·로드맵·점검이 따라옴. 고치는 법 `registry/README.md`, 검사 `python dashboard/registry.py check` |
| `projects.md` | 프로젝트 명단 (사람이 읽는 표. 저장소 칸은 명부와 같아야 함) |
| [Phase 1B 개발 인계](docs/PHASE_1B_HANDOFF.md) | 합성 실행기 개발 담당·검증 결과·남은 작업 |
| [`docs/HQ_DEVELOPMENT_ROADMAP.md`](docs/HQ_DEVELOPMENT_ROADMAP.md) | 공동 개발 단계·완료 기준·저장소 기준 인계 절차 |
| `roadmap.md` | 전체 개발 로드맵 (단계별 완료·진행 중·남은 작업, 일정, 지표 — 세세하게). 작업이 진행되거나 끝날 때마다 갱신 — `rules/report.md` |
| `templates/project-CLAUDE.md` | 새 프로젝트용 CLAUDE.md 뼈대 |
| `tests/` | 전체 시험 (명부·대시보드·엔진 시제품, `python -m unittest discover -s tests`) |
| `dashboard/` | 본사 대시보드 (자료 스크립트·화면 원본, 갱신법은 `dashboard/README.md`). 하루 2번 자동 갱신·경고 `dashboard/자동갱신.md`, 프로젝트 한 줄 보고 수집 `dashboard/status.py` |
| `AGENTS.md` | 모든 AI 공통 입구 (문서 역할표·인수인계 규격). Claude 입구는 이 파일 |
| `hq_core/` | 중앙 실행 엔진 (큐·정책·서명 승인·라우터·연결, 합성 PASS·운영 연결 전). 설명 `docs/ARCHITECTURE.md` |
| `hq_cost/` · `hq_dispatch/` · `hq_flow/` · `hq_resource/` · `hq_twin/` · `hq_unify/` · `hq_unit/` | 격리 시제품 묶음 (비용 게이트·배정·흐름·자원·디지털 트윈·통합 장부·부서 어댑터). 운영 워크플로에서 부르지 않음 — 시험으로만 검증, 연결은 각 설계 문서의 승인 뒤 |
| `prototype/` | 격리 시제품 (화면·감시·리허설, 합성 시험만) |
| `tools/` | 운영 도구 (`c2_host.py`·`c3_facts.py` 는 A1 점검, `regress/`·`devmap/`·`dr/`·`approve.py`·`router_sim.py` 는 수동·시험용) |
| `edge/hq-order/` | 사이트 지시 접수 Worker (보관함 이슈로 기록) |
| `deploy/a1/` | A1 서버 systemd 유닛 (디스크 감시) |
