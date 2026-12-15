# 재난 복구 절차서 (DR Runbook) — 2026-12-15

> 이 문서는 **GitHub 안에 있어야 의미가 있다.** 복구 도구와 절차가 claude.ai 프로젝트 폴더에만 있으면, 그 계정을 잃는 날 같이 사라진다.
> 설계·근거는 프로젝트 폴더 `plan/재난복구_설계_2026-12-11.md`, 사용자 PC 따라 하기는 `plan/PC_USB_암호화백업_준비_2026-12-11.md`. 이 문서는 **실제로 돌려 본 순서**만 적는다.
> 도구 `tools/dr/`(표준 라이브러리 + git + age), 시험 `tests/test_dr_recovery.py`. 비밀값은 어디에도 적지 않는다.

## 0. 어떤 일이 났을 때 쓰나
| 상황 | 가는 곳 |
|---|---|
| GitHub 계정·저장소를 잃음 | 2~4절 (사본에서 복원 → 새 곳에 올림 → 원장 복구) |
| 승인 원장(`ledger.jsonl`)이 옛 판본으로 되돌아감 | 4절만 |
| A1 서버를 잃음 | 실행 코드는 GitHub 에서 다시 받음. 서버 설정은 이 문서 범위 밖(`C2_HOST_RUNBOOK.md`) |
| git 밖 자산(시크릿·environment·cron-job.org) | 5절 |

## 1. 늘 갖고 있어야 하는 것 (없으면 복구 불가)
1. 암호화 사본 폴더(`dr-날짜/`): `*.bundle.age` 18개 + `manifest.json`. **GitHub·claude.ai 밖** 매체(사용자 PC·USB·Drive 등 2곳).
2. 비밀키(age). 오프라인 2곳(키 USB·종이). 저장소·채팅·서버에 두지 않는다.
3. **manifest 의 sha256(64자)** — 사본과 다른 곳에 적어 둔다. 사본이 바뀌었는지 판별하는 유일한 기준.
4. (없어도 복원은 됨) 마지막 복원 훈련 날짜.

## 2. 백업 (주 1회, 사용자 PC)
```
python tools/dr/dr_backup.py --repos tools/dr/repos.txt --cache MIRRORS --out OUT/dr-날짜 --recipient age1…공개키
```
- 끝줄 `{"manifest_sha256": …}` 를 사본과 **다른 곳**에 기록. 평문 번들은 OUT 에 안 남음(캐시에서 지움).
- `manifest.json` 에 승인 원장 `ledger`(줄 수·마지막 hash)가 같이 적힌다 — 4절 기준점에 쓴다.
- 실측 12-15 KST(리눅스·GitHub 직접): 18개·암호문 179 MB·21초(처음 복제 포함). 12-11 155 MB → 4일에 +24 MB(≈ 6 MB/일).

## 3. 복원 훈련 (월 1회) / 복원
```
python tools/dr/dr_restore.py --in OUT/dr-날짜 --identity 키파일 --to 복원폴더 --manifest-sha <1-3 의 64자> --unlock-once
```
- 키 파일이 비밀번호 보호(`key.age`)면 `--unlock-once` 로 **한 번만** 묻는다. 없으면 저장소마다 물어 18번 입력(실측 확인). 풀린 키는 임시 폴더에 있다가 끝나면 지워진다.
- 하나라도 틀리면 그 저장소는 풀지 않고 종료 코드 1 (반쪽 복원 없음). 실측: 암호문 1바이트 손상·끝 100바이트 잘림·manifest 변조 → 전부 FAIL, 정상 → 18/18 PASS 9.9초.
- 복원 폴더에 `restore.json` 이 생긴다. 복원본은 원격 주소가 지워져 있어 실수로 push 되지 않는다.
- 마지막 줄 `ledger.restored_lines/restored_head_hash` 가 manifest 와 다르면 FAIL.

## 4. 원장 복구 (순서가 바뀌면 막힌다)
승인 원장은 옛 백업으로 되돌아가면 **백업 뒤에 이미 쓴 승인이 다시 통과**할 수 있다. 아래 순서가 그걸 막는다 (시험: `tests/test_dr_recovery.py`).
1. 복원한 `ai-hq-inbox.git` 을 **새 원격**(새 GitHub 저장소 등)에 push 하고, 그 저장소를 작업 폴더로 clone. (`restored` 가 원격 판본과 대조하므로 원격이 먼저 있어야 한다.)
2. `restore.json` 을 작업 폴더 **`ledger.jsonl` 바로 옆**(저장소 루트)에 복사. (자동으로 옮겨지지 않는다.)
3. 환경 변수 `HQ_INBOX`=작업 폴더, `HQ_LEDGER_ANCHOR`=기준점 파일 경로(서버 쪽 파일, 저장소 밖).
4. 기준점 새로 만들기 — **값은 `manifest.json` 의 `ledger.lines`·`ledger.head_hash`**:
   `python dashboard/ledger.py anchor --ref origin/main --init-n <lines> --init-hash <head_hash>`
5. `python dashboard/ledger.py restored --ref origin/main` → '복원' 줄이 붙고, 이 줄 앞의 승인은 모두 무효.
6. 이후 작업은 **새 사람 원문 승인**이 있어야 실행된다. 옛 승인 원문 id 를 다시 적어도 확인에서 막힌다.
- 4 와 5 를 바꾸면 5 가 `기준점 … 파일이 없거나 못 읽음` 으로 거부된다 (실측).
- 원격에 백업보다 긴 원장이 남아 있으면(계정은 살아 있고 원장만 되돌린 경우) `restored` 가 거부한다 → 원격 판본으로 먼저 맞춘다.
- 기준점이 살아 있는데 원장이 더 짧으면 claim·check 모두 `원장이 기준점보다 짧음` 으로 막힌다. 기준점을 뒤로 돌리거나 자동 재생성하는 명령은 없다 — 빠진 줄을 다른 사본에서 되찾거나, 못 찾으면 기준점 재설정(사용자 승인 대상)과 '복원' 줄로 마무리.

## 5. git 밖 자산 (백업에 안 들어감)
- PR 712개·댓글: 내보내기 도구 **미구현**. 승인 SHA·검토 내용의 근거가 사라진다. (원장·결정 기록은 저장소 안이라 복원됨.)
- Actions 시크릿 값: 백업하지 않는다. 재발급 절차는 프로젝트 폴더 `audit/시크릿_이전_저장소별_2026-12-11.md`.
- environment·브랜치 보호(ruleset)·Pages 3곳(PTA 개인정보 처리방침 = Google OAuth 동의 화면 주소)·cron-job.org 예약 15개: 목록 문서화만 되어 있고 자동 복원 없음. 재구성 소요 [추정] 2~3일, 실제 훈련 불가.

## 6. 검증 현황 (2026-12-15 KST, 리눅스 격리 환경)
| 항목 | 결과 |
|---|---|
| 18개 저장소 백업→복원 | PASS 18/18 (복원 9.9초, GitHub 와 참조 차이 0) |
| 손상·잘림·목록 변조 | PASS (전부 FAIL 로 잡힘) |
| 비밀번호 보호 키 복원 | PASS, 묻는 횟수 18번 → `--unlock-once` 1번 |
| 원장 재난 시나리오 17개 + 시험 7개 | PASS |
| 사용자 PC(Windows)에서 복원 | 12-14 사용자 실행 18/18 (이 문서 이전 도구). **`--unlock-once`·`ledger` 칸은 Windows NOT_RUN** |
| GitHub 밖 사본 최신성 | 마지막 확인 12-14. 이후 주기 미정 → 지금 RPO = 마지막 사본 이후 전부 |
| PR·댓글 내보내기, 설정 자동 복원 | 없음 |

## 7. 중앙 실행 엔진·관제와 맞물릴 때 (12-15 격리 시험 `tests/test_dr_integration.py`·`test_dr_live_view.py`, 합성)
복구 뒤 엔진이 어떻게 행동하는지. 전부 **합성 시험 통과**이고 운영 연결·실제 서버 검증은 아니다.
| 상황 | 엔진 동작 | 사람이 할 일 |
|---|---|---|
| 작업 중 서버가 멈췄다 켜짐 | 그 작업은 `blocked`(다시 안 돎). 그 부서는 `unknown cost` 로 동결(새 작업 실행 안 됨) | OWNER 서명 `reconcile`(실제 비용 입력) 1건당 1번 → 동결 해제 |
| 사용량 창이 찬 상태 | claim 안 됨, 작업은 `queued` 유지, 시도 횟수 안 씀. 창이 지나면 같은 작업이 실행 | 없음 |
| 큐 DB 손상 | 열기 실패(조용히 빈 큐로 열리지 않음) | 백업에서 복원(3~4절) |
| 옛 큐 사본을 새 호스트에 복원 | `halted: restart` — 사람이 재개하기 전까지 아무 작업도 안 돈다. 이미 끝난 작업을 다시 돌리지 않음 | `resume_clock` 승인 절차 |
| 서버 중단 중 관제 화면 | 신호가 끊기면 RUNNING 이 UNKNOWN 으로, 복구 뒤 blocked 는 HOLD 로 바뀜. 큐 상태와 화면 상태 일치 | 없음 (#321 이 main 에 들어온 뒤 시험이 켜짐) |
- 복구 순서 요약: ① 4절 원장 복구 ② 큐 `resume_clock` ③ 동결된 부서의 `reconcile` ④ 관제 화면이 HOLD·UNKNOWN 을 비웠는지 확인.
- 알려진 결함 후보 2건(코어 수정이라 S등급, 적용 안 함): ① 건강했던 공용 자원이 죽으면 회로가 안 열리고 부서가 격리됨 → 패치 `docs/proposals/hub_resource_outage.patch`(적용하면 해당 expectedFailure 시험이 통과, 기존 `test_hq_*` 634개 회귀 없음 [합성]) ② 서버 정지만으로 $0 자원 작업의 부서도 동결 → 위 표처럼 정산 1회 필요. 자동 해제는 '비용 미확정 자동 해제 금지'(12-11 지시) 때문에 제안하지 않음. 정산 대상 목록을 한 번에 뽑는 도구는 별도 과제.
