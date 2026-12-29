# A1 박동 감시 외부 호출기 (`edge/a1-tick`) — 초안, 배포 전

GitHub 예약(`schedule`) 실행이 이 계정 공개 저장소에서 하루 3번 안팎으로만 떠서(실측 12-30) `hq-a1-watch` 15분 감시가 실제로는 평균 6시간에 한 번 돈다. 이 Worker 가 15분마다 감시를 깨운다.

## 하는 일 / 안 하는 일
- 한다: Cron Trigger(15분)마다 `hq-a1-watch` 를 `workflow_dispatch` 로 1번 실행. 입력 `slot`(UTC 15분 칸)·`sig`(HMAC-SHA256(TICK_KEY, `a1-tick|`+slot)).
- 안 한다: 웹 요청 처리(주소 없음), 다른 워크플로 실행, 쓰기 외 API, 로그에 값 남기기.
- 워크플로 쪽 `외부 호출 확인` 단계(`tools/a1_tick_verify.py`)가 서명·칸(-5~+20분)을 확인한다. 어긋나면 실행이 실패로 끝나고 정상 구간에 안 셈 → 토큰을 가진 쪽(Claude 세션 포함)도 TICK_KEY 가 없으면 '정상 실행'을 만들 수 없다.

## 설정 (대표 승인 뒤, Cloudflare·GitHub 화면에서, wrangler 토큰 없음)
1. GitHub fine-grained 토큰: Repository = `ai-hq` 하나, Permissions = **Actions: Read and write** 만, 만료 2027-03-29. (기존 `cron-dispatch` 토큰과 별개)
2. 임의 서명키 TICK_KEY(32바이트 이상 무작위)를 만들어 GitHub 시크릿 `HQ_A1_TICK_KEY`(ai-hq)와 Worker 시크릿 `TICK_KEY` 양쪽에 같은 값으로.
3. Workers & Pages → Create → Worker `hq-a1-tick` → `worker.js` 붙여넣기 → Deploy → Triggers 에 Cron `7,22,37,52 * * * *`, 시크릿 `GH_TOKEN`·`TICK_KEY`.
4. 확인: Actions 에서 `tick <칸>` 이름의 실행이 15분마다 성공, 서명을 틀리게 보낸 수동 실행은 `외부 호출 확인` 단계에서 실패.

## 되돌리기
Worker 삭제(또는 Cron 삭제) → GitHub 토큰 Delete → 시크릿 2개 삭제. 감시 워크플로는 예약(schedule)만으로 돌던 원래대로 남는다.

## 시험
`node --test edge/a1-tick/test_worker.mjs` (네트워크 없음), `python -m unittest tests.test_a1_tick`.
