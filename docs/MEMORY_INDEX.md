# 장기 기억 색인 (`hq_core/memory_index.py`·`memory_bridge.py`)

데이터 전용 보조 모듈이다. 운영 연결 0, 모든 출력 `authority: "none"` (기억 문장 ≠ 실행 권한).

## 이용 조건 (GPT 독립 검토 CONDITIONAL_GO, 검토 SHA 1905938)
- 비밀값·민감 정보 필터(`sensitive_kinds`·`promote_gate`·`redact`)는 **공개 권한·공개 게시 관문으로 쓰지 않는다.** 패턴 기반이라 우회 표현을 못 막는다. 공개 여부는 별도 승인·경로 규칙이 정한다.
- 실제 자료·외부 게시 연결 전에는 자유 글에 출처별 공개 허용 규칙을 더 적용한다 (GPT 검토 802ea62 조건). 지금 출력은 `export` 허용 필드 목록만 내보낸다.
- 알려진 한계: SHA 맥락 낱말을 앞에 붙인 40/64자 hex 비밀은 통과한다(사람 검토 몫).

## 흐름 연결
- 흐름 보고 상태 → 결정 줄(`flow_memory_row`, 계약 flow/v1 ⑦). 사람 확인이 필요한 상태(HOLD_UNCERTAIN·REVIEW_FAILED·HOLD_BUDGET)는 `needs_human`, 새 세션 인수인계 `open_holds` 로 전달.
- 결정 줄 `uid`·`bind` 칸 추가(형식 변경)와 저장소 연결은 별도 승인.
