# C3 진입 관문 실제 PASS 절차서 (A1)

> 작성 2026-12-17 KST · 스레드 'C3 관문 실전 PASS 준비하기' · 대표 목표: 본사를 A1 으로 옮겨 24시간 자동 운영.
> 이 문서는 C3 진입 관문 7개를 A1 에서 **실제 PASS** 로 바꾸는 순서·판정 기준·되돌리기만 정한다. 관문 정의(`registry/stages.json`)와
> C2 절차서(`docs/C2_HOST_RUNBOOK.md`)는 바꾸지 않는다. 서버 실행·운영 연결은 단계마다 서명 승인 뒤에만 한다.
> 공개 저장소: IP·PC 경로·실명·비밀값 없음. 서버 쪽 실행 묶음(승인 기록 검증 포함)은 비공개 프로젝트 파일 `proto/a1-c3-entry-1217/`.

## 0. 한 줄 결론

C2 가 끝난 날 바로 실제 PASS 가 가능한 관문은 **2개**(G-P2-RESTORE·G-P2-MIGRATE)다. 나머지 4개(G-1B-SIDEFX·G-P4-SINGLE·G-P6-SIGN·G-P7-STORE)는
'운영 실행기가 접착 함수와 서명 저장을 실제로 거친다'는 운영 사실이 필요해서, **C3-0 그림자 실행기**(5절)를 A1 에 설치·가동한 뒤에야 PASS 된다.
G-P8-ALERT 는 C2 뒤 Micro 감시 담당(이 문서 밖). 판정 기준은 이 커밋에서 코드(`tools/c3_facts.py`)로 고정했다 — 결과를 보고 바꾸지 않는다.

## 1. 관문별 현황과 실제 PASS 경로

| 관문 | 점검 종류 (`tools/c2_host.py`) | 시험으로 못 보이는 운영 사실 | 실제 PASS 시점 | 묶음 단계 |
|---|---|---|---|---|
| G-P2-RESTORE | `anchor` | `hub_restore_detect` — 호스트에서 실측(합성 큐) | **C2 직후** | E1 |
| G-P2-MIGRATE | `migrate` | `disk_alarm` — 경보 함수 + **예약 설치·발화·훈련 경보 기록** | **C2 직후** (경보 예약 설치 승인 뒤, 첫 발화까지 최대 1시간) | E2 → E3 |
| G-1B-SIDEFX | `sidefx` | `glue_in_operation` | C3-0 그림자 실행기 가동 뒤 | E4 (나중) |
| G-P4-SINGLE | `single` | `glue_in_operation` | C3-0 그림자 실행기 가동 뒤 | E4 (나중) |
| G-P6-SIGN | `sign` | `store_host_probe`(실측) + `store_in_operation` | C3-0 그림자 실행기 + 서명 저장 운영 뒤 | E4 (나중) |
| G-P7-STORE | `store` | `store_host_probe`(실측) + `store_in_operation` | C3-0 그림자 실행기 + 서명 저장 운영 뒤 | E4 (나중) |
| G-P8-ALERT | (없음, 일부러) | 알림 실제 전달 | C2 뒤 Micro | — |

## 2. 운영 사실 판정 기준 (고정)

운영 사실은 **서비스 계정 `hq-c3` 으로 읽기만 해서** 모은 사실 파일(`c3_facts.py collect`)로 판정한다. 점검 종류에 `--facts 파일` 을 주면
NOT_RUN 자리가 아래 기준의 PASS/FAIL 로 바뀌고, 안 주면 지금처럼 NOT_RUN 이다. 사실 파일이 다른 커밋·다른 수집 도구·다른 부팅·1시간 넘음·
서비스 계정이 아닌 계정으로 만든 것·파일 주인이 서비스 계정이 아니거나 남이 쓸 수 있는 것이면 세 사실 모두 FAIL(파일을 줬으니 '못 보임'이 아니라 '틀림').

**glue_in_operation** (G-1B-SIDEFX·G-P4-SINGLE)
- R1 실행기 유닛 설치본 = 이 커밋의 `deploy/a1/hq-c3-runner.service`, systemd 가 그 파일을 그대로 씀(FragmentPath 일치·drop-in 없음) (템플릿이 저장소에 없으면 NOT_RUN — 지금 상태)
- R2 유닛이 active/running, MainPID > 0, User = hq-c3
- R3 큐 폴더·원장 파일 주인 = hq-c3, 그룹·기타 권한 없음 → 다른 계정의 프로세스는 같은 DB 를 못 연다. 같은 계정(hq-c3)으로 도는 프로세스는 열 수 있으므로 #383 의 G8 갭을 완전히 닫으려면 C3-0 에서 실행기 전용 계정을 따로 둔다(5절 결정 4)
- R4 주인 표 `/etc/hq-c3/owners.json`: root 소유·그룹/기타 쓰기 없음, 작업 종류마다 실행기 하나, 전부 `a1`
- R5 큐의 모든 claim 마다 같은 지문(`authorizations.digest` 앞 40자)의 원장 RUNNING 줄이 하나씩(n번째 claim ↔ n번째 줄, 재시도도 자기 줄) claim 이전에 있음(G1·G2), 위반 0, claim 3회 이상, 원장 사슬 정상

**disk_alarm** (G-P2-MIGRATE)
- 경보 함수(`watchdog.disk_alerts`)가 울림·평상시 조용·못 읽으면 경고 (기존 실측, 깨지면 사실과 상관없이 FAIL)
- A1 설치본 3개 = `deploy/a1/hq-c3-disk.service`·`.timer`·`hq-c3-disk-drill.service`, drop-in 없음
- A2 타이머 enabled·active, 마지막 발화(`busctl get-property … Timer LastTriggerUSec` 원값 µs — `systemctl show` 는 이 값을 지역 날짜로 찍어서 안 씀)가 수집 시각 2시간 안(예약 주기 1시간). 수동 start 는 발화로 안 셈
- A3 경보 서비스 마지막 결과 success
- A4 경보 기록 `/var/lib/hq-c3/alerts/disk.log` 에 훈련 경보 줄(훈련 유닛만 쓰는 기준 '< 기준 99999999MB')이 있음. '못 읽음' 경고나 평소 경보 줄은 훈련으로 안 셈
- 채팅·텔레그램 전달은 이 관문이 아니라 G-P8-ALERT(Micro). A1 은 C2·C3 동안 외부로 내보내지 않는다.

**store_in_operation** (G-P6-SIGN·G-P7-STORE)
- R1·R2 PASS (저장을 실제로 쓰는 운영 실행기가 있어야 함)
- `/var/lib/hq-c3/stores/finance.jsonl`·`memory.jsonl`: 주인 hq-c3, 그룹·기타 쓰기 없음, 1줄 이상
- 줄마다 seq 연속·prev 연결·hash 재계산 일치·mac 있음(strict 저장)·서명이 필요한 줄(memory 전부, finance 의 approved_by 줄)과 nonce 있는 줄은 nonce·sig 있음
- 머리 기록 `/var/lib/hq-c3-heads/<이름>.head` = [줄 수, 마지막 hash] 가 파일 끝과 같음(잘린 꼬리)
- MAC·서명 자체는 키가 있어야 검증되므로 수집기는 키를 읽지 않는다. 같은 종류의 `store_host_probe` 가 이 호스트에서 그 약속을 실측한다.

알려진 한계(판정에 그대로 둠): R5 는 원장 시각이 초 단위라 같은 1초 안의 순서는 구분 못 함(초 단위로만 '원장 먼저'). 사실 파일은 서비스
계정이 만들므로 그 계정을 가진 사람은 위조할 수 있다 — 실제 증거는 대표의 결과 파일 서명(attest)과 보관함 지문으로만 인정(기존 규칙).

## 3. 실행 순서 (S3 바로 뒤에 이어 붙임)

전제: S2·S3 끝(c2test·차단 규칙·S3 상태), A1 의 저장소가 이 문서가 들어간 main 커밋, 재부팅 필요 표시 없음. 실행 묶음은 S2·S3 와 같은
서명 승인 기록(스크립트 해시·호스트 지문·단계 목록·1시간 시간창)을 요구하고, 모든 변경 전에 journal 을 남긴다.

| 단계 | 하는 일 | 서버 변경 | 통과 기준 | 승인 |
|---|---|---|---|---|
| E0 | 읽기 전용 전제 점검 | 없음 | S3 끝·SHA 같음·흔적 없음 | 세션 승인에 포함 |
| E1 | 사실 없이 6종 실행(c2test 샌드박스, 외부 차단) | 자료 폴더·결과 파일만 | anchor = PASS, 나머지 5개 = NOT_RUN. 어긋나면 멈춤 | S3 와 같은 등급(합성 자료만) |
| E2 | 경보 예약 설치: 계정 hq-c3·`/var/lib/hq-c3/alerts`·유닛 3개(템플릿 그대로)·타이머 켜기·훈련 1회 | **서비스 설치**(예약 1개, 외부 연결 없음) | 설치본 = 템플릿, 타이머 켜짐 | **🔴 별도 서명 승인**(운영 예약 추가) |
| E2CHK | 타이머 첫 발화 확인(읽기) | 없음 | 발화 시각 있음 | — |
| E3 | 사실 수집(hq-c3, 읽기만) → migrate·sidefx·sign 을 `--facts` 로 재실행 | 사실 파일 폴더만 | migrate-facts = PASS, sidefx·sign = NOT_RUN(실행기 없음). 어긋나면 멈춤 | 새 서명 기록(같은 등급). 승인 시간창이 1시간 한도라 E2 와 한 기록에 넣으면 첫 정각 발화를 못 기다릴 수 있음 → E3 는 발화 확인(E2CHK) 뒤 따로 |
| 결과 | 결과 파일·사실 파일을 보관함에 올림 → 대표 PC `approve.py attest` → `c2_host.py record` 로 stages.json 기록 | — | `gates.py` 가 anchor·migrate 를 실제 PASS 로 셈 | attest 는 대표 |

E 단계는 C2 단계 승인(`stages.json` C2.approval)과 환경 지문 등록 뒤에만 증거가 된다(기존 규칙). anchor 는 합성 큐에서 복원 자체 감지를
실측하는 것이라 C2 환경에서 그대로 실제 PASS 가 된다. 운영 큐에 기준점을 쓰는 일(adopt_anchor, `docs/ANCHOR_ADOPT_DESIGN.md`)은 별도 S 승인이고 이 문서 밖.

## 4. 되돌리기

- `RB4 --apply`: E journal 역순으로 E 가 만든 것만 지운다(타이머 끄기·유닛 3개 삭제·daemon-reload·`/var/lib/hq-c3`·사실 폴더·계정 hq-c3·E 자료 폴더·E 결과 파일).
  타이머 기록(`/var/lib/systemd/timers/stamp-*`)과 실패 상태도 정리한다. 모르는 journal 줄·E 밖 경로·`/var/lib/hq-c3` 안에 E 가 만들지 않은 것(alerts 밖)이 있으면 지우지 않고 멈춘다(운영 자료 보호). 만료된 승인 기록으로도 복구는 된다(복구가 시간창에 막히면 안 됨).
- S2·S3 변경은 그쪽 RB·RB3 로. RB4 는 S3 상태를 건드리지 않는다.
- 결과가 FAIL 이면 지우지 않고 보관함에 올린 뒤 원인 수정 → 새 결과로 `replaces`(기존 규칙). 경보 예약은 끄기만 해도 운영 영향 0(A1 에 운영 업무 없음).
- 비용: 0원(계정·파일·systemd 예약만, 볼륨·네트워크·유료 호출 없음).

## 5. 남은 일: C3-0 그림자 실행기 (E4 의 선행, 별도 과제)

sidefx·single·sign·store 를 PASS 로 바꾸려면 A1 에 '운영 실행기'가 있어야 한다. 새 기능이 아니라 기존 부품(`hq_core` Hub·`dashboard/ledger.py`·
`hq_core/glue.py`·`signed_log`) 을 서비스 하나로 묶는 연결이다. 결정이 필요한 점 3개:

1. **원장 claim 의 승인 근거**: `ledger.claim` 은 원장 안의 승인 줄을 요구한다. A1 원장(`/var/lib/hq-c3/ledger.jsonl`)에 그 줄을 누가 쓰나 — 추천 = 그림자 작업 전용
   승인 1줄(대표 서명, 작업 종류·건수·기간 한정), 실제 부서 업무는 C3 서명 승인 뒤.
2. **서명 저장의 서명자 키 위치**: 장부 정정·교훈 정정 서명은 승인자 키가 필요한데 서버에 승인 키를 두지 않는다(C2 keys). 추천 = 서명은 대표 PC 에서 만들고
   서버는 검증·덧붙이기만(지금 approve.py attest 와 같은 방식). chain_key·머리 기록 위치(머리는 Micro 사본) 결정 포함.
3. **그림자 작업 내용**: 외부 부작용 0 인 결정론 작업(예: 큐 자체 점검·합성 리플레이 1건) — 증권사 리플레이(C3 첫 부서)와 같은 코드 경로를 쓰되 결과는 기록만.
4. **계정 분리**: 실행기 계정을 경보·수집 계정과 따로 둘지(R3 가 같은 계정 프로세스까지 막게). 추천 = 분리(`hq-c3-run`), 그때 R3·수집 계정 기준을 같은 PR 에서 맞춤. RB4 는 E4 전에 운영 자료를 지우지 않게 범위를 다시 나눔.

이 4개가 정해지면 `deploy/a1/hq-c3-runner.service` 템플릿과 실행기 진입점을 추가하고(A등급), 설치는 E2 와 같은 방식의 별도 서명 승인(E4)으로 한다.
기준(R1~R5·저장 사실)은 이 문서 2절 그대로 — 실행기에 맞춰 낮추지 않는다.

## 6. 근거

- 판정 코드 `tools/c3_facts.py`, 연결 `tools/c2_host.py`(`--facts`, 5종), 예약 템플릿 `deploy/a1/`, 경보 함수 `dashboard/watchdog.py --no-data`
- 합성 시험 `tests/test_c3_facts.py`(진짜 접착 함수로 돌린 큐·원장 위 R5, 사실별 FAIL 경우, 잘못된 사실 파일, 키 파일 안 읽음, 종류 연결)
- 서버 실행 묶음·합성 시험(비공개 프로젝트 파일): `proto/a1-c3-entry-1217/a1_c3_entry.sh`·`test_a1_c3_entry.sh`
