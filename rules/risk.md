# 자율 운영 위험 관리 원칙

모든 부서와 AI 가 계속 점검하는 위험 목록과 필수 통제 15개 (사용자 2026-12-08 지시).
새 엔진을 만들지 않는다. 위험마다 **이미 있는 통제**를 가리키고, 모자란 것만 '보완'·'공백'으로 적어 [로드맵](../roadmap.md) AI 본사 9단계에 후보로 올린다.
기존 규칙과 겹치는 문장은 여기에 다시 적지 않고 원본을 링크한다. 원본과 이 문서가 다르면 더 엄격한 쪽을 따른다. 이 문서는 어떤 기존 규칙도 느슨하게 하지 않는다.

판정: **있음**(규칙·코드·시험으로 이미 막음) · **보완**(일부만, 또는 합성·계획 단계) · **공백**(본사 차원 통제 없음).

## 1. 필수 통제 15개 — 어디서 지키나

| # | 통제 | 지키는 곳 | 판정 |
|---|---|---|---|
| 1 | AI 판단과 실제 사실을 구분 | [report.md](report.md) 사실·추정 구분, 숫자·SHA 는 방금 돌린 출력에서만, `(미확인)`·`NOT_RUN`. 헌장 13장 '추정과 측정 분리' | 있음 |
| 2 | 결과 확인 전에 평가 기준 고정 | 부서 CLAUDE.md '기준은 결과 전에 문서로 고정', [official-skills.md](official-skills.md) F, A2 `A2_CRITERIA` 버전·고정 시험(`test_criteria_fixed_before_start`), `hq_core/memory.py` `RULE` | 있음 |
| 3 | 자기개선은 독립 검증 통과 뒤 적용 | AGENTS.md '자기 결과 최종 승인 금지', [skills-intake.md](skills-intake.md) F1 반박 검증, Phase 7 `evaluate`·`replay` + 관문 G-P7-APPLY(자동 적용은 승인), A2 → A3 는 `judge` 합격 + 별도 승인 | 있음 |
| 4 | 단기 실패만으로 시스템을 고치지 않음 | 헌장 10·13장, A2 '판정 전 설정 안 바꿈', 증권사·모멘텀 '중간 점검은 숫자만', swing-lab 원칙 2 | 있음 |
| 5 | 표본 부족이면 판단 보류 | [official-skills.md](official-skills.md) F4, `memory.RULE` 양쪽 최소 회수, A2 `min_rounds`·`min_days`, 성적 보고서 표본 수 자동 경고 | 있음 |
| 6 | 검증 안 된 지식은 장기 기억에 안 넣음 | `hq_core/memory.py`(근거 확인된 교훈만, 지시문·비밀값 거부, 만료·정정) / 프로젝트 메모리는 [agent-security.md](agent-security.md) 5 뿐 | **보완** (아래 2절 R1) |
| 7 | AI 가 자기 권한·평가 기준을 못 바꿈 | 권한: [approval.md](approval.md) 예외, `hq_core/policy.py`(자기 부여 금지·본사 서명). 평가 기준: A2 버전 고정, 증권사 4단계 | 있음 + 이번에 [approval.md](approval.md) 예외에 평가 기준 줄 추가 |
| 8 | 모든 실행에 비용·시간·권한 상한 | [cost.md](cost.md), `policy.py` 예산 예약·얼림, `router.py` 최대 비용·호출 수, 큐 시도 한도·임대, A2 회차 한도 | 있음 (운영 전 합성 단계 → 관문 G-P8) |
| 9 | 개발 진행률 ≠ 사업 성과 | 헌장 13장 '코드·기능·보고 양이 아니라 실제 진척', 로드맵 '지표' 표(출처 있는 값만) | **보완** (9단계 '진행률 4영역 분리' 진행 전) |
| 10 | 유지 근거 없는 사업은 종료 | 부서별로만 있음(모멘텀 v1 탈락 종료, PTA 14일 Go/Stop, 증권사 낙폭 중지선). 본사 차원 기준 없음 | **공백** (R2) |
| 11 | 기존 기능으로 되면 새 기능 안 만듦 | AGENTS.md 3 '새 문서 전에 역할표', [official-skills.md](official-skills.md) I, OPS_REVIEW '새 엔진 금지', 헌장 13장 | 있음 |
| 12 | 복잡성보다 목표 달성 우선 | 헌장 13장 '불필요한 복잡성·중복·형식 피함', [approval.md](approval.md) '불필요한 기능·비용 제거' | 있음 |
| 13 | 성능 저하 시 승인된 복구 절차 | [approval.md](approval.md) '머지 뒤 문제 → 되돌리기 PR', [official-skills.md](official-skills.md) H(되돌리기 조건 미리)·G(사후 정리)·I(절차서) | 있음 (복원 실제 시험은 R5) |
| 14 | 여러 AI 동의 ≠ 독립 사실 검증 | [skills-intake.md](skills-intake.md) F1·F2(근거 있는 것만 확정), 헌장 '합의보다 증거' | **보완** (R3) |
| 15 | 불확실하면 추측보다 보류 | `UNKNOWN`·`NOT_RUN`·fail closed(`policy.py` 하한 없으면 최고 위험), `memory.guidance` 의 stale, [approval.md](approval.md) '애매하면 예외로' | 있음 |

### 바로 적용하는 규칙 (새 코드 없음)
- **(통제 6)** 프로젝트 메모리·인계 문서에 적는 사실은 출처(PR·SHA·사용자 메시지 날짜)를 같이 적는다. 출처 없는 추정은 `(추정)` 을 붙이거나 적지 않는다. 다시 쓸 때는 지금 코드·GitHub 와 대조한다.
- **(통제 7)** 평가·합격·거부권 기준을 바꾸는 변경은 결과를 보기 전이면 버전을 올리고 측정을 처음부터 다시 하고, 결과를 본 뒤면 사용자 승인 뒤에만 한다 ([approval.md](approval.md) 예외).
- **(통제 14)** 같은 모델의 다른 세션·에이전트가 확인한 것은 '같은 모델 검증'으로 적는다. 돈·보안·평가 기준이 걸린 일의 최종 확인에는 결정적 시험(코드 실행 결과)·실제 자료 대조·사람 확인 중 하나 이상을 포함한다. 동의한 AI 수는 근거로 세지 않는다.
- **(통제 10)** 사업 부서를 이어 갈지 판단할 때 이미 쓴 비용·시간은 근거로 쓰지 않는다. 앞으로 기대 효과·비용과 미리 정한 Go/Stop 기준만 본다. 종료 자체는 삭제·보관이 걸리면 승인.

## 2. 위험 목록 판정

### 학습·판단
| 위험 | 판정 | 기존 통제 (위치) |
|---|---|---|
| Overfitting / Underfitting | 있음 | swing-lab 원칙 2(그리드 + 워크포워드만), 기준 사전 고정, 모멘텀 v1 같은 자료 재시험 금지 |
| Data Leakage | 있음 | [official-skills.md](official-skills.md) F2 룩어헤드, AI 판단은 학습 마감 이후만 공식 |
| Data Bias / Survivorship Bias | 있음 | F1 '빠진 쪽', swing-lab 원칙 3 생존편향 명시, F6 결과로 나눈 집단 금지 |
| Hallucination / Overconfidence | 있음 | [report.md](report.md) 출력에서만 옮김, `(미확인)`, 자기 완료 선언 ≠ 완료(헌장 13장) |
| Confirmation Bias | 있음 | 기준 사전 고정, F1 반박 검증(찾은 쪽이 아닌 쪽이 깨 봄) |
| Concept Drift | **보완** | 부서별 정기 재점검(증권사 게이트)·낙폭 중지선뿐. 본사 공통 '성과 기준선 대비 이탈' 감시 없음 → R4 |
| Data Contamination | 있음 | 학습 마감 이후 자료만 공식, 이미 본 구간 검증 금지(모멘텀) |
| Small Sample Size | 있음 | F4, A2 최소 회차, `memory.RULE` |

### 자율 운영·자기개선
| 위험 | 판정 | 기존 통제 (위치) |
|---|---|---|
| Goal Drift | **보완** | 보고 '목표' 칸, 헌장 13장. 정기 목표 대조는 12-08 종합 검토처럼 한 번씩만 → R6 |
| Reward Hacking / Goodhart's Law | 있음 | A2 자기 채점 금지(사용자 확인 `ref` 만), 기준 버전 고정, 시험 느슨하게 하기 금지(AGENTS.md 2) |
| Self-Reinforcing Errors | 있음 | 교훈은 근거 확인·만료·정정(`memory.py`), 재오픈 상한·쿨다운(`agenda.py`) |
| Excessive Optimization / Overengineering | 있음 | 통제 11·12, 로컬 추론 연구 종료처럼 실측 전 도입 안 함 |
| Self-Evaluation Bias | 있음 | 자기 결과 최종 승인 금지, 구현자·최종 검토자 분리(헌장 9장), A2 사람 표시 |
| Groupthink | **보완** | → R3 (같은 모델 검증 표시는 위 규칙으로 바로 적용, 운영 전 다른 모델·사람 검토 의무화 범위는 후보) |
| Cascading Failure | 있음(합성) | `connect.py` 부서 격리·귀책 7유형·HALF-OPEN, 회로 차단(`router.py`), 부서 간 코드 의존 금지 |
| Infinite Execution Loop | 있음 | 큐 시도 한도·백오프, `reroute` 최대 3, 재오픈 상한, 예약 횟수 고정, 정지 스위치([agent-security.md](agent-security.md) 7) |
| Privilege Expansion | 있음 | AGENTS.md 2, [approval.md](approval.md) 예외, `policy.py`(자기 부여·계열사 상향 금지) |

### 사업·경영
| 위험 | 판정 | 기존 통제 (위치) |
|---|---|---|
| Sunk Cost Fallacy | **공백** | 위 통제 10 규칙으로 판단 원칙만 적용. 부서별 Go/Stop 기준 등록은 R2 |
| Opportunity Cost | 보완 | OPS_REVIEW 효과·비용 칸(1회성). R2 와 함께 |
| Metric Illusion | **보완** | 9단계 '진행률 4영역 분리' (진행 전) |
| False Profitability | 있음(합성) | `finance.py` 실제·추정·모의·청구서 구분, '미수집 ≠ 0', 섀도·페이퍼 성적은 실제 수익 아님 |
| Premature Scaling | 있음 | 단계 관문(A1~A4·G-P*), 증권사 게이트, PTA 수익화·업로드 승인, 페이퍼는 합격한 경우만 |
| Platform Dependency | **공백** | 특정 AI 독점 금지(헌장 1장)만. GitHub·Actions·yfinance·YouTube 등 외부 플랫폼 의존 목록 없음 → R5 |
| Legal and Compliance Risk | **보완** | PTA 방침 불일치는 종합 검토로 발견(사후). 9단계 '방침 ↔ API 호출 대조 시험' 진행 전 |

### 기술·보안
| 위험 | 판정 | 기존 통제 (위치) |
|---|---|---|
| Prompt Injection | 있음 | [agent-security.md](agent-security.md) 2, `hiddenscan.py`, 지시 접수 거부, `memory.py` 지시문 거부 |
| Memory Poisoning | 보완 | `memory.py`(합성, 관문 G-P7-STORE). 프로젝트 메모리는 통제 6 규칙 → R1 |
| Supply Chain Attack | 보완 | [agent-security.md](agent-security.md) 6, action SHA 고정. 공개 엔진 의존성 범위 지정(`>=`) → 9단계 '의존성 고정 여부 결정' |
| Privilege Misuse / Secret Leakage | 있음 | `policy.py`, `leakcheck.py`·`numleak.py`, 비밀값 시크릿 저장소만, 공개 저장소 규칙 |
| Race Condition / Duplicate Execution | 보완 | 큐 임대·멱등키·원자적 예약(합성). 남은 것: 지시 큐 '처리 중' 소유자 없음·A3 TOCTOU ([KNOWN_ISSUES](../docs/KNOWN_ISSUES.md)) |
| State Inconsistency | 보완 | 9단계 정합성 점검기 (A2 판정 뒤) |
| Single Point of Failure / Common-Mode Failure | **공백** | 사용자 계정 토큰 하나로 모든 저장소 쓰기, 개발·검증이 같은 모델, 토큰 만료일 분산([repos.md](repos.md) 3)만 있음 → R5 |
| Model Drift | 보완 | 모델 변경은 승인(earnings-ai 등), `router.py` 자원 버전·성공률(합성). 같은 이름 모델의 동작 변화 감시 없음 → R4 |
| Budget Overrun | 있음 | [cost.md](cost.md), 사용량 경고(`usage.py`), `policy.py`·`router.py` 예산 |
| Recovery Failure | 보완 | 운영 전환 차단 조건(복원 뒤 `halt_clock`·정책 버전, 마이그레이션 절차서) — 실제 복원 시험 미실행 → R5 와 함께 C2 호스트 뒤 |

## 3. 보완 후보 (구현 안 함 — 로드맵 9단계 후보)
| id | 무엇 | 방식 (기존 것 재사용) | 선행 |
|---|---|---|---|
| R1 | 장기 기억 검증 | 통제 6 규칙 바로 적용. 교훈 저장은 G-P7-STORE 로 | 없음 |
| R2 | 부서 Go/Stop 기준 | 명부 `units.yaml` 각 active 부서에 판정일·Go/Stop 기준 문서 링크 한 칸, 대시보드는 판정일 지난 부서만 표시 | A2 판정 뒤 (`registry.py` 고정) |
| R3 | 검증 다양성 | 돈·보안·기준 일의 최종 확인 = 결정적 시험·실자료 대조·사람 중 1개 이상 (위 규칙). 다른 모델 검토 의무 범위는 ChatGPT 자문 흐름으로 | 없음 |
| R4 | 성과·모델 이탈 감시 | 정합성 점검기 결과 칸에 '기준선 대비 이탈' 추가 (새 엔진 아님) | 정합성 점검기 뒤 |
| R5 | 단일 장애점·플랫폼 의존 목록 | 명부 의존(토큰·플랫폼·모델) 한 장 + 대체 경로·복원 시험 | C2 호스트 뒤 |
| R6 | 목표 이탈 점검 | 분기 1회 로드맵 ↔ 사용자 목표 대조 (F6 정기 재점검과 같은 주기) | 없음 |
