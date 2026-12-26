# C3 종료 4관문 증거 기준 v1 (2026-12-26 고정)

> 대상: G-P5-EVIDENCE · G-P5-BLAME · G-P5-BACKOFF · G-P6-TIME (`registry/stages.json` 의 `C3.exit/real`). 도구 `tools/c3_exit_proof.py`, 기준선 `registry/c3_exit_baseline.json`.
> 이 문서는 형식과 판정 규칙만 적는다. **건수 기준(몇 건이면 충분한가)·실제 자료·일정은 비공개**다. S등급: GPT 검토와 대표 승인 전에는 실제 증거로 쓰지 않는다.

## 고정 규칙
- 기준선(`c3_exit_baseline.json`)의 `effective_at` 전 자료는 증거로 안 쓴다(예행 연습 자료 포함). 기준을 바꾸려면 `criteria_version` 을 올리고 새 날짜로 새 파일을 만든다. 옛 버전 기준으로 모은 자료는 옛 버전으로 판정한다.
- 건수 기준은 코드·이 저장소에 없다. 대표가 자료를 보기 전에 정해 비공개 `params`(결과 파일에 그대로 남음)에 적고, `params.decided_at` 이 기준선 `effective_at` 보다 이르거나 가장 이른 자료보다 늦거나 값이 없으면 PASS 가 안 된다(청구서 TIME 은 과거 청구서를 쓰므로 자료 앞 순서 검사만 뺀다). 결정 시각은 자기 신고다.
- 사실 파일(JSON 행 목록)이 실제 실행기·청구서에서 나왔다는 것은 기계가 모른다. 결과 파일을 대표가 `attest` 서명할 때만 증거가 된다. 판정기(`dashboard/gates.py`)는 결과 옆에 보존한 사실 파일·기준선·params 로 판정을 다시 계산해 결과와 같을 때만 받는다.

## 관문별 판정 (PASS / FAIL / NOT_RUN)
| 관문 | PASS | FAIL | NOT_RUN(결과 파일 안 만듦) |
|---|---|---|---|
| G-P5-EVIDENCE | 같은 묶음(업무 종류·모델 버전·실행기·입력 규모·제한 시간)끼리만 '다른 쪽 성공' 증거로 쓴 기록이 기준 건수 이상(원본 1건 = 증거 1건, 원본은 사용 기록보다 먼저) | 묶음이 다른 쌍이 증거로 쓰임, 증거 원본이 없거나 자기 자신·성공 기록이 아님·더 늦음, 한 원본을 여러 번 씀, 기록 id 중복·ok 가 참거짓이 아님 | 묶음이 1개뿐, 증거 사용이 기준 건수 미만 |
| G-P5-BLAME | 실제 실패(기록 id 유일)가 기준 건수 이상이고 전부 `hq_core/connect.py` 의 귀책 유형(`BLAMES`)으로 분류, RESOURCE·UNKNOWN 이 부서 격리로 이어지지 않음(격리 여부를 기록하지 않았으면 통과 아님) | 분류 없음·모르는 유형, 잘못된 격리 | 실패 사건 없음/기준 미만 |
| G-P5-BACKOFF | 재개방 번호가 1부터 이어지고, 쿨다운이 정확히 첫 쿨다운×2^k(상한 1시간), 시각이 번호 순서대로 늘고, 6시간 창 안에서 4번째부터 매 재개방에 `circuit_escalate` 감사가 있고 그 전엔 없음 | 쿨다운 규칙 위반, 감사가 4번째부터 매번 없거나 일찍 발생, 번호 건너뜀·시각 거꾸로 | 4번째까지 안 감, 재개방이 6시간 창 밖에 퍼짐, 사건 없음 |
| G-P6-TIME | 실제 청구서가 기준 건수 이상이고 `billing_period`·`cash_at` 와 예약·사용·정산·결제 시각이 보존되며, 달이 갈리는 사례가 있으면 `reconciled` 가 참이고 `reconciled_note` 가 있음(시각은 ISO 형식, 청구서 id 유일) | 필드·시각 누락, 달이 갈렸는데 대조 없음 | 청구서 없음/기준 미만, 달이 갈리는 사례 없음 |
상수(6시간 창·상한 1시간·4번째 escalate·귀책 유형)는 기준선에 있고 시험이 `hq_core/connect.py` 값과 같은지 확인한다.

## 사용
```
python tools/c3_exit_proof.py collect --kind blame --facts F.json --params P.json --commit <40자> --out <보관함 밖 새 파일>
python tools/c3_exit_proof.py record --result ai-hq-inbox/<경로> --env-name <이름> --gate G-P5-BLAME
```
사실 파일 형식: `{"contract": "hq.c3.exit.facts.v1", "kind": "c3_blame", "env_fingerprint": <64자>, "rows": [...]}`. 행 모양은 `tools/c3_exit_proof.py` `_rule` 과 `tests/test_c3_exit_proof.py` 참고.

## 한계
- 이 도구는 합성 자료로만 시험했다. 실제 그림자 실행기가 사실 파일에 필요한 칸을 남기는지는 서버 시험 전까지 NOT_RUN.
- 실패 주입은 이 도구의 일이 아니다(별도 승인·별도 실행기).
