# 후속 확인·계량 시제품 (격리)

만든 뒤 "실제로 도는지 확인하겠다"는 약속이 안 닫히고, 개입·대기·왕복 시간을 재는 수단이 없던 빈틈을 메우는 읽기 전용 도구 6개다.
전부 격리 시제품이다: 예약·워크플로·대시보드 화면에 연결돼 있지 않고, 어떤 출력도 승인·실행의 근거가 아니다 (effect=none).

| 파일 | 하는 일 | 읽는 것 |
|---|---|---|
| `promises.py` + `promises.json` | 확인 약속 장부. 기한이 지나면 근거로만 PASS·FAIL·OVERDUE·UNKNOWN 판정, 로드맵의 미등록 '확인' 줄 찾기 | 장부, PR 머지 여부(gh), 옆 폴더 파일, roadmap.md |
| `intervention.py` | 대표 개입 계량. 주별 결정 건수·정정·카드·평일 낮(참고용) 결정·기록 지연 | 보관함 decisions/*.jsonl (건수·시각만) |
| `pr_aging.py` | 열린 PR 나이·멈춘 날·대체·선행 → 권고(닫기 후보·검토·대기·유지) | 열린 PR 목록(gh) |
| `canary.py` | 지시 경로 카나리아 판정(PASS·LATE·MISSING·WRONG·WAIT)·다음 시험 지시 계획(쓰지 않음). 설계 `docs/ORDER_CANARY_DESIGN.md` | 보관함 orders.jsonl |
| `manuals.py` + `manuals.json` | 반복 업무 매뉴얼의 '증명 칸'(문서 안 ```proof 블록) 형식 검사와 증거 판정. 약속 장부 probe `manual_proof` 가 이걸 불러 PASS·FAIL 판정 | 매뉴얼 문서 5개, PR·CI(gh), 옆 폴더 파일 |
| `gpt_roundtrip.py` | GPT 요청 → 회신 시간·무응답·만료 칸 없는 요청 | 보관함 reports/*.md 블록 머리, git 기록 |

## 장부 고치는 법 (promises.json)
- 한 줄: `id`(소문자·숫자·`-`) · `what`(확인할 사실 하나) · `due`(YYYY-MM-DD, KST) · `probe` · `source`(근거 위치, 로드맵 줄이면 `roadmap:` + 줄 글 앞부분).
- `probe.kind`: `pr_merged`(repo·number) · `file_exists`(repo·path, 옆 폴더 기준) · `manual`.
- 닫기: `closed: {verdict: PASS|FAIL, at: YYYY-MM-DD, evidence: 근거 위치}`. 근거 없이 닫지 않는다. 근거를 찾다가 못 찾은 약속은 `FAIL` 로 닫고 evidence 를 '확인 못 함: 사유' 로 시작한다 (근거가 반대인 경우와 구분).
- probe 가 약속의 일부만 확인하면 `what` 을 그 범위로 좁혀 적는다 (넓은 약속을 좁은 근거로 PASS 처리하지 않음).
- 고친 뒤 `python prototype/followup/promises.py check`.

## 매뉴얼 증명 칸 (manuals.py)
- 매뉴얼 = 프로세스(문서 본문) · 도구(`tools` 경로) · 증명(`proofs`). 문서 안 ```proof 블록에 JSON 으로 고정한다. 등록은 `manuals.json`. 기존 문서에는 증명 칸만 덧붙였고 절차·규칙은 안 바꿨다.
- 증거 종류 7개: `pr_merged` · `file_exists` · `ci_green` · `result_pass`(결과 파일 result=PASS) · `sha_equals`(파일 지문) · `jsonl_last`(줄 묶음의 마지막 줄 값) · `jsonl_has`(줄 존재). 말로 닫는 종류는 없다.
- 장부에서 쓰기: `"probe": {"kind": "manual_proof", "manual": "pr-close", "params": {"repo": "ai-hq", "pr": 437, "sha": "…"}, "only": ["merged"]}`. `only` 를 빼면 그 매뉴얼 증거 전부가 PASS 여야 PASS. params 글은 `[\w./-]` 만, sha·pr 는 모양 검사.
- 판정: 전부 확인=PASS · 근거가 반대(CI 실패·결과 FAIL·지문 다름·줄 값 다름)=FAIL(기한 전이라도) · 없음=기한 전 WAIT/뒤 OVERDUE · 조회 실패=UNKNOWN.
- 검사: `python prototype/followup/manuals.py check` · 시험 `python -m unittest tests.test_manuals`.

## 알려진 한계
- `intervention.py`: 요청 → 결정 대기 시간은 결정 줄에 `requested_at`(요청 카드·메시지 시각, UTC) 칸이 있는 줄만 잰다. 12-22 전 줄에는 칸이 없어 그 구간은 UNKNOWN. 기록에 안 옮겨진 채팅 결정은 안 세진다.
- `pr_aging.py`: 갱신 시각은 댓글·본문 수정만으로도 바뀐다. 내용이 낡았는지는 못 본다.
- `canary.py`: 시험 지시를 실제로 넣는 쪽은 없다(운영 연결 전). 처리 구간만 본다.
- `gpt_roundtrip.py`: 시각은 파일이 보관함 main 에 들어온 때다. 얕은 복제에서는 전부 모름이 된다.

운영 연결(예약·대시보드 칸)은 별도 승인 뒤다. 시험: `python -m unittest tests.test_followup`.
