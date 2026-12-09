# A4 승인 통제 fail-closed 구현 — 완료 조건·검증 방법 (구현 전 고정)

- 작성: Claude, 2026-12-10 KST. 근거: 사용자 12-10 지시 'P0 — A4 통제 체계', 설계 `docs/A4_APPROVER_AUTH_DESIGN.md`(#161).
- **범위 = 구현 + 합성 시험까지.** 키 생성·`HQ_APPROVER_FP` 등록·서명 도구(D3)·강제 전환(D4)·운영 활성화는 범위 밖(사용자 결정 대기). 합성 시험 통과는 운영 검증이 아니다.
- 고치는 파일: `dashboard/ledger.py`, 시험 `tests/test_ledger_a4.py`, 문서. A2 고정 파일(`discover.DET_FILES`)·`registry/a2_freeze.json` 은 건드리지 않는다(ledger.py 는 목록에 없음, 시험으로 재확인).

## 1. 지금 코드에서 확인한 우회 구멍 (ledger.py)
| # | 구멍 | 근거 |
|---|---|---|
| H1 | `attempt --state RUNNING/COMPLETED` 가 claim 없이 실행 줄을 직접 씀 → claim 을 안 거친 실행이 정상 기록처럼 보임 | `main()` attempt 분기 → `record(attempt_entry…)` 가 승인 확인 없음 |
| H2 | claim 줄에 승인 근거가 안 남음 → 사후에 "그때 승인이 유효했나"를 다시 확인할 수 없음 | `claim()` 이 attempt_entry 만 씀 |
| H3 | 승인 줄 필드를 `check_rows` 가 다시 검증하지 않음 → 사슬 해시를 다시 계산해 쓴 손조작 줄(비용 NaN·음수, 72시간 초과, key 불일치)이 통과 | `human` 필터가 actor·provenance·msg 형식만 봄 |
| H4 | `claim`/`check` 가 `now` 인자를 받음 → 과거 시각을 넘겨 만료 회피 가능(설계 §4.3 2-2) | 함수 서명 |
| H5 | `\d`·`strptime` 이 유니코드 숫자를 받음 → 대상·시각 형식 검사 우회 여지 | `TARGET_RE`·`_iso` |

## 2. 완료 조건 (각각 시험 1개 이상, 전부 PASS 여야 완료)
- C1 (H1): `attempt` 명령은 COMPLETED·FAILED 만, 같은 task·attempt·target·sha 의 claim 줄이 있고 아직 끝나지 않았을 때만 기록. RUNNING 직접 기록·claim 없는 종료 기록은 거부.
- C2 (H2): claim 줄에 `via=claim`·`approval_seq`·`approval_msg`·`cost_usd`·`actor_basis`(chat_unsigned) 기록. `audit` 가 모든 claim 줄을 그 시각 기준으로 다시 확인해 위반(승인 없음·만료·SHA 불일치·비용 초과·승인 줄이 claim 뒤)을 보고, claim 아닌 실행 줄은 UNCLAIMED 로 센다. 위반·UNCLAIMED 가 있으면 종료 코드 1.
- C3 (H3): 승인 줄 재검증(필드 형식·유한 비용·만료 ≤ 기록+72h·key 재계산 일치·`decision` 값). 같은 task 에 형식 불량 승인 줄이 있으면 막음(무시하지 않음).
- C4 (H4): 운영 경로(`claim`·`check`·CLI)는 시스템 시계만 쓴다. 시각 주입은 `claim_at`·`check_at`(시험 전용 이름)로만.
- C5 (H5): ASCII 정규식·ASCII 시각 형식만.
- C6 회귀: 기존 `tests/test_ledger.py`·`test_ledger_chat.py`·`test_brief.py` 전부 PASS. 호환성 고정 사본 시험 PASS.
- C7 위조·재사용·우회·중복 합성 시험(§3) 전부 PASS, 실패하면 항상 거부(fail closed).
- C8 `registry/a2_freeze.json` det_hash 불변(`tests/test_a2_freeze.py` PASS).

## 3. 합성 시험 목록 (임시 폴더·가짜 id만, 실제 기록판·키·네트워크 사용 안 함)
위조: 해시 다시 계산한 손조작 승인 줄(NaN·음수 비용, 72h 초과, key 불일치, 알 수 없는 decision) / actor=ai 줄 / UNVERIFIED / claim 뒤에 쓴 승인 / 다른 task 승인.
재사용: 같은 원문 id 2줄 / 같은 시도 id / 완료된 task·SHA 재claim / 정정된 승인.
우회: attempt RUNNING 직접 / claim 없이 COMPLETED / 다른 sha·target 으로 종료 / 과거 `now` 주입(운영 함수에 인자 없음) / 유니코드 숫자 대상.
중복 실행: 동시 claim N개 중 1개만 통과 / 진행 중 재claim.
fail closed: 쓰기 실패·읽기 불량 줄·사슬 깨짐·알 수 없는 예외 → 막음.

## 4. 이 PR 이 해결하지 못하는 것 (숨기지 않기)
1. **claim 을 아예 부르지 않고 실행하는 길**: 막지 못함(S4: 실행하는 쪽이 확인). 이 PR 은 그 우회를 **사후에 드러내는** `audit`(UNCLAIMED 집계)까지.
2. **`--actor user` 글자·원문 id 가 진짜 사람 것인지**: 서명 없이는 증명 불가(D3 서명 도구·D4 강제). `actor_basis=chat_unsigned` 로 표시만.
3. **`HQ_INBOX` 로 다른(가짜) 기록판을 가리키는 길**: 운영 환경 변수는 같은 AI 세션이 바꿀 수 있어 코드로 못 막음 → S4.
4. 실제 운영 기록판에는 아직 채팅 승인·실행 줄이 0건(40줄 전부 sync 줄)이라 운영 검증 NOT_RUN.
