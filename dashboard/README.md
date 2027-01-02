# 본사 대시보드

- 보는 곳: https://claude.ai/artifact/DFw8yjwhbkgVBeTmih2FT2 (claude.ai 비공개 페이지, 폰·웹 모두 열림. 처음엔 본인만 볼 수 있음)
- 서버 없음, 비밀값 없음, 돈 드는 API 호출 없음. 다른 저장소는 **읽기만** 함.

## 보여 주는 것
| 칸 | 어디서 |
|---|---|
| 이번 달 AI 비용 (프로젝트별, 월 $5 기본 기준선) | chart-ai `results/api_usage.csv`, earnings-ai `data/*.csv` 의 `cost_usd`, ai-securities `ledger/api_usage.csv`(토큰×단가)·`ledger/autoloop_cost.csv` |
| GitHub Actions 무료 분 (이번 달 쓴 분 / 한도, 80% 넘으면 경고 + '내가 할 일' 맨 위) | 비공개 저장소의 실행 목록을 읽어 작업 시간을 더한 **추정** (`usage.py`). 계정 결제 화면 숫자는 토큰으로 못 읽음. 요금제가 다르면 `usage_config.json` 의 `included_minutes` (Free 2000 · Pro 3000) 를 고침 |
| 열린 PR · 승인 대기 PR | GitHub 검색 (제목에 '승인'이 있으면 승인 대기로 셈) |
| 저장소 현황 (마지막 커밋, 지금 상황, 다음 할 일) | 각 저장소의 최신 보고서·결과 파일 한 줄 |
| 전체 개발 로드맵 (전체 %, 너가 할 일, 프로젝트별 노선도: 역마다 완료·진행 중·남은 작업, 일정, 지표) | 이 저장소 `roadmap.md` 의 항목 수와 `## 일정`·`## 지표` 표 |
| 조직도 (부서 트리·유형·상태·건강·저장소·월 한도, 위에서 범위 고르기) | 조직 명부 `registry/units.yaml` + 저장소 현황·토큰 만료·공개 점검 결과로 건강 계산 |
| 작업 기록판 (지시·승인 상태 변화 시각순, 사슬 확인 상태, 만료·대상 바뀜 표시) | 보관함 `ledger.jsonl` (사이트 화면) |
| 본사에 지시 (보낸 글·상태·답, 최근 30개) | 비공개 보관함 `ai-hq-inbox` 의 `orders.jsonl` (`orders.py`, 사이트에는 상태만) · claude.ai 대시보드 저장 칸 |
| 프로젝트 명단 | 이 저장소 `projects.md` |
| 본사 규칙 요약 | 이 저장소 `rules/` (페이지에 글로 적어 둠) |
| 공개 저장소 점검 (찾으면 '내가 할 일' 맨 위에 경고) | 계정의 공개 저장소를 전부 읽어 비밀값·비공개 저장소 핵심 내용·프롬프트·전략 수치·개인 메일·보안 설정·자동 실행 설정(비밀값을 흘리는 워크플로)을 찾음 (`leakcheck.py`). 결과 `공개점검.md` |

비용은 **저장소가 기록한 것만** 더한다. Claude Code 세션처럼 기록 파일에 안 남는 사용은 빠진다.

## 갱신하는 법
**자동 (12-04 부터)**: 예약 작업이 하루 2번(08:41·18:41 KST) `build.py` → claude.ai 자료 올리기 → `alerts.py` 경고를 비서 프로젝트 채팅에. 순서 `자동갱신.md`.
수동으로 바로 보고 싶을 때만 아래.
Claude Code 세션(모든 저장소가 붙은 세션)에서 "본사 대시보드 갱신해줘" 라고 하면:
1. 각 저장소 승인 대기 문서(ai-securities `docs/승인_대기.md` 등)를 읽고 `dashboard/todos.md` 정리, 열린 PR 마다 `dashboard/pr_notes.md` 에 '승인하면 …' 한 줄 정리
2. `python dashboard/build.py` → `dashboard/data/*.json` 다시 만듦
3. 그 파일들을 대시보드 페이지 자료로 다시 올림
4. 바뀐 숫자(이전 → 이후)를 보고

## 파일
| 경로 | 내용 |
|---|---|
| `build.py` | 자료 만드는 스크립트 (형제 폴더의 저장소를 읽음). 저장소 목록·부서·토큰은 명부에서 |
| `registry.py` · `../registry/units.yaml` | 조직 명부 읽기·검사·파생 목록. `check`·`write`(tokens.md 표 다시 만듦)·`repos --read`(게시 워크플로가 받는 저장소)·`tree`. 설명 `../registry/README.md` |
| `usage.py` · `usage_config.json` | GitHub Actions 이번 달 사용량 추정과 설정(무료 분·경고 비율. 세는 저장소는 명부). 공개 저장소는 무료라 건너뜀. 못 읽은 저장소는 지난 값을 씀. `moved_public_on` = 실행을 공개 저장소로 옮긴 날 — 그날부터 비공개 저장소가 쓴 분을 따로 세고, 0 이 아니면 '내가 할 일' 맨 위에 올림 (옮긴 뒤에는 무료 분 초과 자체는 안 올림). `build.py` 가 부름 |
| `scorecard.py` | 매매 부서 주간 성적표: 명부에서 `scorecard:` 칸이 있는 부서를 읽어(하드코딩 없음) 각 핵심 저장소 장부로 신호 후 SPY 대비 초과수익·거래 승률·섀도 계좌를 주별·누적으로 계산. `build.py` 가 `data/scorecard.json`(사이트 '성적표' 칸)을 만들고, 게시 워크플로가 지난 완료 주 보고서를 보관함 `reports/YYYY-MM-DD-weekly-scorecard.md` 에 1건씩 남김(이미 있으면 건너뜀, 숫자는 공개 저장소에 안 남음). 새 매매 부서 = 명부에 `scorecard: {dept, source}` 한 줄 |
| `sync.py` | 로드맵 자동 연결: 자동 구간을 저장소 로드맵 문서(ai-securities·chart-ai·earnings-ai·swing-lab·momentum-bot·oci-auto-retry 의 `docs/로드맵.md`, price-tag-atlas 의 `docs/ROADMAP.md`)에서 다시 만들고, `@저장소#번호` 항목을 PR 상태로 맞춤. 공개 실행 저장소(ai-securities-engine·chart-ai-engine·earnings-ai-engine·swing-lab-engine·price-tag-atlas-pipeline)는 문서 대신 PR 목록으로 단계 하나를 만듦 (`<!-- 자동 시작: 저장소 PR -->`). 사이트 게시 때마다 실행 |
| `roadmap.py` | `../roadmap.md` 의 항목(`[x]` 완료·`[~]` 진행 중·`[ ]` 남음)을 세어 진행률 계산, 일정·지표 표 읽기. 직접 돌리면 roadmap.md 의 진행 줄·요약 표를 다시 씀 |
| `status.py` | 한 줄 보고 수집: 보관함 `status/<부서 id>.log`(없으면 부서 비공개 저장소 `reports/status.log`)에서 부서마다 최신 한 줄 → `data/project_status.json` (화면 '프로젝트별 최근 보고', 막힘·오래됨(7일)·보고 없음). 규칙 `rules/report.md` '한 줄 보고'. `status.py check "<줄>"` 로 형식 확인 |
| `alerts.py` · `자동갱신.md` | 경고 알림: Actions 경고선(1,600분)·승인 4일 대기·프로젝트 막힘·토큰 14일·명부 오류를 채팅 줄로. 보낸 기록은 보관함 `alerts_sent.json` (같은 경고는 3일마다만). 하루 2번 자동 갱신 순서는 `자동갱신.md` |
| `data/*.json` | 마지막으로 만든 자료 |
| `page.html` | 대시보드 화면 원본 (페이지에 올린 것과 같은 내용) |
| `todos.md` | "내가 할 일" 원본 (날짜별). 갱신 때 각 저장소 승인 대기 문서를 보고 고침 |
| `pr_notes.md` | PR 마다 '승인하면 무엇이 달라지는지' 한 줄 (화면의 PR·할 일 아래에 표시) |
| `tokens.md` | 토큰 이름과 만료일 (값은 없음). 표는 명부에서 만듦 (`registry.py write`). 만료 14일 전부터 '내가 할 일'에 자동으로 올라감 |
| `decisions.csv` | 사이트 버튼 결정과 처리 결과 기록 (한 줄씩 덧붙임, PR 마다 마지막 줄이 현재 상태) **2026-12-03 뒤 쓰는 길(`hq-decision.yml`)이 꺼져 새 줄 없음, 읽는 코드(`expiry.py`·`precheck.py`·`build.py`)만 살아 있음 → 지우지 말 것. 새 결정 원본은 보관함 `decisions/2026-12.jsonl`* |
| `승인처리.md` | 대시보드 승인·보류 버튼을 Claude 가 처리하는 순서 |
| `orders.py` · `orders.jsonl` · `지시처리.md` | '본사에 지시' 칸: 지시 큐(한 줄씩 덧붙임, 지시마다 마지막 줄이 현재 상태: 대기·처리 중·완료·승인 필요·막힘·취소)와 처리 순서. 예약 작업이 매시 13분에 읽고, 쌓인 게 없으면 바로 끝냄 |
| `expiry.py` | 승인 만료·버전 묶기: 승인 줄(`decisions.csv` 의 `head`·`expires`)이 72시간 지나거나 PR head 가 바뀌면 자동 무효 → 화면에 버튼이 다시 나옴, 사전 점검·처리 대상에서 빠짐. 줄은 안 고치고 계산만 함. `check`(머지 직전 확인 — 묶인 head·만료·PR 지금 head·열림 중 하나라도 확인 못 하면 막음)·`list`·`rebind`(main 합치기 커밋일 때만 다시 묶기). 화면 표시는 지난 기록을 그대로 보여 줌. 재사용 방지 = 한 번 처리된 승인은 다시 못 씀 |
| `ledger.py` · 보관함 `ledger.jsonl` | 작업 기록판: 지시(orders.jsonl)·승인(decisions.csv)의 상태 변화를 헌장 상태(RECEIVED·QUEUED·RUNNING·AWAITING_APPROVAL·BLOCKED·COMPLETED·CANCELLED)·시각·근거 링크로 옮겨 적은 덧붙이기 전용 기록. 줄마다 앞 줄 해시를 품은 사슬이라 고치거나 지우면 `verify` 가 어느 줄에서 깨졌는지 알려 줌(깨지면 `sync` 가 멈춤). 사전 점검 회차(매시 47분 + 지시·승인 버튼 뒤)가 `sync` 로 새 줄만 덧붙임. 비공개 보관함에만 있고 화면에는 암호문으로만 감(지시 글은 첫 40자만) |
| `precheck.py` · `../.github/workflows/hq-precheck.yml` | 1시간 예약 작업 사전 점검: 무료 Actions 가 매시 47분(예약 작업 26분 전, 그리고 지시·승인 버튼 기록 뒤)에 처리할 것을 세어 보관함 `precheck.json` 에 숫자만 씀(바뀔 때만 커밋). 예약 작업은 `precheck.py gate` 하나로 0 이면 바로 끝냄. 최신 사전 점검 실행이 성공으로 안 끝났거나(진행 중·실패·PARTIAL·조회 불가) 100분 넘게 지났거나 못 읽은 저장소가 있거나 기록판이 OK 가 아니면 전체 확인. 회차 상태 OK(0)·PARTIAL(2, 기록판 동기화 실패)·FAIL(1) (`HQ_INBOX_TOKEN` 이 없으면 늘 전체 확인). `precheck.py stale` = 대기 알림(4일 넘게 기다린 승인 대기 PR, 하루 한 번, 예약 작업 안에서만) |
| `heal.py` | 신호등 빨강·노랑 자동 복구 (gate 가 매 회차 부름): 실패한 실행은 **재실행 안 함, 알림만** (12-10: rerun-failed-jobs 는 엔진 gate 판정을 재사용해 같은 회차 중복·비용 위험). 빠진 예약 깨우기는 `DISPATCH_OK`(본사 대시보드)만, 엔진 회차는 `precheck.kick`(새 실행 → 엔진 gate 재판정). 연속 실패는 첫 번만 알림(상태 파일 없음). 비공개 저장소는 Actions 안 돌림. 코드 수정 PR 은 자동 안 만듦 |
| `leakcheck.py` · `leak_config.json` | 공개 저장소 점검과 설정. `build.py` 가 부름 (사이트 게시 때마다 = 하루 2번). 공개 저장소 목록은 GitHub 에서 직접 읽어 새 공개 저장소도 자동으로 잡음. `private` = 비공개로 두기로 한 저장소 (명부 visibility 에서 읽음, 명부에 없는 공개 저장소는 노랑)(공개로 바뀌면 빨강, 그 안의 줄이 공개 저장소에 8줄 넘게 보이면 빨강), `shared_code` = 비공개 저장소 안에서도 공개 실행 저장소(ai-securities-engine · price-tag-atlas-pipeline · 부서 엔진 3개)로 일부러 내보낸 코드 경로 (부서 3개는 옛 코드를 통째로 옮겨 적은 `docs/HANDOFF.md`)(비교에서 뺌 — 남는 프롬프트·장부·규칙·문서만 핵심으로 봄), `allow` = 공개해도 된다고 정한 것(저장소·종류·파일·이유). 비밀값의 값은 어디에도 안 적음. `--history` 를 붙이면 지난 커밋·모든 브랜치까지 봄 |
| `numleak.py` | 숫자 유출 점검: 비공개 저장소의 장부·한도·설정 숫자를 메모리에서만 뽑아(이름=값 짝 · 유효숫자 5자리 이상 큰 숫자) 공개 저장소의 지금 파일·지난 커밋·모든 브랜치와 대조. 결과에는 저장소·파일·줄·개수만 (값·키 이름·해시 없음 — 숫자는 해시도 거꾸로 풀림). 비공개 폴더가 옆에 있어야 해 공개 Actions 에선 못 돌고 매시 예약 회차·로컬에서 돎. `--history` = 지난 커밋까지. `--alert` = 허용·알고 있음 목록에 없는 새 곳만 출력(예약 회차 `precheck.py gate` 가 매 회차 자동으로 부름, 없으면 조용), `--accept` = 지금 걸린 곳을 알고 있음 목록(`numleak_seen.json`)에 적음. 허용은 `leak_config.json` 의 `allow_num`(허용은 점검을 끄는 변경이라 사용자 확인 뒤). **확인된 위험·조치 대기**는 `numleak_pending.json`(사용자 승인 건만): 만료일(until)까지·걸린 공개 줄 내용 지문(digest, 공개 줄로만 만듦)이 같을 때만 `--alert` 반복 경보를 쉬고, 만료 다음 날이나 내용이 바뀌면 다시 경보. 탐지 출력·위험 장부는 그대로(2026-12-09). 여러 이름 대입(`A, B = 1, 2`)도 대조. 시험 `tests/test_numleak.py` |
| `공개점검.md` · `data/leaks.json` | 마지막 점검 결과 (종류·파일·줄만) |

## 웹사이트 (AI 증권사 사이트와 같은 방식, 설정 전에는 꺼져 있음)
- 주소(설정 뒤): https://lsyzxc123-tech.github.io/ai-hq-dashboard/ · 비밀번호로 잠김, 보기 전용
- `.github/workflows/hq-dashboard.yml` 이 하루 2번(09:07·18:07 KST) 명부에 있는 다른 저장소를 **읽기만** 해서 `build.py` → `publish.py` → 암호화된 `index.html` 을 `ai-hq-dashboard` main 에 덮어씀
- 공개 저장소에는 암호문만 올라감 (PBKDF2-SHA256 31만 회 + AES-GCM)
- **보기 전용 (2026-12-06)**: 사이트는 승인·보류·지시를 보내지 않고, 실행·승인 토큰을 암호문에도 넣지 않는다 (`publish.py` 가 토큰 칸이 있으면 게시를 멈춤). 승인·지시는 로그인한 본인만 쓰는 claude.ai 대시보드에서 한다.
- 비밀번호 '기억하기' 없음. 예전에 저장된 비밀번호는 사이트를 열 때 지운다.
- `hq-decision.yml`·`hq-order.yml` 은 남아 있지만 사이트에서 부르지 않는다. `HQ_DECISION_TOKEN` 폐기는 별도 승인 뒤 (`security/` 승인 요청서)

### 사용자가 한 번만 할 설정 (GitHub 웹)
1. 새 저장소 `ai-hq-dashboard` (Public, 빈 저장소) → Settings → Pages → Source: Deploy from a branch, Branch: `main` / `/ (root)`
2. 토큰 2개 (Settings → Developer settings → Fine-grained tokens, 만료 90일 권장)
   - `HQ_READ_TOKEN`: 저장소 ai-securities, ai-securities-dashboard, chart-ai, earnings-ai, swing-lab, momentum-bot, oci-auto-retry → Contents: Read, Pull requests: Read. Actions 사용량을 사이트가 직접 세려면 여기에 price-tag-atlas 저장소와 Actions: Read 를 더함 (없으면 저장소에 남은 지난 값을 보여 줌)
   - `HQ_DASHBOARD_TOKEN`: 저장소 ai-hq-dashboard 하나 → Contents: Read and write
3. ai-hq → Settings → Secrets and variables → Actions 에 `HQ_READ_TOKEN`, `HQ_DASHBOARD_TOKEN`, `HQ_DASHBOARD_PASSWORD`(무작위 16자 이상 권장) 추가
4. ai-hq → Actions → "본사 대시보드 사이트" → Run workflow 로 첫 게시

## 발전 6종 (12-03)
- 한 줄 브리핑 · 일괄 승인 · 실행 신호등(`runs.py`, 못 읽으면 모름. '예약이 안 돔' 빨강은 평소 간격의 2.5배를 넘겼을 때. 단 적힌 cron 의 다음 예정 회차가 아직 안 왔으면 노랑 '쉬는 구간일 수 있음', 그 회차+평소 간격의 절반이 지나면 빨강 — cron 을 못 읽으면 2.5배 기준만) · 최근 활동(머지 `merged_prs()` + 승인 기록 + 지시) · 사용 한도(`tokens` = 명부) · 지시 템플릿(`지시템플릿.md` 표에 한 줄 추가하면 버튼이 늘어남).
- 새 자료 4개(`runs`·`merged`·`tokens`·`templates`)는 `build.py` 가 만들고 `publish.py` NAMES 로 사이트에 실림. claude.ai 쪽은 datasets/ 문서를 따로 만들어야 함.

## 평문 자료는 공개 저장소에 올리지 않음 (보안 최우선, 12-03)
`dashboard/data/*.json` 에는 비공개 저장소의 PR 제목·로드맵·실행 상태가 섞여 있어 git 에 올리지 않는다 (`.gitignore`). 사이트에는 암호문으로만 간다. 예외 2개(`actions_usage.json`, `leaks.json`)는 이전 값을 이어받는 상태 파일이라 계속 올림. 이미 올라간 지난 기록은 그대로 남아 있어, 지우려면 히스토리 재작성 (사용자 승인 필요, 전 저장소 보안 점검에서 묶어 처리).
