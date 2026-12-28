# C3 종료 4관문 증거 기준 v1 (2026-12-26 고정)

> 대상: G-P5-EVIDENCE · G-P5-BLAME · G-P5-BACKOFF · G-P6-TIME (`registry/stages.json` 의 `C3.exit/real`). 도구 `tools/c3_exit_proof.py`, 기준선 `registry/c3_exit_baseline.json`.
> 이 문서는 형식과 판정 규칙만 적는다. **건수 기준(몇 건이면 충분한가)·실제 자료·일정은 비공개**다. S등급: GPT 검토와 대표 승인 전에는 실제 증거로 쓰지 않는다.

## `side` 의 뜻 (GPT 2회차 확정, 12-29)
- `side` 는 **실행 위치가 아니라**, 같은 실행기(`runner`) 안에서 같은 업무 묶음을 따로 관측·보고한 **인증된 Hub 부서(독립 보고 주체)** 다. 실행 위치(A1 서버 대 GitHub Actions)는 이미 묶음 키의 `runner` 가 가른다. 위치 간 독립 관측을 증거로 쓰려면 별도 증거 종류로 새로 설계한다(양쪽이 같은 입력·모델·제한을 실제로 공유했다는 실행 식별자와 양쪽 감사 결박 필요) — 이 관문에는 없다.
- 허용 주체는 기준선 `evidence_sides` 목록의 id 만이다: `registry/units.yaml` 의 정식 부서 id, 별칭 금지, 서로 상하 관계(예 `securities` 와 `securities.chart`) 금지, 2개 이상. 목록을 바꾸는 것은 기준선 변경이다(`criteria_version` 올림·새 날짜, 옛 자료는 옛 버전으로 판정).
- 각 행은 `audit_id` 가 가리키는 감사 줄의 주체를 `audit_subject` 로, 그 줄의 원본 해시를 `audit_sha256` 으로 싣는다(수집기가 감사 줄에서 그대로 옮김). 도구는 `side` 가 허용 주체이고 `audit_subject` 와 같고 해시 형식·유일성이 맞는지만 본다. **도구는 감사 DB 를 열지 않는다**: 수집기가 옮긴 값이 실제 감사 줄(주체·해시)과 같은지는 대표 `attest` 가 원본 감사 줄과 대조해 확인한다(결과 `limits` 에 적힘).
- attest 체크리스트(대표): 결과의 쓰인 모든 행(원본·사용 둘 다)에 대해 `audit_id` 로 원본 감사 줄을 열어 ① 주체가 `audit_subject`·`side` 와 같은지 ② 줄 원본 해시가 `audit_sha256` 과 같은지 대조한다. 한 행이라도 다르면 서명하지 않는다. 더 강한 안(수집기가 원본 감사 줄을 사실 파일에 같이 싣고 도구가 해시를 직접 계산)은 수집기 쪽 변경이라 서버 종단 시험 때 설계한다.
- 기준선 버전: `evidence_sides` 는 증거가 하나도 모이기 전(합성 도구 단계, 기준선 효력 12-26 이후 실자료 0건)에 v1 에 추가했다. 이 예외는 실자료가 생기기 전에만 허용되며, 이후 목록을 바꾸면 `criteria_version` 을 올린다.
- 아직 안 되는 것(NOT_RUN): 그림자 실행기가 두 부서 이상을 거쳐 이 칸을 실제로 남기는 종단 시험(현재 그림자 실행기는 부서 1개 `c3shadow` 라 자연 증거를 못 채움), 통제 주입 훈련 추출기(#493 의 `tools/c3_exit_drill.py`, 이 가지에는 아직 없음)가 side 에 큐의 부서 이름을 그대로 쓰면 허용 id 와 맞춰야 하고 `audit_subject`·`audit_sha256` 도 실어야 함.

## 고정 규칙
- 기준선(`c3_exit_baseline.json`)의 `effective_at` 전 자료는 증거로 안 쓴다(예행 연습 자료 포함). 기준을 바꾸려면 `criteria_version` 을 올리고 새 날짜로 새 파일을 만든다. 옛 버전 기준으로 모은 자료는 옛 버전으로 판정한다. 기준 커밋(`--commit`)은 병합된 기준 가지(`origin/main` 또는 `main`)의 계보 안에 있고, 그 커밋의 기준선 파일이 가지 끝의 기준선과 바이트 단위로 같아야 한다(옆 가지·느슨한 옛 값·없는 커밋은 거부, 확인할 가지가 없어도 거부). 기준선을 바꾸면 옛 증거는 다시 받아야 한다.
- 건수 기준은 코드·이 저장소에 없다. 대표가 자료를 보기 전에 정해 비공개 `params`(결과 파일에 그대로 남음)에 적고, `params.decided_at` 이 기준선 `effective_at` 보다 이르거나 가장 이른 자료보다 늦거나 값이 없으면 PASS 가 안 된다(청구서 TIME 은 과거 청구서를 쓰므로 자료 앞 순서 검사만 뺀다). **`params.decision` = 대표 결정 원장(`ai-hq-inbox/decisions/*.jsonl`) 한 줄의 id·줄 해시이고, 그 줄의 `at` 이 `decided_at` 과 같고 `c3_exit_params_sha256`(params 에서 decision 칸을 뺀 정규화 JSON 의 sha256)이 같아야 한다.** 결정 줄이 없거나 숫자를 바꾸면 PASS 가 안 된다.
- 사실 파일(JSON 행 목록)이 실제 실행기·청구서에서 나왔다는 것은 기계가 모른다. 결과 파일을 대표가 `attest` 서명할 때만 증거가 된다. 판정기(`dashboard/gates.py`)는 결과 옆에 보존한 사실 파일·기준선·params·결정 원장으로 판정을 다시 계산해 결과와 같을 때만 받는다.
- 사실 파일에 `source` 가 있어야 한다(BLAME·BACKOFF): `natural`(자연 장애) 또는 `controlled_injection`(승인된 통제 주입 훈련, `injection_ref` 필수). `injection_ref` 는 대표 결정 원장의 대표 줄 id 여야 한다. 주입 증거는 Hub 를 실제로 통과한 기록이어야 한다(GPT 1회차 판정). 결과에 출처가 그대로 남는다.

## 관문별 판정 (PASS / FAIL / NOT_RUN)
| 관문 | PASS | FAIL | NOT_RUN(결과 파일 안 만듦) |
|---|---|---|---|
| G-P5-EVIDENCE | 같은 묶음(업무 종류·모델 버전·실행기·입력 규모·제한 시간)끼리만 **서로 다른 주체(`side`)** 의 성공을 증거로 쓴 기록이 기준 건수 이상(원본 1건 = 증거 1건, 원본은 사용 기록보다 먼저, 모든 기록에 `side`·감사 ID `audit_id`·감사 줄 주체 `audit_subject`(= `side`)·감사 줄 원본 해시 `audit_sha256`(중복 불가), `side` 는 기준선 허용 주체 목록 안에서만), 증거 쌍이 쓰인 묶음이 2개 이상 | 묶음이 다른 쌍이 증거로 쓰임, 같은 주체 성공을 증거로 씀, side 가 허용 주체 목록에 없음(임의 문자열·별칭·옛 이름·상하 관계 부서), side 가 감사 줄 주체와 다름, 감사 줄 해시 없음·중복, 증거 원본이 없거나 자기 자신·성공 기록이 아님·더 늦음, 한 원본을 여러 번 씀, 기록 id·감사 ID 중복, side 없음 | 증거 쌍이 쓰인 묶음이 2개 미만(증거와 무관한 묶음은 세지 않음), 증거 사용이 기준 건수 미만 |
| G-P5-BLAME | 실제 실패가 기준 건수 이상이고, **신고한 귀책이 원자료(직전 10분의 `unit_outcomes` 행·상태·사유)에서 `hq_core/connect.py` 의 분류를 다시 계산한 결과와 같음**, 부서 격리는 UNIT 연속 실패(+거부된 보고 `refused_audit_ids`) 3회 이상일 때만(격리 감사 ID 필수), 자기 신고 `worker_lost`·`hq_refused`·`control` 은 각각 `worker_state_audit_id`·`refusal_audit_id`·`kill_audit_id` 에 묶이고 `outcome_id` 는 중간 누락 없이 연속(앞부분이 잘렸으면 첫 기록과 창 10분 이상 떨어진 실패만 인정), UNKNOWN 외 실제 분류가 1건 이상 | 신고 귀책이 재계산과 다름, 모르는 유형, 근거 없는 격리, 격리 안 했는데 격리 감사 ID, 기록 형식 오류 | 실패 사건 없음/기준 미만, UNKNOWN 만 있음(약한 증거로 보존만) |
| G-P5-BACKOFF | 자원별로 재개방 번호가 1부터 이어지고, 쿨다운이 정확히 첫 쿨다운×2^k(상한 1시간), **`until_ms` = `at_ms` + 쿨다운, 다음 재개방이 직전 해제 예정 시각 뒤**(실제 경과), 6시간 창 안에서 4번째부터 매 재개방에 `circuit_escalate` 감사 ID(해당 circuit 감사 직전, 직전 재개방 감사 뒤)가 있고 그 전엔 없음 | 쿨다운 규칙 위반, 쿨다운 끝나기 전 재개방, 감사가 4번째부터 매번 없거나 일찍 발생, 번호 건너뜀·시각·감사 ID 거꾸로 | 4번째까지 안 감, 재개방이 6시간 창 밖에 퍼짐, 사건 없음 |
| G-P6-TIME | 실제 청구서가 기준 건수 이상이고 공급자·계정·청구서 ID·**원본 해시(`source_sha256`)**·`billing_period`·`cash_at` 와 예약·사용·정산·결제 시각이 보존되며, 달이 갈리는 사례는 **항목(`items`)의 합 = 청구 합계이고 사용 달 항목이 있음(재계산)** | 필드·시각 누락, 항목·합계 없음, 달이 갈렸는데 재계산이 안 맞음, 신고한 `reconciled` 가 재계산과 다름, 같은 청구서 중복 | 청구서 없음/기준 미만, 달이 갈리는 사례 없음 |

상수(6시간 창·상한 1시간·4번째 escalate·귀책 유형·귀책 판정 창 10분·격리 연속 3회)는 기준선에 있고 시험이 `hq_core/connect.py` 값과 같은지 확인한다. 이식한 분류 함수(`attribute`)는 실제 Hub 가 낸 기록과 같은 결과를 내는지 시험이 대조한다(TASK·UNIT·UNKNOWN 은 실제 Hub 로 대조, RESOURCE·EXECUTOR·CONTROL 은 규칙 시험만: 단일 실행기·자원 Hub 시험 구성의 한계).

## 사용
```
python tools/c3_exit_proof.py collect --kind blame --facts F.json --params P.json --commit <40자> --out <보관함 밖 새 파일> [--decisions <결정 원장 폴더>]
python tools/c3_exit_proof.py record --result ai-hq-inbox/<경로> --env-name <이름> --gate G-P5-BLAME
```
사실 파일 형식: `{"contract": "hq.c3.exit.facts.v2", "kind": "c3_blame", "env_fingerprint": <64자>, "source": "natural|controlled_injection", "rows": [...]}`. 행 모양은 `tools/c3_exit_proof.py` `_rule`·`attribute` 와 `tests/test_c3_exit_proof.py` 참고(BLAME·BACKOFF 시각은 정수 밀리초 `at_ms`).

## 한계
- 이 도구는 합성 자료로만 시험했다. 실제 그림자 실행기가 사실 파일에 필요한 칸(감사 ID·side·상태·사유·청구서 항목)을 실제로 남기는지는 서버 시험 전까지 NOT_RUN.
- 사실 파일의 감사 ID·원본 해시는 추적용이다: 이 도구가 서버 감사 DB 나 청구서 원본을 직접 열어 보지 않는다. 창 안 기록이 빠짐없는지도 수집기와 attest 가 보증한다.
- 동시 실행 중이던 일이 쿨다운 안에 실패해 다시 연 경우는 BACKOFF 증거로 쓰지 않는다(FAIL).
- 실패 주입은 이 도구의 일이 아니다(별도 승인·별도 실행기, 결과에 출처 표시).

## 12-28 독립 검토 2차 반영
- `injection_ref` 는 결정 원장의 대표 줄 중 `kind: c3_exit_injection` 이고 `from_ms`·`to_ms`·`resources` 가 있는 줄만 인정한다. 줄의 `at` 이 첫 행보다 앞서야 하고, 모든 행이 그 시간·자원 범위 안이어야 한다. 대표의 다른 결정 줄로는 통과 못 한다.
- `worker_state_audit_id`·`refusal_audit_id` 의 원천 감사는 현재 hq_core 에 없다(서버 선행 과제). worker_lost·hq_refused 실패 행이 있으면 BLAME 은 NOT_RUN 이다. 그런 행 없이 다시 수집한다.
- 앞부분이 잘린 자료는 FAIL 이 아니라 NOT_RUN: 창 앞 10분을 포함해 다시 수집한다.
- 격리 연속 계산은 이전 행에 붙은 `refused_audit_ids` 도 센다.
- 한계: 결정 줄의 `actor`·`source_msg` 는 문자열 검사이며 진본은 대표 attest 서명이 보증한다.
