# 공식 스킬 저장소 수용 기록 (12-04)

대상은 Anthropic 공식 두 곳 `anthropics/skills`·`anthropics/knowledge-work-plugins` 만. 서드파티(openai·huggingface·microsoft 등)는 공급망 위험이라 제외(`rules/agent-security.md` 6). 외부 스킬은 설치하지 않고 좋은 아이디어만 아래에 직접 다시 썼다. 코드·문장 복사 없음. 두 저장소의 스크립트·훅·`.mcp.json` 을 읽었고, 스크립트는 한 개(데이터 문맥 추출 패키징)뿐이라 안 가져왔다. `.mcp.json` 은 외부 서비스 연결(Slack·Linear·Notion 등 OAuth)이라 전부 버렸다.

## 판정
| 스킬 | 판정 | 이유 |
|---|---|---|
| docx·pdf·pptx·xlsx·skill-creator·claude-api | 이미 있음 | 이 환경에 기본 탑재 |
| data/validate-data + statistical-analysis | 수용 | 아래 F. 백테스트·성적 보고에 직접 쓸모 |
| engineering/incident-response | 수용(일부) | 아래 G. 사후 정리(포스트모템) 틀 |
| engineering/deploy-checklist | 수용(일부) | 아래 H. 되돌리기 조건을 미리 적기 |
| operations/runbook | 수용(일부) | 아래 I. 서버·자동 작업 절차서 |
| operations/risk-assessment | 버림 | 이미 승인 규칙(`rules/approval.md`)이 위험·되돌리기를 요구 |
| engineering/debug | 버림 | 이미 저장소 규칙에 있음(재현→원인→가설 하나씩→재발 방지 시험) |
| engineering/testing-strategy·code-review·tech-debt·architecture·system-design·documentation·standup | 버림 | 이미 필수 시험·`/code-review`·기존 규칙과 겹침 |
| webapp-testing | 버림 | Playwright 이미 있음, 새 도우미 스크립트는 권한만 늘림 |
| discernment-nudge | 버림 | 답 끝에 꼬리 질문 붙이기 = 사족 금지 지시와 충돌 |
| doc-coauthoring·internal-comms | 버림 | 반복 질문 흐름이라 "묻지 말고 실행"과 충돌, 보고 틀은 `rules/report.md` 에 있음 |
| frontend-design·canvas-design·theme-factory·brand-guidelines·algorithmic-art·slack-gif-creator·web-artifacts-builder·mcp-builder | 버림 | 화면은 12-03 규칙 E 로 충분, 나머지는 쓸 곳 없음 |
| finance(결산·감사·SOX)·legal·sales·marketing·HR·bio 등 | 버림 | 회계·영업 업무용, 본사 일 아님. 연결 서비스도 유료·OAuth |

## F. 분석·성적 보고 검수 (validate-data)
백테스트·성적·비용 분석을 사용자에게 보고하기 전 아래를 한 번 훑는다. 걸리는 게 있으면 보고에 한 줄로 적는다(`(미확인)` 규칙과 같이).
1. **빠진 쪽**: "이 자료에 없는 건 누구인가"(생존편향 — 현재 지수 종목만 쓰면 망한 종목이 빠짐).
2. **미래 정보**: 판단 시점에 몰랐을 값을 썼는가(룩어헤드). AI 판단은 학습 마감 이후만 공식(기존 규칙).
3. **기간**: 끝나지 않은 기간을 끝난 기간과 비교하지 않았는가. 기준·정의를 중간에 바꾸지 않았는가.
4. **표본 수**: 건수를 항상 같이 적고, 적으면 "결론 아님"으로 쓴다. 평균과 중앙값을 같이 본다(둘이 크게 다르면 한쪽으로 쏠림).
5. **합 검산**: 소계 합 = 총계, 비율 합 ≈ 100%, 핵심 숫자 하나는 다른 경로로 다시 계산. 평균의 평균 금지(원자료에서 다시 계산).
6. **결과로 나눈 집단 금지**: 성과가 좋은 것만 모아 "성과가 좋다"고 하지 않는다. 사후에 고른 기간·종목(체리피킹)도 같다.
7. **시간대**: 시각은 한 기준으로 맞춘다(보고는 KST, 시장 자료는 ET·UTC 표기).
- 판정은 3단계로 짧게: 그대로 공유 / 주의점 달고 공유 / 고쳐서 다시. 기존 '기준은 결과 전에 문서로 고정'이 우선이다.

## G. 사고 사후 정리 (incident-response 아이디어)
운영 사고(자동 작업 실패·돈·비밀값·공개 유출·서버 중단)가 끝나면 `ai-hq-inbox` `reports/YYYY-MM-DD-postmortem-주제.md` 에 남긴다(기존 수집 규칙에 걸림). 사람 탓 없이 시스템 원인만.
- 틀: 무슨 일(영향·기간) / 시간순 기록(KST) / 근본 원인(왜를 5번까지) / 한 일 / 재발 방지(시험·가드 1개 이상, 맡을 부서) / 아직 모르는 것.
- 심각도는 해당 시 붙인다: 1 전체 중단·돈·비밀값, 2 주요 기능 저하, 3 일부, 4 사소. 1·2 만 사후 정리를 쓴다.
- 비밀값이 본문에 들어가면 안 된다(`rules/agent-security.md`).

## H. 되돌리기 조건을 미리 (deploy-checklist 아이디어)
실전 동작이 바뀌는 4단계 PR 본문에 "되돌리기 조건"을 미리 한 줄 적는다: 어떤 신호가 보이면(예: 실행 실패 N회, 비용 한도 근접) 되돌리기 PR 을 연다. 정하지 않고 머지하지 않는다. 승인 요청의 '되돌리기'(`rules/approval.md`)를 구체화하는 것이라 새 승인 단계는 없다.

## I. 절차서 (runbook 아이디어)
반복하는 운영 일(토큰 교체·서버 복구·예약 작업 재가동)은 정확한 명령·기대 결과·실패 시 할 일·되돌리기를 한 장으로 둔다(`docs/` 또는 그 부서 저장소 `docs/`). "스크립트를 돌린다" 같은 말 대신 실제 명령을 쓴다. 이미 있는 문서가 있으면 새로 만들지 않고 고친다. 새로 만드는 건 필요가 생겼을 때만.
