# hq 지시 접수 Worker (`edge/hq-order`)

hq 사이트의 **보내기** → `POST /api/order` (같은 출처, Cloudflare Access 뒤) → 비공개 보관함 `ai-hq-inbox` 에 `[지시] …` 이슈 1개.
만든 직후 Claude 예약 작업의 API 트리거(`/fire`, 글 = `issue <번호>` 한 줄)를 한 번 불러 바로 깨우고, 그 작업(`dashboard/지시처리.md` 9절)이 처리해 같은 이슈에 답한다. 깨우기 실패·미설정이면 정기 회차가 처리.
hq 화면은 보낸 뒤 그 이슈 하나만 `GET /api/order/status?issue=N` 으로 5초마다 묻고(최대 15분), 닫히거나 답이 오면 그 자리에 답을 보여 준다. 이 경로가 없으면(404) 묻기를 멈추고 기존 안내(GitHub 이슈·다음 회차) 그대로.

## 하는 일 / 안 하는 일
- 한다: Access JWT 직접 검증(RS256·iss·aud·exp·nbf·본인 메일) → 출처·헤더 확인(CSRF) → 글 검사 → GitHub 에서 최근 지시 수 세기(1시간 5개·열린 10개 상한) → 이슈 만들기.
- 상태 읽기: 같은 출처(Sec-Fetch-Site same-origin)·`X-HQ-Order: 1`·Access JWT 확인 뒤, 주인이 쓴 `[지시]` 이슈만 상태(open/closed)와 주인의 회신 댓글(`**상태** · \`id\`` 첫 줄) 하나를 돌려줌(답 4000자 상한). 다른 이슈는 404.
- 깨우기: 새 이슈일 때만 `/fire` 1번(같은 요청 id 재전송은 안 부름), 주소는 `api.anthropic.com/v1/claude_code/routines/trig_…/fire` 모양만 허용, 지시 글은 보내지 않음.
- 안 한다: 댓글·닫기·머지·워크플로 실행·Claude 모델 호출(Messages API, 종량제 금지). 요청 글을 로그에 남기지 않음(observability 끔).
- Access 통과·이슈 생성은 **승인 근거가 아니다.** 돈·삭제·공개·비밀값·권한 지시는 처리 쪽에서 승인 요청(need)으로만.

## 비용 (Cloudflare Workers Free, 공식 문서 12-13 확인)
- 하루 10만 요청·요청당 CPU 10ms·하위 요청 50. 넘으면 **1027 오류**(라우트 fail closed 면 오류 화면), Free 플랜엔 사용량 과금 항목이 없다.
- 이 Worker 는 요청당 하위 요청 최대 5번(보내기: 인증서 1시간 캐시·최근 목록 1·열린 목록 1·생성 1·깨우기 1 / 상태: 인증서·이슈 1·댓글 1). 상태 묻기는 지시 1건에 최대 180회(5초×15분) = 하루 10만 요청 한도에 비하면 작음.
- KV·D1·R2·Durable Objects·Rate Limiting 바인딩 안 씀(상한은 GitHub 목록으로 셈 = 전 세계 공통).

## 설정 (승인 뒤 사용자가 Cloudflare 화면에서, wrangler 토큰 발급 없음)
1. GitHub fine-grained 토큰: Repository access = `ai-hq-inbox` 하나, Permissions = **Issues: Read and write** 만(Metadata 읽기는 자동), 만료 30일.
2. Workers & Pages → Create → Worker `hq-order` → 코드에 `worker.js` 붙여넣기 → Deploy.
3. Settings → Variables and Secrets: 일반 변수 `ALLOWED_ORIGIN`·`INBOX_REPO`·`OWNER_LOGIN`(위 wrangler.toml 값), 시크릿 `GH_TOKEN`·`OWNER_EMAIL`·`TEAM_DOMAIN`(https://<팀>.cloudflareaccess.com)·`POLICY_AUD`(Access 앱 hq 의 AUD 태그)·`FIRE_URL`·`FIRE_TOKEN`(예약 작업 Edit → Trigger + → API 의 Fire URL·Generate token, 없으면 깨우기만 꺼짐). 깨우기 실행은 구독 사용량(크레딧 꺼짐이면 한도에서 거절, 과금 없음).
4. Settings → Domains & Routes: `workers.dev`·Preview URLs 끄기, Route `hq.leeyeomblockforge.dev/api/order`, `hq.leeyeomblockforge.dev/api/order/status*`, `hq.leeyeomblockforge.dev/api/decision` 세 개 추가(모두 실패 모드 **Fail closed**). 상태만 와일드카드인 이유: Route 는 `?issue=` 쿼리가 붙은 주소를 정확 일치로 못 잡는다(12-15 실측, 사용자 승인). Worker 는 정확한 경로만 받고 나머지는 404.
5. 확인: hq 에서 시험 지시 1건 → 이슈 생성·답·닫힘. 로그아웃 상태 `curl -X POST https://hq.leeyeomblockforge.dev/api/order` → Access 로그인으로 막힘. `curl https://hq.leeyeomblockforge.dev/api/order/status?issue=1` 도 같음.

## 되돌리기
깨우기만: 예약 작업 API 토큰 Delete token 또는 시크릿 FIRE_TOKEN 삭제. 전체: Route 삭제(즉시, 사이트는 GitHub 이슈 링크로 자동 대체) → Worker 삭제 → GitHub 토큰 Delete → 예약 작업 API 토큰 Delete.

## 시험
`node --test edge/hq-order/test_worker.mjs` (네트워크 없음, `tests/test_hq_order_worker.py` 가 CI 에서 부름)
