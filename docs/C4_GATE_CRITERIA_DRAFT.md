# C4 진입 관문 합격 기준 초안 (G-A3-TOCTOU · G-A4-SIGN)

> 2026-12-24 · **초안 — 승인 전 `registry/stages.json` 에 넣지 않음.** 기준은 결과 보기 전에 고정. 현재 두 관문은 `checks: []`·`evidence: []` 라 합격 기준 자체가 없다.
> 구현 격리: `hq_c4/`(hq_core·`tools/c2_host.py` 밖 → C2 증거 고정 경로를 안 건드림). 운영에서 부르지 않음. 연결은 C4 직전 별도 승인.

## G-A3-TOCTOU (원장 push 성공을 부작용 조건으로)
| 시험 | 기대 | 합성 시험 |
|---|---|---|
| T1 push 거절 | 실행 0, 상태 NOT_STARTED | `test_push_rejected_no_run` |
| T2 push 결과 불명 | 실행 0, RUNNING 남아 재실행 거부 | `test_push_unknown_no_run_and_no_rerun` |
| T3 실행 직전 재검증(만료·철회·중지·예산) 불통과 또는 조회 실패 | 실행 0 | `test_recheck_blocks_expired_or_stopped` |
| T4 실행 결과 불명 | 재실행 거부(정산 먼저), UNKNOWN | `test_unknown_result_blocks_rerun` |
| T5 실행 뒤 기록 실패 | 성공 보고 금지, RECORD_FAILED | `test_record_failed_not_success` |
| T6 같은 지문 동시 N회차 | 실행 정확히 1회 | `test_concurrent_same_key_runs_once` |
| 실제(OPERATIONAL) | A1 에서 T1·T6 을 실제 원격(push)으로 1회씩 | C3 중, 대표 PC 서명 세션 |

## G-A4-SIGN (자율 루프 원장 서명)
| 시험 | 기대 | 합성 시험 |
|---|---|---|
| S1 정상 사슬 | 검증 통과 | `test_valid` |
| S2 키 없는 계정 | 쓰기 불가 | `test_no_key_cannot_write` |
| S3 줄 내용 바꿈·남의 키 서명 | 거부 | `test_forged_*` |
| S4 과거 시각·잘못된 회차 id | 거부 | `test_past_time_and_bad_round` |
| S5 중간 줄 삭제 | 거부 | `test_delete_middle_row` |
| S6 옛 사본 복원·잘림·갈아끼움 | 외부 기준점(seq, 해시)으로 거부 | `test_restore_older_copy_caught_by_anchor` |
| 실제(OPERATIONAL) | A1 에서 키 소유 계정 분리(쓰기 계정만 키 읽기) 확인 + 기준점 외부 보관 1회 복원 훈련 | C3 중 |

## 한계 (숨기지 않기)
- HMAC 은 "키를 가진 쓰기 계정이 썼다"까지만 증명. 사람 서명 정정(공개 키 검증)은 C4 이후 과제(SignedLog 와 같은 한계).
- 실제 원격·호스트 증거는 NOT_RUN. 합성은 순서·중단 규칙만 고정.
- hq_core 쪽 연결(Hub 호출·큐 스키마)은 이 PR 범위 밖 — 연결 때 C2 재실행 필요 여부를 그때 판단.
