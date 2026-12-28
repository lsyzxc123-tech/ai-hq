# 조직 명부 (registry)

`units.yaml` 이 본사 조직의 **단일 원본**이다. 부서·저장소·토큰·예산·권한은 여기서만 고친다.
대시보드(`dashboard/build.py`), 로드맵 자동 연결(`sync.py`), 공개 점검(`leakcheck.py`), Actions 사용량(`usage.py`),
사이트 게시 워크플로(`.github/workflows/hq-dashboard.yml`)가 모두 이 파일을 읽는다.

**공개 저장소다.** 비밀값·토큰 값·전략 숫자·프롬프트는 적지 않는다 (이름·날짜·한도만).

## 새 부서 넣기 (코드 수정 없음)
1. `units:` 아래에 한 항목을 넣는다 (아래 칸 설명). 상위 부서 `parent` 를 고른다.
2. `python dashboard/registry.py check` → 오류 0 확인. 토큰을 넣었으면 `python dashboard/registry.py write`.
3. 본사 바로 아래 부서면 `projects.md` 에 같은 이름 줄을 넣고 저장소 칸을 명부와 같게 (check 가 확인).
4. `python dashboard/sync.py` → 로드맵에 그 저장소 자동 구간이 생김 (없던 칸이면 `## 일정` 앞에 새 칸).
5. `python -m unittest discover -s tests` 통과 → PR.

그러면 다음 게시부터 저장소 칸·조직도·공개 점검·사용량·토큰 알림·로드맵이 자동으로 따라온다.
모델 단가는 `model_prices`(1M 토큰당 입력·출력 USD)에 적는다. 저장소에 AI 비용 장부가 있으면 `cost_ledger` 에 적는다 (하나 또는 목록). 종류: `{kind: csv, path, when, usd}` (칸 이름) · `{kind: tokens, path, when}` (토큰 수 × 단가표) · `{branch, path}` SQLite 장부(`cost_ledger(ts, usd)` 표, 워크플로가 그 브랜치를 받음). 대시보드 월·일별 비용이 전부 이 칸에서 나온다. 새 부서도 여기만 적으면 비용이 잡힌다.
사이트가 비공개 저장소를 읽으려면 `HQ_READ_TOKEN` 에 그 저장소 읽기 권한을 더해야 한다 (사용자 할 일).

## 칸
| 칸 | 뜻 |
|---|---|
| `id` | 바뀌지 않는 이름 (영어 소문자·숫자·점·빼기). 하위 부서는 `상위.이름` 으로 쓰면 읽기 쉽다 |
| `name` · `aliases` | 부르는 이름. 이름·별칭은 부서끼리 겹치면 안 됨 (말로 부를 때 한 곳을 가리키게) |
| `type` | hq · company · division · department · project · team · agent (깊이 제한 없음) |
| `parent` | 상위 부서 id. 맨 위 본사만 `null`. 순환 금지 |
| `status` | active(운영 중) · paused(멈춤) · idea(아이디어) · suspended(정지) · archived(보관) · quarantined(격리 — 확인 전, 권한 없음) |
| `role` · `capabilities` | 하는 일, 할 수 있는 일 (일을 맡길 부서를 고를 때 씀) |
| `policies` | 따르는 규칙 문서. 상위 것을 모두 물려받고 자기 것을 더함 |
| `permissions` | merge · deploy · secrets · real_trade · delete · spend_over_limit 의 단계 (`levels`: 금지 > 승인 후 > 시험 통과 후 자동 > 자동). 하위는 상위보다 **느슨해질 수 없다** |
| `exceptions` | 상위보다 느슨하게 할 때만: 키·값·승인한 사람·날짜·근거 문서. 없으면 검사 오류 |
| `budget.monthly_usd` | 월 한도 (USD). 비면 상위 한도를 같이 씀. 하위 한도 합은 자기 한도를 넘을 수 없다 |
| `roadmap_section` | `roadmap.md` 의 `## 칸 이름`. 비면 상위 것 |
| `threads` | 이 부서 일을 한 Claude 대화 제목 |
| `claude_project` | 이 부서를 맡은 Claude 프로젝트 = 맨 위 `claude_projects` 의 `key`. 모르면 `모름` (운영 중이면 경고 + 대시보드 할 일). `claude_projects` 항목은 `key`·`id`(프로젝트 주소 끝 `chan_…`)·`name`(모르면 null, 지어내지 않음)·`evidence`. 상위 것을 물려받지 않음 |
| `repos` | 소유 저장소. 한 저장소는 한 부서만. `kind`: 본사·핵심·실행·게시·사이트, `visibility`: public/private, `pair`: 핵심↔실행 짝 (실행은 공개, 짝인 핵심은 비공개 — `rules/repos.md`), `roadmap`: 로드맵 문서 경로 · `PR`(PR 목록으로) · `null`, `read: false` = 본사가 받아 읽지 않음 (게시 전용) |
| `scorecard` | (매매 부서만) 주간 성적표에 올림. `dept` = 증권사 신호 기록(`ledger/scores.csv`)의 부서 이름, `source` = 자체 거래 기록 읽는 법 (`shadow_all`·`shadow_dept`·`chart_live`·`earnings_eval`·`none`). 설명 `dashboard/scorecard.py` |
| `tokens` | 토큰 이름·넣는 저장소(`secret_in`)·쓰는 곳·만료일. 값은 적지 않음. 만료 30일 전부터 '내가 할 일'. 선택 칸: `gh_name`(GitHub 토큰 이름), `scope: repo`(저장소 시크릿에 남기는 읽기 전용 토큰), `env_moved: YYYY-MM-DD`(main-only 환경으로 옮긴 걸 확인한 날 — 없으면 시크릿 이전 점검 노랑, `dashboard/envcheck.py`) |

## 계층·통제 상속 (사용자 12-10)
- 본사(`hq`)가 최상위다. 증권사 등 모든 조직은 본사 산하이고, 본사를 하위 모듈로 두지 않는다.
- 본사 전담: 승인·예산·보안·감사·업무 배정·실행 통제·성과 평가·자원 배분. 하위 조직은 자기 전문 분야의 판단(예: 증권사의 투자 판단)만 자율이고, 본사 통제 정책과 사용자 승인 권한을 우회하거나 바꿀 수 없다 (`permissions` 느슨화 금지 + `exceptions` 에 오너 승인 근거).
- 새 계열사도 `parent` 만 정하면 같은 계층·같은 통제(`policies`·`permissions`·`budget` 상속)를 그대로 받는다. 등록만으로 권한은 생기지 않는다.
- 기존 승인 정책·평가 동결·실매매 금지는 그대로다.

## 검사 (`python dashboard/registry.py check`)
오류: id 중복 · 상위 없음 · 순환 · 본사 2개 · 저장소 중복 소유 · 이름/별칭 겹침 · 실행 저장소 비공개 · 짝 안 맞음 ·
권한이 상위보다 느슨함(예외 기록 없이) · 하위 한도 합 초과 · 보관·정지·격리 부서 아래 운영 중 부서 · 토큰 저장소 없음 ·
`tokens.md` 표가 명부와 다름 · `projects.md` 저장소 칸이 명부와 다름.
경고: 핵심이 공개인 옛 구조 · 토큰 만료일이 2주 안에 몰림.

게시 때 오류가 있으면 대시보드 '내가 할 일' 맨 위에 올라간다. 공개 점검은 명부에 없는 공개 저장소도 찾는다.

## 단계·관문 (`registry/stages.json`)
- `stages`: 단계 id·트랙·상태(`states`)·근거 PR·검증 기록. 완료는 근거 필요. 성장 트랙(P9~14)은 계획만.
- `completion`·`flags` (단계마다, 12-10 사용자 결정): 완료 수준 `PLANNED < DESIGNED < IMPLEMENTED < SYNTHETIC_PASS < OPERATIONAL_PASS < STABLE` 과 별도 표시 `BLOCKED·FAIL·NOT_RUN·UNKNOWN·FROZEN`. `state`(옛 완료 기록)는 지우지 않고 그대로. 코드 구현·CI 통과·합성 시험·배포 성공은 운영 완료가 아님 — `OPERATIONAL_PASS`·`STABLE` 은 그 단계 관문 전부에 실제 PASS 가 있어야 쓸 수 있고(`tests/test_stages.py` Completion), 해당 없음이면 `na_note` 에 근거를 적는다. BLOCKED 는 열린 차단 관문이 있으면 반드시, NOT_RUN 은 실제 PASS 가 없으면 반드시.
- `gates`: 운영 관문. `kind`(approval 승인 / blocker 운영 차단 / verify 운영 전 검증)·`status`·`required_for`(필요한 시점/수준 목록: `C2.entry/synthetic`·`C2.first_run/real`·`C3.exit/real`·`A3/signed` 등, docs/PHASE_8_VERIFY.md 8절)·`checks`(Phase 8 검증 항목)·`evidence`(증거 기록).
- 증거 기록 = `level`(synthetic/real/approval)·`result`(PASS/FAIL/NOT_RUN)·`commit`(합성은 HEAD, 실제는 40자 SHA)·`env`·`method`(합성은 시험만, 실제는 시험·도구·절차 문서)·`basis`·`verifier`(승인은 user)·`recheck`(저장소 파일과 맞는 경로 패턴)·`covers`(증명하는 검증 항목)·`replaces`(대체하는 앞선 FAIL 순번 또는 null). 실제 기록은 env `이름@지문`(environments 에 등록)·basis `ai-hq-inbox:<경로>#<sha256>`, 승인 기록은 method `chat:cmsg_…` 또는 `audit:<번호>`. 실제 기록은 `python tools/c2_host.py record` 로 만든다.
- 관문을 `closed` 로 바꾸려면 approval 은 승인 기록, blocker·verify 는 실제 PASS 기록이 먼저 있어야 한다. 합성 PASS 만으로는 못 닫는다.
- `cutover`: 운영 전환 C1~C4. 단계의 `approval` 은 `{by: user, at: YYYY-MM-DD, ref: cmsg_…[, env: 환경 이름][, audit]}`(C2 부터 env 필수, 그 환경 증거만 셈) 또는 null (C3·C4 는 서명 승인 audit 필요), `plan` 은 시험 계획 문서.
- `accepts`: 관문이 받는 실제 결과 종류 → 그 종류가 증명할 수 있는 검증 항목 (없으면 실제 PASS 불가). `require`: 모두 있어야 하는 종류 (예: G-HOST = soak+reboot). suite 는 G-C2-SUITE 만.
- 서명 승인: 공개 키 `registry/approver.pub` = `<공개 키>` 줄 + `ref <cmsg_…>` 줄(사용자가 지문을 올린 채팅 메시지, 사용자 PC 에서 `tools/approve.py keygen`, 바꾸면 보안 승인 대상), 장부 `ai-hq-inbox/approvals/signed.jsonl`. 없으면 audit 승인 UNVERIFIED. 저장소 변수 `HQ_APPROVER_FP`(지문 고정)가 없거나 다르면 역시 전부 불인정. 서명 줄은 대상·범위(환경)·버전(`approve.py version`)·만료(최대 90일)에 묶임. 실제 결과 파일도 사용자 서명(`approve.py attest`, what `evidence:<sha256>`)이 있어야 실제 PASS.
- `activations`: 기능 활성화(A3·A4·REAL·LESSON·ISOLATION) `state` off/on·`after`. 승인은 줄에 적지 않고 그 기능의 승인 관문(`<id>/signed`)에. `environments`: 실제 검증 환경 이름 → 지문.
- 확인: `python dashboard/gates.py` · 검사 `tests/test_stages.py`·`tests/test_hq_phase8.py` GateEvidence.

## 동결 통합표 (`registry/freezes.json`)
흩어진 동결·보류를 한 표로 가리킨다(범위·시작·해제일·해제 조건·원본 위치). 원본은 고치지 않고, 공개 저장소라 기준·수치는 적지 않는다.
- 칸: `id`·`name`·`scope`·`since`·`until`(날짜 또는 null)·`release_condition`·`source_repo`·`source_path`·`verified_by`(`checked`=원본을 직접 읽어 대조, `unchecked`=대화 지시 등 파일 없음)·`note`. 선택 칸 `prs`(동결 대상 PR 목록 `["저장소#번호"]`, 기간 안에서만 승인 대기 화면이 '동결' 로 분류, 글 해석 X).
- 검사: `python dashboard/freezes.py check [형제저장소폴더]` — 칸·날짜 형식·id 중복, `a2_freeze.json`(시작일)·`numleak_pending.json`(해제일)과 일치, ai-hq 원본 파일·날짜 존재. 형제 폴더를 주면 다른 저장소 원본도 대조, 없으면 건너뜀(NOT_RUN)으로 표시. 보기: `python dashboard/freezes.py show`.
- 선택 칸 `files`(건드리면 막는 파일 패턴 목록, fnmatch — `hq_core/*.py` 는 하위 폴더까지): PR 시험(hq-tests linux, PR 만)이 `python tools/freeze_guard.py origin/<기준가지>` 로 이 PR 이 그 파일을 바꿨는지 본다. **판정 표는 기준 가지(main) 쪽** 이라 한 PR 에서 표를 고쳐 빠져나갈 수 없다 — 풀려면 해당 항목(또는 files)을 지우는 PR 을 고정 파일을 건드리지 않고 먼저 따로 머지. 날짜(until)는 보지 않고 항목이 있는 동안 유효. 현재: `a1-c2-evidence-hold`(합본 머지 뒤 전체 복원됨). `a2-baseline`(= discover.DET_FILES)은 A2 고정이 켜진 동안만 표에 있음 — 12-28 3차 종료로 빠짐(`a2_freeze.json` active=false, 켜져 있는데 표에 없거나 꺼졌는데 남아 있으면 검사 오류).
- 동결이 생기거나 날짜가 바뀌면 원본과 이 표를 같은 PR 에서 고친다. 대시보드·예약 연결은 A2 판정(12-21) 뒤.
