# PR 종결 매뉴얼

PR 하나를 "끝났다"고 부르는 순서와 증거. 새 규칙이 아니라 이미 있는 규칙(`rules/approval.md` 머지 조건·`rules/development.md`)을 한 장에 모은 것이다. 겹치는 규칙은 다시 적지 않고 가리킨다.

## 프로세스
1. 열린 PR 목록을 본다 (`python prototype/followup/pr_aging.py` — 닫기 후보·검토·대기·유지 권고).
2. 등급을 정한다: S 는 GPT 독립 검토+대표 승인, A 는 `rules/approval.md` 조건부 자동 머지 7개 조건, B·C 는 자체. 애매하면 상위 등급.
3. 동결 경로(`discover.DET_FILES`·`hq_core/agenda.py` 등)는 `python tools/freeze_guard.py` 가 막는다. 걸리면 보류.
4. 머지 직전 head SHA 를 다시 읽고, 필수 확인(linux·windows)이 그 SHA 에서 전부 성공인지 본다. HEAD 가 바뀌면 승인·검토는 다시.
5. 머지한 뒤 `roadmap.md` 해당 줄을 갱신한다.
6. 대체·중복으로 닫는 PR 은 머지가 아니라 **닫음** 이다. 사유와 대체 PR 번호를 약속 장부 `closed` 칸 근거로 적는다.

## 도구
`prototype/followup/pr_aging.py`(나이·멈춘 날·대체 권고) · `tools/freeze_guard.py`(동결 파일 차단) · 필수 확인 CI. 아래 증명 칸의 `tools` 목록과 같다.

## 증명
끝났다는 증거는 아래 둘이다. 판정은 `manuals.py`·약속 장부(`manual_proof`, params 는 `repo`·`pr`·`sha`)가 한다. 머지 증거 없이 CI 만 초록이면 PASS 가 아니고, CI 가 하나라도 실패면 기한과 상관없이 FAIL 이다.

```proof
{
 "manual": "pr-close",
 "process": "## 프로세스",
 "tools": [
  "prototype/followup/pr_aging.py",
  "tools/freeze_guard.py"
 ],
 "proofs": [
  {
   "id": "merged",
   "kind": "pr_merged",
   "what": "PR 이 머지됐다 (닫기만 한 PR 은 이 증거가 아니라 장부 closed 칸 몫)",
   "repo": "{repo}",
   "number": "{pr}"
  },
  {
   "id": "ci-green",
   "kind": "ci_green",
   "what": "머지 커밋(또는 머지 직전 head)의 확인이 전부 성공했다",
   "repo": "{repo}",
   "sha": "{sha}"
  }
 ]
}
```
