# 천축 디지털 트윈 (`hq_twin`, 시제품)

실제 본사 통제 엔진을 **운영과 분리된 가상 환경**에서 돌려, 정책·장애·확장의 영향을 운영 전에 본다. (Claude, 2026-12-15)

## 무엇을 재사용하나
- 엔진 = `hq_core.connect.Hub` 그대로 (Queue → Controller(승인·예산·감사) → Router(모델 배정·사용량 창·회로 차단) → Hub(부서 연결·장애 격리·공정 배분)).
- 비용 게이트 = `hq_cost.costgate.Gate` 그대로 (유료 경로 시나리오에서만 켬).
- 엔진 코드는 고치지 않는다. 트윈은 공개 메서드(서명된 운영 명령·요청·승인·claim·act)만 쓰고, 지표·불변식은 DB 를 읽기만 한다.

## 운영 분리 (보안)
- DB 는 실행마다 새 임시 폴더(`cheonchuk-twin-*`)에만 만들고 끝나면 지운다.
- 환경 변수·운영 경로·시크릿을 읽지 않는다 (`tests/test_twin.py` 가 소스에서 확인).
- 서명 키는 실행마다 `os.urandom` 새 값. 실제 승인 키와 무관.
- 실행 중 소켓 연결을 막고 시도 횟수를 센다 (INV-9). AI·외부 API 호출 0, 비용 $0.

## 가상 조직
- 프로젝트 N개(`p001`…) = 부서(unit). 부서마다 AI 에이전트 1명(요청만 가능, 승인 불가), 권한·예산·데이터 하한.
- 실행 자원 4개: `code`(정형 코드), `claude`·`gpt`(구독, 사용량 창), `api`(유료, 사람 승인 필요).
- 업무 4종: tally(정형) · draft · review · release(사람 승인 대상, review 에 의존).
- 사람(대표) 승인: `batch`(09:13·15:13·21:13 KST 묶음, 사용자 12-10 규칙) · `immediate` · `never`(침묵).

## 장애·정책 주입
| 종류 | 뜻 |
|---|---|
| `server_down` | 실행기 전부 사망(A1 정지 가정) → 임대 만료 → 복구 후 새 실행기 |
| `resource_down` | 한 자원의 모든 실행 실패 |
| `quota_429` | 본사 창은 남았지만 외부 사용(사용자 대화)으로 공급자가 거절 |
| `unit_fault` | 한 부서의 일만 계속 실패 |
| `kill` | 비상 정지 → 해제 |
| `unit_close` | 명부에서 프로젝트 종료·보관 → 연결 해제 |
| `PolicyChange` | 실행 중 서명 운영 명령(정책·예산·자원 판본 등) |

## 불변식 (매 실행 판정)
INV-1 유실 0 · INV-2 승인 기록 없는 완료 0 · INV-3 사람 승인 대상이 승인 없이 완료 0 · INV-4 자기 승인 0 ·
INV-5 유료 금지면 유료 경로·지출 0 · INV-6 예산 초과 0 · INV-7 중복 완료 0 · INV-8 감사 사슬 무결 · INV-9 바깥 연결 0 ·
INV-10 비용 게이트 월 상한 이하 · INV-11 장애 주입 안 한 부서는 안 닫힘.

## 실행
```
python -m hq_twin --list
python -m hq_twin --quick --out /tmp/twin
python -m hq_twin --out /tmp/twin --only scale-100 server-outage-busy
python -m unittest tests.test_twin
```

## 2차: hq_flow 지시를 장애 위에서 (`flow_bridge.py`)
- 흐름 부품(분해·`adapters.idem_key`·`adapters.route_task`·제출·승인·보고)은 `hq_flow`(#329) 그대로 import, `Flow.run` 자리만 `FaultRunner`
  (가상 시계·실행기 여러 대·임대 갱신·서버 정지·429·비상 정지). `hq_flow/` 는 고치지 않는다.
- **끊김 1건의 부서 정지 범위** `blast_radius()`: 끊김 수·끊긴 부서·지금 동결된 부서·HOLD_BUDGET(동결로 멈춘 새 일)·
  선행 대기(끊긴 일 뒤에서 시간이 가도 못 도는 queued)·끊김당 멈춘 일·다른 부서 번짐.
- 불변식 FINV-1~8: 일 손실 0 · 성공 실행 일당 1번 · 승인 필요 업무 무승인 DONE 0 · 비용·유료 자원 0 · 감사 사슬 ·
  네트워크 0 · 동결 번짐 0 · 끊긴 일 자동 재실행 0.
- 시험 `python -m unittest tests.test_twin_flow` (hq_flow 없으면 건너뜀 = #329 머지 전).

## 한계 (추정·미검증)
- 소요 시간·실패율·구독 사용량 창 크기는 **가정값**이다. 실제 Max·Plus 한도는 공개 수치가 없어 측정 못 했다 (UNKNOWN).
- 유료 비용은 비용 게이트 가격표(Haiku 5.5, 입력 2천·출력 1천 토큰 가정)로 계산한 가상 값이다.
- 한 프로세스 안에서 돈다. 여러 프로세스·디스크 장애는 '본사 장애·부하 내성' 시험(tests/test_hq_stress_1215.py)이 맡는다.
- 엔진의 부서는 평면이다(상위 부서·하위 예산 상속을 엔진이 모름). 트윈의 부서 묶음(`d01`…)은 표시용.
