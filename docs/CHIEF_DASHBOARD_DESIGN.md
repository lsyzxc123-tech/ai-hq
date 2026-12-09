# 비서실장 중심 대시보드 설계 (작업 B)

2026-12-09, Claude. 사용자 야간 지시 4절. 상태: **IMPLEMENTED (시제품·설계) · 실운영 연결 NOT_RUN**. 새 파일 3개(`prototype/chief/index.html`, 이 문서, `tests/test_chief_proto.py`)와 roadmap.md 내 줄 1개만 바꿨다. `dashboard/build.py`·`page.html`·운영 artifact·A2 고정 파일은 건드리지 않았다. 추가 비용 0.

## 1. 기존 구조 감사 (읽기만)
| 대상 | 확인한 것 | 재사용 | 문제 |
|---|---|---|---|
| `dashboard/build.py` → `data/*.json` | 하루 2번 자료 생성, 비용·PR·로드맵·명부 | **그대로 입력으로** | 입력 자료 최신성이 최대 약 12시간 (실시간 아님) |
| `dashboard/page.html` (artifact·사이트 공용, 2064줄) | 요약·지시·승인·로드맵·조직·성적·비용 화면 8개, `data-draw` 단위 그리기, 디자인 v1 | 토큰·카드·출처 줄 규칙 | 기본 화면에 부서·표·승인 대기가 섞여 "오늘 뭘 결정하나"가 한눈에 안 나옴. 채팅은 '입구'(지시 칸)뿐 |
| `hq_core/console.py` | 읽기 모델 `snapshot`(스냅샷 id·권한 범위·낡음 표시), `parse`(승인·상태·대기·중단·목표 정해진 명령만), 서명 없는 의도 카드 | **채팅·승인의 유일한 실제 경로** | 합성 DB 전용, 호스팅·사용자 인증 없음(PHASE_4 4절 차단) |
| `docs/DESIGN_SYSTEM.md`·`design/tokens.json` | 어두운 분석형, 파랑 강조, 상태색은 상태에만, 모름은 회색 | 토큰 그대로 | — |
| `registry/freezes.json`(#158) | 동결 5+보류, `verified_by` checked/unchecked | 위험·동결 칸 입력 | 대화 지시 원본은 대조 불가(unchecked) → 화면에 그대로 표시 |
| `dashboard/brief.py` (#160) | 읽기 전용 브리핑 JSON, 4종 구분·근거 검사 | **브리핑 칸 입력으로 그대로** | 결정·프로젝트·완료 칸은 안 냄 |
| claude.ai artifact·사이트 | README 기준 page.html 과 같은 내용. artifact 는 열지 않음(읽기만 허용이나 본문 동일 확인으로 갈음, **미확인**) | — | 사이트는 보기 전용·비밀번호 잠금 |

결론: 새 채팅 엔진·인증은 필요 없다. 기존 `Console.parse` 와 `registry/freezes.json`·`data/*.json`을 한 화면에 모으는 **읽기 계층**이면 된다.

## 2. 화면 설계 (시제품 `prototype/chief/index.html`)
순서 = 사용자가 결정하는 순서. 위 → 아래, PC는 2열(왼쪽 판단 / 오른쪽 대화·실행), 폰은 1열.
1. **상태 띠 1줄 + KPI 4개**: 결정할 것 · 막힌 업무 · 이번 달 추가 지출 · 전체 진행. 모르면 "모름"(0·초록 금지).
2. **경영 브리핑**: 줄마다 태그 `사실 / 추정 / 미검증 / AI 권고` (지시 3절 구분). 항목은 brief.py 가 정한 만큼(영역별 최대 5), 근거는 접어 둠.
3. **결정할 것**: 카드마다 무엇을·왜·위험·비용·되돌리기·만료. 버튼 승인·거절·보류. 기술 정보(대상 SHA·digest)는 접힌 `근거·기술 정보` 안.
4. **프로젝트별 진행**(우선순위 순), **위험·동결**(원본 대조 여부 칩), **비서실장 채팅**, **업무 지시**, **비용·재무**, **완료된 업무**, **병렬 작업 진행**(칸 n/3, 상태 6단계 + `BLOCKED_COST_UNVERIFIED`).
5. 카드마다 출처 줄: 합성/실제/추정/미수집 배지 · 출처 · 자료 시각 · 14시간 넘으면 `오래됨`.
- 읽기 전용: 버튼과 채팅은 **어디로도 보내지 않는다**. 누르면 "이 글이 채팅 명령 `승인 #N` 의 의도 카드가 된다"만 보여 줌. 시제품은 `fetch`·`XMLHttpRequest`·저장소 쓰기·외부 주소 없음(시험이 금지어 목록으로 확인, 목록 밖 경로는 못 잡음).
- 폰·PC 1440·390 렌더 확인: 콘솔 오류 0, 가로 넘침 0 (수동 확인, 시험 아님). 1024·820 미확인. "오래됨"은 합성 기준 시각과 비교하므로 실제 연결 때 `Date.now()` 로 바꿔야 함.

## 3. 연결 설계 (실제 경로가 생긴 뒤, 모두 별도 승인)
| 단계 | 연결 | 막는 조건 |
|---|---|---|
| L0 (지금) | 시제품 + 합성 자료 | 없음 |
| L1 읽기 | 브리핑 `brief.py` 출력(JSON) + `freezes.json` + `data/*.json` → `chief.json` 하나로 합쳐 같은 화면이 읽음. `build.py` 는 안 고치고 새 합성 스크립트가 만듦 | brief.py 예약 연결은 P0 12-10 검증·A2 판정(12-21) 뒤 별도 승인, A2 고정 파일 해시 불변(새 파일이라 영향 없음) 확인 |
| L2 채팅 | 입력 글 → `Console.parse` (정해진 명령만) → 답은 `render_text` 와 같은 스냅샷 id | 호스팅·사용자 인증(PHASE_4 4절), 비용 0 호스팅 확인 |
| L3 승인 | `parse` 가 만든 의도 카드를 **사람이 밖에서 서명** → Router 가 재검사 (화면은 키를 갖지 않음) | A4 승인 주체 인증 설계(작업 D) 확정, 서명 키 등록 보류 해제 |
| L4 지시 | `goal`·지시 글 → 자율 루프 입력 | A2 판정(12-21 이후)·승인 |
- 거절·보류는 현 `Console` 에 명령이 없다(승인·상태·대기·중단·목표뿐). 필요하면 **새 명령 추가 = 코드 변경**이라 별도 승인으로 올린다. 시제품은 눌렀을 때 "명령 없음"만 안내한다. 지시 입력도 기존 `목표 …` 문법을 쓴다(`지시:` 는 명령이 아님).
- 낡은 화면에서 만든 승인은 기존대로 거부(스냅샷 id·만료).

## 4. 입력 계약 (실제 `dashboard/brief.py` 확인, #160 1f79f08)
**브리핑 칸 = brief.json 그대로.** 최상위 `version, generated_at(UTC Z), generated_kst, mode("read_only"), llm(false), inputs[{name,status,asof}], counts, headline, evidence_coverage, items`. 항목 `{id, kind: fact|estimate|unverified|recommendation, label(사실·추정·미검증·AI 권고), area, text}` + 사실·미검증은 `evidence[입력 이름]`, 추정·권고는 `basis[항목 id]`, 권고는 `action:"none"`. 시제품 표본은 같은 모양이며 시험(`test_sample_brief_matches_real_contract`)이 `brief.check_brief` 로 검사하고 `brief.build` 와 최상위 칸이 같은지 본다. 초기 설계의 `fact/est/unv/ai` 이름은 틀려서 실제 `fact/estimate/unverified/recommendation` 으로 고침.
**brief.json 에 없는 칸(그대로 합성)**: 결정할 것(승인 원장·decisions.csv), 프로젝트 진행(roadmap·data/*.json), 비용(data/costs.json), 지시(orders.jsonl), 완료(ledger), 병렬 작업. 위험·동결은 `registry/freezes.json` 직접. **갱신(brief.py 확장):** brief.json 최상위 `panels` 에 `decisions·projects·done·cost·risk` 5칸이 들어간다. 칸 = `{status: ok|empty|UNKNOWN, asof, source[], rows[{text, evidence[], …}], total, unknown[], why}`. 근거 없는 줄은 칸에 안 넣고, 못 읽었거나 낡으면 `UNKNOWN`+이유, 읽었는데 0건이면 `empty`. 위험 칸은 비공개 장부의 건수·상태만. 아직 brief.json 에 없는 칸: 지시(orders.jsonl)·병렬 작업·하위 사업별 진행률(각 로드맵 원본)·AI/구독 지출(원장 없음 → UNKNOWN).
낡음: `generated_at` 이 UTC 이므로 시제품 비교 기준(합성 시각)을 실제 연결 때 `Date.now()` 로 바꾼다. `brief.py` 는 오프셋 붙은 시각을 거부하므로 합치기도 UTC `Z` 로 통일.

## 5. 지시문 4절 대조
| 요구 | 시제품 | 상태 |
|---|---|---|
| 비서실장 채팅 | 오른쪽 위 칸 | IMPLEMENTED(합성) |
| 경영 브리핑 | 브리핑 카드 | IMPLEMENTED(합성) |
| 업무 지시 | 지시 칸 | IMPLEMENTED(합성) |
| 승인·거절·보류 | 결정 카드 | IMPLEMENTED(의도만) |
| 프로젝트별 진행 | 표 | IMPLEMENTED(합성) |
| 비용·재무 | 비용 칸 | IMPLEMENTED(합성) |
| 위험·동결 | 위험 칸 | IMPLEMENTED(합성) |
| 업무 완료 결과 | 완료 칸 | IMPLEMENTED(합성) |
| 병렬 작업 상태 | 병렬 칸 | IMPLEMENTED(합성) |
| 기술 정보 숨김 | 접힌 상세 | IMPLEMENTED |
| 실제 연결 | — | **NOT_RUN** |

## 6. 위험·한계
- 합성 값뿐이라 실제 데이터 밀도·길이에서의 보기는 미검증.
- 호스팅(누가 어디서 이 화면을 여는지)은 미결 — 사이트(비밀번호 잠금·보기 전용)에 올리면 비밀 없는 요약만 가능.
- brief.py 항목 수는 영역별 최대(MAX_LIST=5)이며 화면은 그대로 보여 줌. 길면 접힌 상세로 처리 필요.

## 7. 다음 제안
1. `brief.py` 머지 뒤 L1 합치기 스크립트 + 실제 자료로 PC·폰 재검증.
2. 거절·보류 명령을 `Console.parse` 에 넣을지(코드 변경, 승인) 결정.
