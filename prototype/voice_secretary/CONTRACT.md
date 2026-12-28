# 음성 비서 화면 ↔ 뜻 풀이(비서실장) 입출력 v1

화면층은 이 모양만 안다. 비서실장 쪽은 `VS.brain.impl = async (text) => 응답` 하나만 바꿔 끼우면 된다(검사는 `VS.brain.validate`).

## 층
| 층 | 파일 | 하는 일 | 못 하는 일 |
|---|---|---|---|
| 화면 | `src/ui.js`, `style.css`, `template.html` | 그리기·눌러 보기·표정 | 뜻 풀이, 승인 |
| 말 | `src/speech.js` | 듣기(기본 꺼짐)·읽기(이 기기 목소리만) | 뜻 풀이 |
| 뜻 풀이 | `src/brain.js` | 글자 → 응답 v1 | 실행·승인·쓰기 (통로 없음) |
| 자료 | `src/data.js` | 공개 로드맵 읽기 전용 GET 1회 | 비공개 값 |

`python build.py` 로 `index.html` (파일 하나)을 만든다. `--check` 는 일치 여부만 본다.

## 요청
`{ v:1, text:"…", source:"voice"|"text" }`

## 응답
`{ v:1, kind, text, sources:[{label,asOf,stale}], mock:boolean, draft?, card?, executed? }`
- `kind`: `answer`(조회 답) · `draft`(지시 초안) · `need_card`(승인 필요 → 채팅 결정 카드) · `refuse`(거절) · `error`
- `draft`: `{ title, tasks:[{text,grade}] }` — `draft`·`need_card` 에는 필수. `executed:true` 가 붙으면 화면이 버린다.
- `mock:true` 면 화면에 '모의(비서실장 연결 전)'을 붙인다. 실제 연결 뒤 false.
- 모르는 `kind`·빈 글·모양 틀림은 `error` 로 바뀌어 화면에 나온다(지어내지 않음).

## 비서실장 보고 모양에서 바꾸기
`VS.brain.fromChiefReport(report)` 가 `prototype/chief_flow` 의 report(`목표`·`한 일`·`승인 필요[]`)를 응답으로 바꾼다. 승인 필요가 있으면 `need_card`, 없으면 `draft`. 지금 `mockChief` 는 가짜 보고를 넣는 자리 표시 — 연결 때 실제 보고로 교체.

## 지키는 것
음성·글자 모두 묻기와 지시 초안까지만. 승인·삭제·결제·실행은 `DENY` 목록에서 거절하고 채팅 결정 카드로만 받는다.
