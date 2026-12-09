# 결정론적 지시·승인 기록 경로 설계 (2026-12-10, 설계만, 구현은 A4 #167 머지 뒤)

근거: 사용자 12-10 결정(원장 UNKNOWN 인정 + 수동 명령 비의존 설계, 원문 cmsg_011KNf4YMzqt3h8gs45bJ8CPTvoudAbbDnxypgNhUexVsC §6), `docs/LEDGER_STOP_ANALYSIS_2026-12-10.md`.

## 문제
채팅 지시·승인 기록이 `ledger.py order/approve` 를 **AI 가 기억해서 호출**해야 생긴다. 12-09 이후 호출 0건 (실측). 호출 누락 = 기록 없음, 누락 자체도 안 보임.

## 기록 두 종류 (분리 유지)
- **결정 기록** `ai-hq-inbox decisions/YYYY-MM.jsonl` (append-only, 형식 `decisions/README.md`, 12-10 수동 5건 기록 중, inbox PR #13): 사용자가 무엇을 판정했나. 권한을 만들지 않음.
- **승인 원장** `ledger.jsonl`: 실행 직전 claim 이 읽는 권한 근거. 결정 기록을 근거(`source_msg`)로 참조만 하고 합치지 않는다.
- 이번 결정 6건의 영속 기록은 위 decisions 쪽이 정본이다 (중복 기록 안 함).

## 설계 원칙 (새 엔진 X, 기존 ledger·hq-watcher·brief 재사용)
1. **원본에서 끌어온다**: 기록 근거는 AI 가 쓴 요약이 아니라 서버가 복사한 사용자 원문(`cited` 의 message id·시각·작성자). 스레드 시작 릴레이에 붙는 `cited` 항목은 기계가 읽을 수 있으므로 **스레드 시작 시 id 목록을 한 번에 `intake` 로 넘기면** 줄이 생긴다 (AI 의 판단·요약 불필요, 근거 칸은 id).
2. **intake 는 한 명령·멱등**: `ledger.py intake --file cited.json` (cited: id, author, at). key=원문 id → 두 번 호출해도 1줄. 작성자가 사용자(서버가 붙인 author=user)가 아니면 `actor=ai` 로만 기록(승인으로 안 셈). 요약은 선택, 없으면 `note` 빈칸.
3. **승인 줄은 결정 카드·사람 원문 id 와 대상(repo#PR·SHA)이 같이 있을 때만** 승인으로 인정(기존 claim 규칙 그대로). intake 는 지시(order)와 *원문 보관*까지만, 승인 해석은 사람/claim 단계에 남겨 오인 승인을 막는다.
4. **누락 감시(결정론)**: 브리핑이 "스레드가 받은 사용자 원문 id" 와 기록판 `ref` 를 대조해 `기록 없음 N건` 을 표시 (추정이 아니라 대조 결과, 원문 id 목록의 출처가 없으면 NOT_RUN 으로 표시).
5. **결정 기록 자동화**: intake 가 지시 줄과 함께 decisions 줄 초안(`source_msg`·`at`·`actor`)을 만들고, ruling·scope·excluded·conditions 는 AI 해석이 들어가므로 **초안=UNKNOWN 칸으로 두고 사람/검토가 채움**(추정 금지). 실행 결과·비용은 attempt 줄이 생기면 같은 `task` 로 decisions 줄에 정정 줄로 덧붙임.
6. **연결 칸**: 줄 = {결정 원본 id, 결정 ID(task), 승인 주체(actor), 범위(target·sha·scope), 실행 결과(attempt COMPLETED/FAILED+evidence), 비용(cost)}. 이미 ledger 가 가진 칸이라 새 칸은 `decision_id`(=task) 연결 점검만 추가.

## 구현 단계 (A4 머지 뒤, 각각 합성 시험 후)
| 단계 | 내용 | 영향 |
|---|---|---|
| R1 | `intake` 명령 + 시험(멱등·AI 작성자 승인 불가·깨진 사슬 거부) | ledger.py 추가만 |
| R2 | brief.py 에 대조 칸(기록 없음 N건) | 읽기 전용 |
| R3 | 스레드 시작 절차(지시처리.md §7)를 intake 1회로 단순화 | 문서 |
| R4 | sync 상태 줄(입력 없음/수집 실패) — 분석 문서 §6 후보 1 | precheck |

## 한계 (먼저 밝힘)
- 사용자 원문 목록을 **누가 intake 에 넘기는가** 는 여전히 세션 시작 절차다. 완전 자동은 서버 쪽 훅이 필요해 이 저장소 밖(Claude Projects) → **미해결**. 위 4번 대조가 누락을 잡는 안전망.
- 이번 설계는 합성 검증 전이며 실제 운영 검증 NOT_RUN.
