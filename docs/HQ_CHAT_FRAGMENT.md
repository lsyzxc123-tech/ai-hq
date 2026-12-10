# 본사 상황판 '지시' 화면 → 비서실장 채팅 (격리 조각)

2026-12-10, Claude. 사용자 12-10 방향: 새 대시보드를 만들지 않고 **기존 본사 상황판**을 발전시킨다. 하단 7메뉴·디자인 유지, 비활성 '본사에 지시' 칸을 비서실장 채팅으로, 작업 기록판·중앙 실행 엔진 재사용, 공개 Pages 는 읽기 전용, 명령·승인은 사설 인증 화면에서만. 상태: **IMPLEMENTED(격리 조각) · 합치기·인증·호스팅 NOT_RUN(12-21 동결 해제 + 인증 해결 + 별도 승인)**. 추가 비용 0. `dashboard/page.html`·`build.py` 수정 0(시험이 해시로 확인).

## 구조
| 파일 | 역할 |
|---|---|
| `prototype/hq_chat/fragment.html` | page.html 의 `#orders` 카드를 대체할 조각. 기존 클래스(`hq-card`·`hq-ask`·`hq-btn`·`hq-olist`)와 색 변수 재사용. 기존 지시 기록 목록(`data-draw='orderList'`)은 그대로 아래에 남음 |
| `prototype/hq_chat/build_preview.py` | page.html 을 읽기만 해 카드를 바꾼 미리보기 생성(`--site` 면 site_template 에 끼운 단독 HTML, 로컬 전용 임시 비밀번호). 저장소에 산출물 없음 |
| `prototype/chief/intent_table.py`·`synthetic_cmds.py` | 명령 해석 = `Console.parse` 결과 표(거절·보류는 합성 전용). 해석 JS 는 chief 시제품 것을 빌드 때 가져와 복사본이 갈라지지 않음 |
| `tests/test_hq_chat.py` | page.html 해시 불변·하단 메뉴 7·기록판 유지·모드·네트워크 금지어·해석 = Console(node) |

## 동작
- `HQChat.mount({mode, send, submitApproval})`. 조각은 어디에도 직접 보내지 않고, 보내기·승인 제출은 밖에서 주입한다.
- `mode=public`: 입력·카드를 숨기고 "보기 전용" 안내만(기존 `orders_off` 와 같은 뜻). `private`: 입력·빠른 버튼·의도 카드·승인 의도의 제출 버튼.
- 합칠 때 mode 는 `window.DS.orders_off ? 'public' : 'private'` 로 정한다(기존 규칙 재사용). 실제 `send`(지시 접수 → 작업 기록판)·`submitApproval`(원장 `chat_cited` 또는 A4 서명)은 별도 승인 항목.
- 확인(폰 390px, Playwright): 하단 메뉴 7개 유지, 기록판 유지, 44px 미만 대상 0, 공개 모드 입력 숨김. 스크린샷 `/mnt/project-files/dashboard/phone/hqchat_private.png`·`hqchat_public.png`.

## 합치기 전 남은 조건
1. 12-21 A2 판정 뒤 동결 해제(DET_FILES `build.py` 등)와 page.html 수정 승인. 2. 사설 인증 화면(claude.ai artifact 또는 A4 인증) 확정 — 공개 사이트에는 입력·승인 코드가 있어도 `public` 이라 안 보임. 3. `send`→지시 큐·원장 연결 설계. 4. 거절·보류의 운영 Console 반영(별도 승인).
