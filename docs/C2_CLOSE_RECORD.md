# C2 끝 기록 — 대표 PC 서명 한 번에 (2026-12-26 준비, 실행 전 NOT_RUN)

> `docs/C2_HOST_RUNBOOK.md` 3절·3-1절을 **한 세션에 묶은 체크리스트**다. 절차·기준은 바꾸지 않는다. 서버 접속 없음, 비밀값 없음(개인 키는 대표 PC 에만).
> 목적: C2 가 `stages.json` 에서 아직 todo 로 읽히는 문제(승인·환경 지문·증거 비어 있음)를 닫아 C3 진입 서명의 선행을 끝낸다. C3 진입 세션(E0~E4) 대기 시간에 같이 할 수 있게 짰다.

## 0. 시작 전 확인 (Claude 가 먼저 함, 결과를 세션 메모로)
- [ ] 결과 파일 9개가 비공개 보관함 `c2/<날짜>/` 에 있는지: `s3-<종류>.json` 형식, 종류 = `preflight` `keys` `drill` `restore` `soak` `reboot` `precall` `suite` `leak`. 서버에 있는 것을 1-A 로 가져온다. 없는 것 = 호스트 재실행 필요(서명 불가). 아래 명령의 `<종류>.json` 은 실제 `s3-<종류>.json` 이름으로 읽는다.
- [ ] 모든 결과의 `result` = PASS, `commit` = 같은 고정 커밋, `fingerprint` = 같은 런타임 지문.
- [ ] **환경 이름 = `c2-oci-osaka`로 통일 (추천)**: 결과 파일에는 환경 이름이 안 박힌다(이름은 `record --env-name`·`attest --env` 로 **우리가** 정함, 지문만 결과에 있음). 문서 곳곳엔 `c2-a1` 이 남아 있지만 그림자 실행기 정책(`registry/c3_shadow.json`)이 이미 `c2-oci-osaka` 라서, 이쪽으로 맞추면 정책 지문이 안 바뀌어 그림자 서명을 다시 안 해도 된다(서명 전이라 어느 쪽이든 가능). 아래 `<ENV>` = `c2-oci-osaka`.
- [ ] 저장소가 그 시점 main 인지: 서명 `--version` 은 `stages.json`·절차서의 지문이라, 서명 뒤 그 파일이 바뀌면 무효. **서명 직전에 `version` 을 다시 뽑고, 서명 세션 동안 `stages.json`·`C2_HOST_RUNBOOK.md` 를 건드리는 머지 금지.**
- [ ] 이미 쓴 서명 번호: `approvals/signed.jsonl` 마지막 `seq` + 1 부터(보관함에 아직 파일이 없으면 1부터, 번호 중복은 도구가 거부).

## 0-1. 서버 결과 파일 가져오기 (읽기 전용, 22번이 열려 있는 동안 한 번)
서버에서 쓰기·삭제·설정 변경 없음. `sudo` 는 결과 폴더가 c2test 소유라 읽기용으로만 쓴다. `<…>` 는 대표 PC 에서 채운다(IP·키 경로는 이 문서에 안 적음).

**1-A 이름·지문·비밀 모양 점검** (`prototype/c2_close/c2_collect_check.py`, 대표 PC 에 저장소 체크아웃 안에 있음). 파일은 서버에 올리지 않고 표준 입력으로 흘려 보낸다:
```
cmd /c "ssh -i <키> <사용자>@<서버> sudo python3 -I - /home/c2test/c2 < prototype\c2_close\c2_collect_check.py"
```
출력 마지막 줄 `VERDICT OK` 여야 진행. `STOP` 이면 이유(PASS 아님·종류 빠짐·커밋/지문 둘 이상·비밀 모양)만 Claude 에게 붙여 줌 — 파일 내용은 붙이지 않는다. 출력의 파일 이름 9개와 sha256 을 PC 에 보관(1-C 대조용). 같은 종류 파일이 둘이면 `duplicates` 에 나오니 대표가 어느 것이 최종인지 알려 준다.

**1-B 가져오기** (바이너리 안전: PowerShell 의 `>` 는 UTF-16 으로 망가뜨리므로 `cmd /c` + tar 스트림):
```
cmd /c "ssh -i <키> <사용자>@<서버> sudo tar -C /home/c2test/c2 -cf - s3-preflight.json s3-keys.json s3-drill.json s3-restore.json s3-soak.json s3-reboot.json s3-precall.json s3-suite.json s3-leak.json > s3-results.tar"
mkdir s3-results ; tar -xf s3-results.tar -C s3-results
```
파일 이름은 1-A 출력의 이름 그대로 바꿔 쓴다(마지막 둘의 정확한 이름은 거기서 확인).

**1-C 대조** (PC 에서 지문이 서버 값과 같은지):
```
Get-FileHash -Algorithm SHA256 s3-results\*.json
```
1-A 의 sha256 과 한 줄씩 같아야 한다. 다르면 중단(전송 중 변형).

**1-D 보관함에 올리기**: `s3-results\*.json` → 보관함 `c2/<날짜>/` 로 복사·커밋(비공개 저장소, 공개 저장소 X). 이 폴더가 아래 1·2절의 `<보관함>/c2/<날짜>/`.

## 1. 기록 만들기 (Claude, 저장소 안 — 대표 키 필요 없음)
관문 · 결과 파일 · covers 는 `registry/stages.json` 의 accepts 그대로.
```
python tools/c2_host.py record --result <보관함>/c2/<날짜>/s3-preflight.json --env-name <ENV> --gate G-C2-ISOLATION --covers V6
python tools/c2_host.py record --result <보관함>/c2/<날짜>/s3-preflight.json --env-name <ENV> --gate G-P8-INTEGRITY --covers V3
python tools/c2_host.py record --result <보관함>/c2/<날짜>/s3-keys.json      --env-name <ENV> --gate G-P2-KEYS --covers V1 V2
python tools/c2_host.py record --result <보관함>/c2/<날짜>/s3-drill.json     --env-name <ENV> --gate G-1B-RESTORE --covers V5
python tools/c2_host.py record --result <보관함>/c2/<날짜>/s3-restore.json   --env-name <ENV> --gate G-1B-RESTORE --covers V5
python tools/c2_host.py record --result <보관함>/c2/<날짜>/s3-soak.json      --env-name <ENV> --gate G-HOST --covers V4
python tools/c2_host.py record --result <보관함>/c2/<날짜>/s3-reboot.json    --env-name <ENV> --gate G-HOST --covers V4
python tools/c2_host.py record --result <보관함>/c2/<날짜>/s3-precall.json   --env-name <ENV> --gate G-P3-PRECALL --covers V1 V4
python tools/c2_host.py record --result <보관함>/c2/<날짜>/s3-suite.json     --env-name <ENV> --gate G-C2-SUITE
python tools/c2_host.py record --result <보관함>/c2/<날짜>/s3-leak.json      --env-name <ENV> --gate G-P8-LEAK --covers V6
```
나온 기록을 `stages.json` 각 관문 `evidence` 에 붙이고 `environments` 에 `{"<ENV>": {"fingerprint": "<지문>", "about": "..."}}` 등록. **이 PR 은 `registry/stages.json` 을 바꾸므로 서명 뒤에 올린다(서명 버전이 안 깨지게 서명 전엔 머지 X).** `hq_core/*.py`·`tools/c2_host.py` 는 안 건드림.

## 2. 대표 PC 서명 (한 세션, 명령은 줄마다)
번호 `N` 은 0절 기준으로 이어서. 날짜는 `YYYY-MM-DD`, `until` 은 `at` 으로부터 90일 이내. `ref` = 대표가 이 승인을 말한 채팅 메시지 id(`cmsg_…`).

1. 결과 9개 attest (환경·검증 커밋·만료에 묶임):
```
python tools/approve.py attest --private <개인키> --seq N --env <ENV> --until <YYYY-MM-DD> --at <YYYY-MM-DD> --ref <cmsg_…> --ledger <보관함>/approvals/signed.jsonl <보관함>/c2/<날짜>/s3-preflight.json <보관함>/c2/<날짜>/s3-keys.json <보관함>/c2/<날짜>/s3-drill.json <보관함>/c2/<날짜>/s3-restore.json <보관함>/c2/<날짜>/s3-soak.json <보관함>/c2/<날짜>/s3-reboot.json <보관함>/c2/<날짜>/s3-precall.json <보관함>/c2/<날짜>/s3-suite.json <보관함>/c2/<날짜>/s3-leak.json
```
2. C2 단계 승인(`what=C2`):
```
python tools/approve.py version --what C2
python tools/approve.py sign --private <개인키> --seq N+1 --what C2 --scope <ENV> --version <위 출력> --until <YYYY-MM-DD> --at <YYYY-MM-DD> --ref <cmsg_…> --ledger <보관함>/approvals/signed.jsonl
```
3. G-P4-AUTH 승인(대표가 채택 카드에 답한 뒤만, `docs/A1_REMAINING_STEPS.md` 3절):
```
python tools/approve.py version --what G-P4-AUTH
python tools/approve.py sign --private <개인키> --seq N+2 --what G-P4-AUTH --scope - --version <위 출력> --until <YYYY-MM-DD> --at <YYYY-MM-DD> --ref <cmsg_…> --ledger <보관함>/approvals/signed.jsonl
```
4. 장부 줄을 보관함에 커밋·푸시(대표 PC) → 알려 주면 Claude 가 1절 PR 을 올리고 `HQ_APPROVER_FP=7f63f7036e612efc python dashboard/gates.py` 로 C2 가 `done` 으로 읽히는지 확인.

**C3 서명(`what=C3`)은 이 세션에 넣지 않는다**: 진입 관문 7개 실제 PASS 가 모두 난 뒤 한 번(런북 §3-1).

## 3. 되돌리기·주의
- 서명 번호는 되돌릴 수 없고 같은 번호 재사용 불가 → 틀리면 다음 번호로 새로 서명(덧붙이기).
- 만료되면 같은 결과 파일을 새 번호로 다시 attest(호스트 재실행 불필요, 환경·커밋 불변 조건).
- 결과 파일에 FAIL·NOT_RUN 이 하나라도 있으면 그 종류만 호스트 재실행 후 `--replaces` 로 대체.
