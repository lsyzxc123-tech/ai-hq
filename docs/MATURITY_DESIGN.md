# 프로젝트 성숙도·종결 판정 초안 (읽기 전용, 비용 0)

목적: 프로젝트마다 "어디까지 검증됐나·뭐가 막나·더 개발할 가치가 있나·끝내도 되나"를 **근거로만** 한 번에 본다. 판정은 초안이며 종료·머지·동결 해제는 사용자 결정이다 (`effect: none`, `decider: user`).

## 재사용한 것 (새로 안 만듦)
- 완료 수준 사다리 `registry/stages.json` 의 `PLANNED<DESIGNED<IMPLEMENTED<SYNTHETIC_PASS<OPERATIONAL_PASS<STABLE` (사용자 12-10). 본사 단계·관문은 그 파일을 그대로 읽는다 (`stage`·`gates` 근거).
- GPT 12-15 완료 정의 5축 = 조건의 `axis`: implementation 구현 · test 회귀 시험 · review 독립 검토 · ops 실제 운영 검증 · handoff 롤백·인계.
- 조직 명부 `registry/units.yaml` (프로젝트·상태), 저장소 로드맵 체크박스(`docs/로드맵.md`), `ARCHITECTURE.md` PASS 관측 범위 규칙(근거가 낡으면 낮춤).
- 12-14 inbox 종결 조사(열린 PR 기준)는 그대로 두고, 이 도구는 **완료 조건 기준**을 더한다.

## 구성
| 파일 | 역할 |
|---|---|
| `registry/maturity.json` | 프로젝트별 목표·완료 조건(차원 5개·축 5개·목표 수준·근거·대기 사유). 점수·문턱은 **결과 보기 전 커밋으로 고정** |
| `dashboard/maturity.py` | 평가기 (`show`·`json`·`claim`). 쓰기·네트워크·AI 호출 없음 (시험이 소스를 검사) |
| `tests/test_maturity.py` | 합성 시험 32개 (규칙·결함 주입·완료 과장 거부) |

## 산출
- 차원 5개 점수(개발·안정성·보안·성과·자동화)와 총점. 점수 = 조건 가중 평균, 근거 수준 점수 `none 0 · design .15 · code .35 · synthetic .6 · real 1`. 근거 없음·읽기 실패·FAIL 은 0.
- **코드 상태(CODE DONE/OPEN)와 운영 준비(ops_ready)를 따로** 낸다. 운영 준비 = ops 축 필수 조건 전부 real PASS (낡지 않은 것).
- 병목·기대효과: 미충족 조건마다 `이득 = 가중치 × (목표점수 − 현재점수)`, `ROI = 이득 ÷ 노력(S1·M3·L8)`. 승인·동결·날짜·사용자·외부 대기 조건은 ROI 후보에서 빼고 대기 사유로 표시.
- 반복 개발 의심: 최근 30일 같은 파일 ≥6회 수정(+같은 제목 ≥4회). 자동 산출물 폴더 제외. **의심 신호이지 사실이 아님.**
- 판정 초안: `ARCHIVED · INSUFFICIENT_EVIDENCE(근거 못 읽은 조건 >34%) · FIX_FAILURE · BLOCKED_WAIT · CONTINUE · STOP_DEV_VERIFY_OPS · HARDEN_OPTIONAL · CLOSE_CANDIDATE`.
- `claim <프로젝트> <수준>`: "완료" 보고가 근거 최저 수준을 넘으면 REJECT (미검증 완료 보고 방지).

## 안전 규칙 (코드·시험으로 고정)
- 수익(revenue) 근거 종류는 받지 않는다 (수익화 금지 12-09). 매출 없음은 실패가 아니다. 성과 조건은 매매 부서 = 모의(simulated, 합성 점수가 상한), 그 외 = 비수익 수요 근거만.
- real/stable 근거는 관측일(at)·관측 범위 필수. 미래·형식 오류 관측일은 UNKNOWN, 14일 이상 낡으면 stable 포함 코드 수준으로 낮춤. stable 은 시작일(since)과 최소 30일 관측 기간이 있어야 하고 짧으면 real.
- 성과 조건은 문서(doc) 근거만, 채점 직전에도 모의(매매 부서)·비수익 표시를 확인하고 모의는 합성 점수 상한.
- 시험 파일 존재는 `code` 수준이다. **시험 통과 기록(CI)은 이 도구가 읽지 않으므로** test 축 목표는 code 로 두고 통과는 별도 근거(관문 증거)로만 올린다. 한계로 명시.
- 자기 권한 확대·자기 승인 없음. 운영 연결(대시보드·예약·워크플로) 0 — 화면에 붙이는 것은 별도 승인.

## 쓰는 법
```
python dashboard/maturity.py show --today 2026-12-15
python dashboard/maturity.py claim pta OPERATIONAL_PASS    # 근거 넘으면 REJECT
```
새 프로젝트: 명부에 항목 → `registry/maturity.json` 에 목표·조건 추가 (`python -m unittest tests.test_maturity` 가 모양 검사).
