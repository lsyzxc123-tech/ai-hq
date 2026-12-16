# Phase 8 합성 전체 검증 (Claude, 2026-12-07)

사용자 12-07 지시 "Phase 7 독립 검토 및 Phase 8 검증 방향". 범위: **합성 검증만**. 실제 서버 배포·모델 호출·외부 연결·비용·권한 확대는 미승인이고, 운영 전환도 미승인이다.

## 1. 관문 증거 (단일 원본 = registry/stages.json)
- 관문마다 `evidence`(증거 기록 목록)·`checks`(담당 검증 항목)·`required_for`(필요한 시점/수준 목록, 8절).
- 증거 기록 칸: `level`(synthetic 합성 / real 실제 / approval 사용자 승인) · `result`(PASS/FAIL/NOT_RUN) · `commit` · `env` · `method` · `basis` · `verifier` · `recheck` · `covers`(이 기록이 증명하는 검증 항목 — 그 관문이 맡은 항목만) · `replaces`(고친 뒤 PASS 가 대체하는 앞선 FAIL 순번, 없으면 null).
- 판정 `dashboard/gates.py` (읽기만):
  - NOT_RUN 은 PASS 가 아님. FAIL 이 하나라도 있으면 그 수준은 FAIL.
  - 합성과 실제는 따로 셈. **합성 PASS 만으로는 관문을 못 닫음**: approval 관문은 승인 기록, blocker·verify 관문은 실제 PASS 필요. 증거 없이 `closed` 면 시험 실패.
  - 합성 기록의 commit = `HEAD`: CI(Linux·Windows)가 매 커밋 다시 돌림. method 는 실제로 있는 **시험**(test 로 시작하는 메서드가 있는 클래스, 메서드면 test 로 시작)만 — 문서·도구·보조 함수 불가.
  - 검증 항목은 그 항목을 `covers` 에 적은 합성 PASS 기록이 있어야 덮인 것으로 셈(같은 관문의 다른 시험으로 대신 못 함).
  - recheck 패턴은 저장소의 파일 하나 이상과 맞아야 함(오타·폴더 이름은 영원히 재검증이 안 걸리므로 거부). 파일 이름 바꿈도 바뀜으로 셈(`--no-renames`).
  - blocker 관문은 반드시 어떤 전환 단계를 막아야 함(자율 루프 차단 조건 G-A3-TOCTOU·G-A4-SIGN 도 C4 전에).
  - 단계 승인 = `{by: user, at: YYYY-MM-DD, ref}` 형식만. 대시보드는 증거 없이 닫힌 관문을 ⚠ 로, 명부 오류 수를 같이 보여 줌.
  - 형식이 틀린 기록은 세지 않고, 명부에 오류가 하나라도 있으면 모든 전환 단계가 막힘. 어느 수준이든 FAIL 이 있으면(합성 회귀 포함) 관문을 못 닫음. 단계 승인은 사용자 말 기록(글)만, 모르는 단계 이름을 단 관문은 모든 단계를 막음. 단계 상태(active·done)가 판정보다 앞서면 오류.
  - 실제 기록의 commit = 40자 SHA(검사 뒤에만 git 에 넘김), env = 실제 호스트 이름, recheck 는 비지 않은 경로 목록. recheck 경로가 그 커밋 뒤 바뀌면 RECHECK(재검증 필요)로 PASS 에서 뺌.
- 대시보드 '개발 단계' 칸이 관문별 [합성 · 실제] 상태와 운영 전환 단계를 보여 줌 (publish.py → gates.py).

## 2. 추가 검증 8개 → 기존 관문 배치 (중복 관문 대신 3개만 새로)
| 검증 | 관문 | 합성 시험 (tests/test_hq_phase8.py) | 합성 |
|---|---|---|---|
| V1 실행 경로 우회 차단 | G-P3-PRECALL·G-P4-SINGLE·G-P2-KEYS | `V1ExecutionPaths`: 공개 진입점 전부 분류(새 진입점은 분류 없으면 실패), 서명 없는 경로 거부, 위조 서명·미등록 실행기 거부, 비용 초과 보고 → 동결, 다른 부서 이름 요청 거부 | PASS |
| V2 키 교체·권한 회수 | G-P2-KEYS | `V2KeyRotation`: 권한 회수·주체 비활성 → 거부, 키 교체 뒤 옛 서명 거부, nonce 재사용 거부 | PASS |
| V3 배포본 무결성 | **G-P8-INTEGRITY** (새) | `V3Integrity`: `hq_core/integrity.py` 실행 파일 지문(지금 범위 = `hq_core/*.py`, 실제 배포 때 범위 확정), 바뀜·추가·빠짐 탐지 | PASS |
| V4 장시간·동시·독점 | G-HOST·G-P3-PRECALL | `V4LongRunFairness`: 한 부서 대기열이 다른 부서를 굶기지 않음, 실행기 2개로 120건 — 작업·예산·감사 보존. 동시 프로세스는 test_hq_processes | PASS |
| V5 긴급 중단·복구·정산 | G-1B-SIDEFX·G-1B-RESTORE·G-P2-RESTORE | `V5EmergencyStop`: 중단 → 새 작업 없음·연장 거부 → 임대 만료 작업은 다시 안 돎(blocked), 귀책 UNKNOWN, 비용 모름 동결 → 본사 정산 → 해제 → 재개, 감사 사슬 정상 | PASS (복원 절차 자체는 G-1B-RESTORE 실제) |
| V6 유출 방지 | **G-P8-LEAK** (새) | `V6LeakPrevention`: 추적 파일 전체에서 자격 증명 형식 0, 게시 전 토큰 칸 차단, .gitignore 에 .env·키·DB 파일. numleak | PASS (실제 호스트 로그·백업은 실제 수준) |
| V7 감시 장애·알림 | **G-P8-ALERT** (새) | `V7Watchdog`: alerts.py 는 자료가 없으면 경고도 없음(조용한 실패) → `dashboard/watchdog.py` 가 자료 없음·못 읽음·14시간 넘게 안 바뀜·미래 시각 탐지 | PASS. 예약 연결·채팅 전달 확인은 NOT_RUN(실제) |
| V8 기억 오염·평가 조작·부서 대조 | G-P7-STORE | `V8MemoryIntegrity` + test_hq_memory_verify | PASS |

## 3. Phase 7 후속 (사용자 지시)
- **평가 표본·기간 사전 고정**: `register_plan(proposal, unit, baseline, trial, registered_at)` — 기준 기간이 시작되기 전에 등록, 시험 기간은 기준 기간 바로 뒤·같은 길이(지난 나쁜 기간을 기준으로 고르기 불가). `PlanRegistry` 는 제안마다 계획 하나, 같은 부서·겹치는 기간의 계획도 하나(이름이나 기간을 바꿔 여러 번 등록해 좋은 것만 고르기 불가). 판정은 내림 없는 정확한 비교. `run_registered()` 는 그 부서·기간의 **모든** Hub 실행 결과를 쓰고(고르기 불가), 작업은 첫 결과가 난 기간에만 셈(재시도가 양쪽에 세지지 않음), 기간이 끝나야 계산.
- 근거 평가는 등록부에 있는 사전 등록 평가만 인정 (`hub_verifier(plans=…)` 가 Hub 기록으로 다시 계산해 같은 digest·improved 일 때만, 규칙은 불러올 때 고정한 값과 비교). 자유 입력 `evaluate()` 결과는 근거 아님.
- **개선 효과 = 품질·위험·비용**: 고정 규칙 `RULE2` — 성공률 +50‰, 부서 귀책·위험 유형(CONTROL·UNIT·UNKNOWN) 실패 비율이 늘지 않음, 비용 모름이면 판정 보류, 성공당 비용 증가 없음.
- **근거 부서 대조**: 부서 교훈은 다른 부서(또는 본사)의 실행 결과·작업·감사 기록·평가를 근거로 못 쓰고, 자기 부서 기록이 하나 이상 있어야 함 (`verify.unit_of`; 병합 PR 은 부서가 없어 보조 근거만).
- **근거 존재 ≠ 주장 타당성**: `review_claim()` — 작성자·승인자가 아닌 본사 승인자가 supported/disputed(판정은 주장 글 단위, 최신 검토가 결정). disputed 는 안 내줌, 미검토는 `claim_status: unreviewed` 로 표시. 반박된 주장은 새 id·정정으로 다시 못 들어옴(다시 검토해 supported 가 되기 전까지).
- **근거 보존·재현성**: Hub 실행 결과 보존을 24시간 → 90일(`OUTCOME_RETENTION_MS`)로. 귀책 판단은 그대로 최근 10분만 읽음. 교훈 만료는 인용한 기록이 만들어진 시각 + 보존 기간을 넘을 수 없음(`verify.recorded_at`).
- **기억은 판단 자료**: memory.py 가 가져오는 것은 표준 라이브러리 3개와 `canonical`·`identifier` 뿐이고 서명·관리 명령·DB 쓰기·승인·중단·요청 호출이 없음을 시험으로 고정 → 권한·정책 자동 변경 근거가 될 수 없음. 교훈 자동 반영(G-P7-APPLY)은 운영 전환 필수 관문이 아니라 따로 승인.
- 남은 것(G-P7-STORE, 실제): 계획 등록부·등록 시각을 서명·감사 사슬에 영속화(지금은 프로세스 안, 등록 시각은 호출자 값), 교훈 저장소 영속화.

## 4. 이번에 찾아 고친 것
- 실행 결과 24시간 삭제 → 교훈 근거·평가 재현이 하루 뒤 사라짐 → 90일 보존.
- 한 부서의 대기열이 실행기를 독점(먼저 넣은 순서만 봄) → Hub 공평 분배: 대기 작업이 있는 부서 중 가장 오래 못 받은 부서부터(작업 보존: 그 부서 작업이 못 돌면 원래 순서). 비용은 최근 5,000 기록만 읽어 일정.
- 감시 자료가 멈추면 경고도 멈춤 → watchdog (alerts.py 는 A2 고정이라 안 건드림).

## 5. 점진적 운영 전환 (registry/stages.json `cutover`) — 12-07 검토로 8절에서 시점 분리
| 단계 | 내용 | 상태 |
|---|---|---|
| C1 합성 통합 검증 | 검증 8개 합성 PASS, 합성 FAIL 0 | 완료 (#122 + 후속) |
| C2 실제 호스트 격리 검증 | 실제 호스트, 합성 자료만 | 진입은 사용자 호스트 승인만 남음 |
| C3 제한적 시범 운영 | 한 부서·낮은 한도·실제 연결 일부 (자동 격리는 제한) | 대기 |
| C4 최종 운영 전환 | 필수 관문 전부 PASS·미해결 차단 0·서명 승인 | 대기 |
- 확인: `python dashboard/gates.py`.

## 6. 독립 검증
- 1차: 결함 9개 수정 — 판정기가 형식 틀린 기록·가짜 승인(false·빈 값)·모르는 단계 이름을 셈, 빈 재검증 목록, 검사 안 한 커밋 값이 git 옵션으로 들어감, 합성 근거에 문서 허용, 이상한 입력에 멈춤 / 기준 기간을 본 뒤 고르기, 다른 부서 감사 기록 인용, 반박된 주장 재등록. 추가: 재시도 작업 양쪽 계산, 보존 기간을 기록 시각 기준으로, 합성 FAIL 이 있으면 못 닫음, 단계 상태 검사, 게시 차단·기억 격리 시험을 동작·구조 검사로 강화. 재현은 `tests/test_hq_phase8_verify.py`.
- 2차: 결함 10개 수정 — 아무 파일과도 안 맞는 재검증 패턴, 파일 이름 바꿈 놓침, 같은 관문의 다른 시험으로 검증 항목을 덮음(→ covers), 보조 함수를 시험으로 인정, 대시보드가 증거 없이 닫힌 관문을 ✓ 로 표시, 이상한 명부 모양에 멈춤 / 반박 전에 넣은 같은 주장 교훈이 계속 나감(→ 판정은 주장 단위, 최신 검토가 결정), 제안 id 만 바꿔 같은 부서·기간 계획 여러 개(→ 겹치면 거부), 천분율 내림으로 위험 증가 숨김(→ 정확한 비교), 보이지 않는 글자로 반박 회피. 추가: 승인자도 자기 교훈 검토 불가, 단계 승인 형식, 차단 관문은 단계 지정 필수.

## 7. 하지 않은 것
실제 호스트·모델·계정·알림 전달 시험, 운영 전환, 예약 변경, A2 고정 파일 변경(alerts.py 는 읽기만).

## 8. 독립 검토(12-07) 반영: 시점·수준 분리, 판정 보강, C2 준비
사용자 판정: 합성 통합 PASS, 운영 전환 설계 CONDITIONAL PASS, 실제 전환 미승인.

**시점 분리 (순환 의존 제거).** 관문 `required_for` = `"<시점>/<수준>"`. 시점 = `C2.entry`·`C2.first_run`·`C2.exit`(C3·C4 같음) 또는 기능 활성화 `A3`·`A4`·`REAL`(실제 모델·계열사·청구 연결)·`LESSON`(교훈 자동 반영)·`ISOLATION`(자동 부서 격리 전체 범위). 수준 = `synthetic`(합성 PASS) / `real`(실제 PASS 또는 승인 기록) / `signed`(서명 승인까지 확인).
- 이전 설계는 C2 진입에 실제 PASS 를 요구했는데 실제 증거는 C2 호스트에서만 나옴 → 순환. 지금: 진입 = 시험 계획(`plan` docs/C2_HOST_RUNBOOK.md)·호스트 승인·진입 관문 합성 PASS / 최초 실행 = 격리·무결성·키 실제 PASS / 종료 = 보안·복원·부하·유출 실제 PASS. 실제 증거 요구 수준은 그대로(옮겼을 뿐 낮추지 않음).
- 기능 관문은 그 기능이 켜지기 전: G-A3-TOCTOU → A3 와 C4, G-A4-SIGN → A4 와 C4, G-P5-EVIDENCE·G-P5-BLAME → ISOLATION, G-P7-STORE·G-P7-APPLY → LESSON, G-P3-MODEL·G-P5-REAL·G-P6-REAL → REAL. 기능마다 서명 승인 관문(G-A3·G-A4·G-P5-ISOLATE·G-P7-APPLY·실연결 3개)이 있어야 켬 — C4 승인(G-P8)으로 켜지지 않음 (시험 고정).
- 자동 부서 격리 범위 제한: `Hub.ISOLATION = "limited"` — 자동 격리는 새 작업만 막고 기다리는 작업 회수·실행 중 임대 종료는 안 함(일시 정지처럼). 전체 범위("full")는 ISOLATION 활성화(귀책 증거 비교 가능성 실제 검증 + G-P5-ISOLATE 승인) 뒤. 본사 서명 연결 끊기는 그대로 회수. 시험 tests/test_hq_isolation_scope.py.

**판정 보강 (필요한 것만).**
1. 실제 PASS 는 관문의 검증 항목(`checks`)을 실제 기록 `covers` 가 모두 덮어야 함.
2. 승인 기록: method `chat:cmsg_…`(사용자 채팅 원문 id) 또는 `audit:<번호>`(hq_core 서명 승인). 단계 승인 ref 도 `cmsg_…`. C3·C4 단계 승인과 기능 활성화는 서명 승인(`audit`)이 확인돼야 함 — 확인 수단(`SIGNED_CHECK`)은 운영 DB 가 생기면 연결, 지금은 UNVERIFIED.
3. FAIL 은 지우지 않음. 고친 뒤 같은 수준의 PASS 가 `replaces` 로 그 FAIL 을 대체해야 해소(대시보드에 실패 이력 수 표시).
4. 코드 밖 운영 환경 변경: 실제 기록 env = `환경이름@지문`(tools/c2_host.py fingerprint: OS·Python·SQLite·파일 시스템·런타임 지문). `environments` 에 등록된 지문과 다르면 RECHECK.
5. C2·C3 종료 증거와 `exit_gaps` 명시 (`readiness` 가 entry·first_run·exit 를 따로 냄).
6. 증거 자체 신뢰성: 실제 기록 basis = `ai-hq-inbox:<경로>#<sha256>` — 비공개 보관함의 결과 파일이 있고 지문이 맞아야 PASS, 아니면 UNVERIFIED. 형식만 맞는 기록은 실제 시험·사용자 승인의 증명으로 안 셈.

**C2 준비 (합성 범위).** 절차서 [C2_HOST_RUNBOOK](C2_HOST_RUNBOOK.md), 도구 `tools/c2_host.py`(preflight·drill·fingerprint·record), 합성 시험 tests/test_c2_host.py(CI Linux·Windows). 새 관문 G-C2-ISOLATION(외부 연결 차단·운영 비밀값 없음·전용 합성 자료·자원 한도·안전 중지·기존 운영 보호). 실제 호스트 실행은 C2 승인 뒤.

**독립 검증 (PR #123).** 1차 결함 15개, 2차 11개 수정 — FAIL 대체 색인 이중 적용, 검증 안 된 PASS 로 FAIL 대체, 보관함 밖 근거, 결과 파일 내용 미대조, 승인 관문 겸용, drill 이 손으로 쓴 사전 점검을 믿음·다른 폴더에서 실행, 없는/너무 큰 보호 경로, 비밀값 이름 누락, 이상 입력 / 검증 항목 없는 관문을 아무 결과로 충족(→ 관문 `accepts`: 받는 결과 종류와 증명 가능 항목, 없으면 실제 PASS 불가), 결과 종류·도구 미대조, 대체 PASS 가 실패 항목 재시험 안 함, 같은 서명 승인 재사용(→ 한 승인 한 결정, SIGNED_CHECK 에 승인 대상 전달), 표시 파일 링크, `--out` 위치, 이름 바꿈·권한 변경 놓침, 자격 증명 파일 목록·$HOME 바꿔 숨기기, 관리자 계정, 시험 임시 폴더. 재현 tests/test_hq_c2_verify.py·test_hq_c2_verify2.py.


## 9. #123 독립 검토 반영: 운영 통제 검증 도구·증거 신뢰성·서명 승인·G-P5-BACKOFF (합성)
사용자 판정: CONDITIONAL PASS, C1 인정, C2 준비 개발 계속. 실제 호스트 실행·비용·권한 확대는 미승인.

**합성 회귀와 실제 통제 검증 분리.** 관문 `accepts` = 받는 결과 종류 → 증명 가능 항목, `require` = 모두 있어야 하는 종류. suite(같은 커밋 전체 합성 시험)는 새 관문 G-C2-SUITE(C2 종료) 만 증명한다.
| 관문 | 시점 | 받는 종류 (require) |
|---|---|---|
| G-C2-ISOLATION | C2 최초 실행 | preflight |
| G-P8-INTEGRITY | C2 최초 실행 | preflight |
| G-P2-KEYS | C2 최초 실행 | keys (OS 계정·승인 키·제어 DB·서명 환경 변수 분리) |
| G-1B-RESTORE | C2 종료 | drill + restore (실제 복원·과거 승인 무효·실행 중 작업 재실행 안 함) |
| G-HOST | C2 종료 | soak(≥60분·임대 회수·메모리) + reboot |
| G-P3-PRECALL | C2 종료 | precall (모의 호출 통제). 실제 모델 켜기 전 통제 = G-P3-PRECALL-LIVE(REAL 활성화, 도구 없음) |
| G-P8-LEAK | C2 종료 | leak (파일 수·발견 수만 기록) |
| G-C2-SUITE | C2 종료 | suite |
G-P2-RESTORE(외부 단조 기준점)·G-P2-MIGRATE·G-P4-SINGLE 은 실제 검증 도구가 아직 없어 C2 종료 → **C3 진입**으로 옮김 (요구 수준은 그대로 실제).

**순환 의존 점검.** 최초 실행 전 관문은 작업을 돌리지 않는 정적 종류(preflight·keys)만 받는다 → 실행 종류(drill·soak·suite …)가 자기 자신을 막지 않음. 시험 tests/test_hq_c2_trust.py Placement.

**증거 신뢰성 (지문만이 아니라).** 실제 PASS = 결과 파일 지문·내용 + 생성 도구(`tool`=c2_host, `tool_sha` = 그 커밋의 tools/c2_host.py 지문) + 결과 종류가 관문 `accepts` 에 있음 + covers ⊆ 그 종류의 증명 항목 + 그 종류의 검사 항목(`RESULT_SCOPE`) 전부 PASS + 환경 지문 등록 + `require` 종류 전부. 하나라도 아니면 UNVERIFIED.

**SIGNED_CHECK.** hq_core 감사 서명은 HMAC(대칭) → 검증하는 쪽도 서명 가능 → 사용자 승인 증명으로 못 씀. 사용자 Ed25519 개인 키(사용자 PC 에만)로 서명, 판정기는 공개 키(registry/approver.pub)로 보관함 approvals/signed.jsonl 을 확인(`gates.ledger_check`). 한 번호 = 한 결정, 위조·변조·중복 무효, 공개 키 없으면 UNVERIFIED. 도구 tools/approve.py(keygen·sign, 절차서 3-1절).

**G-P5-BACKOFF (합성 구현).** 회로가 6시간 안에 다시 열릴 때마다 쿨다운 2배(상한 1시간), 4번째부터 감사 `circuit_escalate`(자원·재개방 수·귀책 원인 수) + 콘솔 hq 범위 경고. Router `_cooldown` 훅을 Hub 가 덮어씀. 시험 tests/test_hq_backoff.py. 실제 검증(G-P5-BACKOFF real)은 C3 진입 전.

**C2 도구.** tools/c2_host.py 종류 preflight·keys·drill·restore·soak·reboot·precall·suite·leak + C3 진입 sidefx·anchor·migrate·single(운영 사실 NOT_RUN 이면 혼자 PASS 못 함, C2_HOST_RUNBOOK), 합성 시험 tests/test_c2_kinds.py·test_c2_c3kinds.py. 호스트: OCI A1 오사카 우선(무료분 = 2 OCPU·12GB·홈 리전), 메타데이터·IAM·외부 연결 차단, PC 사전 시험은 OCI 검증을 대신하지 않음(지문이 달라 RECHECK). 상세 [C2_HOST_RUNBOOK](C2_HOST_RUNBOOK.md).

**독립 검증 1차 (PR #124).** 결함 10개 수정: 재부팅 없이 G-HOST 통과(soak 결과의 boot·queue_dir 를 믿음 → 큐에 남은 부팅 식별자·사유 restart·soak 폴더의 큐·판정기가 reboot↔soak 지문 연결), 복원 점검이 도구 자신의 정지로 통과(→ 운영 중 큐 스냅샷, 자체 감지 여부 기록, 운영자 정지는 절차로 명시), 손으로 쓴 결과 파일이 실제 PASS(→ 사용자 서명 `evidence:<sha>`, tool_sha 는 위조 방지 아님으로 문서 정정), 공개 키 교체·단계 승인 날짜/메시지 불일치(→ approver.pub 에 사용자 등록 메시지, 지문 출력, at·ref 대조), keys·leak 대상 미기록·폴더 쓰기 가능(→ 경로 기록·폴더·저널 확인·경로별 파일 수), precall 이 시험 파일 전체(→ 호출 직전 통제 시험만, 0개 실행 FAIL), Windows 줄바꿈으로 도구 지문 불일치(→ 줄바꿈 통일·.gitattributes, Windows 는 C2 종료 불가 명시), 깨진 장부 줄·require 로 판정기 중단, 큰 백업 통째로 읽음.

**독립 검증 2차 (PR #124).** 결함 3개·우려 4개 수정: 큐 파일의 부팅 식별자를 고쳐 재부팅을 꾸밈(→ 서명된 soak 결과의 boot 와 같아야 하고 단조 시계 재시작도 확인), 남이 덧붙인 줄로 서명 승인 번호가 모호해져 승인이 몰래 무효화(→ 서명 확인된 줄만 세고 나머지는 보고, 도구가 쓴 번호 거부), 승인 공개 키 강제 고정 없음(→ 사용자 설정 변수 HQ_APPROVER_FP 와 다르면 확인 끔 — 사용자 할 일), 상위 폴더로 키·DB 바꿔치기, 장시간 실행을 벽시계로 잼(→ 단조 시계), 사이트 게시의 얕은 체크아웃으로 실제 증거가 늘 미확인(→ fetch-depth 0), 큐 행 없음 중단.

## 10. #124 독립 검토(12-07) 반영: 서명 승인 결합·환경 분리
사용자 판정: C2 준비 CONDITIONAL PASS. 실제 검증 전에 확인할 6가지 반영 (합성 범위, 새 기능 없음).
1. **지문 고정 필수**: `HQ_APPROVER_FP`(사용자가 넣는 저장소 변수)가 없거나 공개 키와 다르면 서명 승인·실제 증거 전부 불인정.
2. **서명 = 대상·범위·버전·만료** (서명 형식 v2): `what`(단계·관문·evidence:<sha>) · `scope`(환경 이름 또는 `-`) · `version`(대상 정의+절차서 지문 `definition_version`, 증거는 검증 커밋) · `until`(최대 90일) · `at`·`ref`. 단계 승인은 `env` 를 가지며 서명 scope 와 같아야 함.
3. **환경 혼합 금지**: 관문 실제 PASS 는 한 환경이 검사 항목·필요 종류를 다 채워야 함(`real_envs`). 단계는 승인 `env` 의 증거만 셈, 등록 안 된 환경이면 막음. 기능 활성화는 관문들의 증거 환경이 같아야 함.
4. 절차서 서명·증거 명령에 `--ledger`(필수)·`--env`·`--until`·`--scope`·`--version`.
5. 개인 키: `approve.py keygen`·`sign` 이 저장소·보관함 안의 키 경로를 거부, 소유자만 읽는 권한. 절차서에 사용자 장치 전용 명시.
6. 운영과 분리: preflight `separation`(보관함 체크아웃·보관함 원격 저장소·운영 AI 설정 있으면 FAIL) + 절차서 분리 원칙(운영 기계·계정·공유/동기화 폴더 금지).

**독립 검증 (PR #125).** 결함 8개 수정: 진입 시점 실제 관문이 승인 환경을 안 봄, 다른 환경 PASS 가 FAIL 을 대체, 증거 서명 만료 뒤 갱신 불가, 시험 메서드 계획·관문 문서 내용이 버전에 안 들어감, 90일 넘는 서명을 도구가 만듦, 미래 날짜 승인이 지금 유효, 숨은 폴더·bare 복제 보관함 못 찾음, 결과 파일 아닌 입력에서 중단.
