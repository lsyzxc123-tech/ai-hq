# C2 실제 호스트 격리 검증 절차서 (Claude, 2026-12-07)

> 운영 전환 C2 = 실제 호스트에서 **합성 자료만**으로 돌려 보는 단계. 실데이터·실모델·외부 연결·운영 비밀값·비용 없음.
> 이 문서와 `tools/c2_host.py` 는 합성 범위에서 준비한 것이다. **호스트에서 실제로 돌리는 것은 사용자 승인(C2 단계 승인) 뒤.**
> 판정 원본 `registry/stages.json` (관문 `required_for` 의 `C2.entry`·`C2.first_run`·`C2.exit`), 판정기 `python dashboard/gates.py`.

## 0. 시점 3개 (순환 의존 없음)

| 시점 | 필요한 것 | 수준 |
|---|---|---|
| 진입 전 | C1 완료 · 이 절차서(`plan`) · 진입 관문 합성 PASS(G-P2-KEYS·G-P2-MIGRATE·G-P8-INTEGRITY·G-P8-LEAK·G-C2-ISOLATION) · **호스트 승인**(사용자, cmsg 기록) | 합성 + 승인 |
| 최초 실행 전 | 그 호스트에서 `preflight` PASS → G-C2-ISOLATION·G-P8-INTEGRITY·G-P2-KEYS 실제 PASS(권한·무결성·네트워크 차단) | 실제 |
| C2 종료 전 | 보안·복원·부하·유출 실제 PASS: G-P8-LEAK·G-P2-MIGRATE·G-1B-RESTORE·G-P2-RESTORE·G-HOST·G-P3-PRECALL·G-P4-SINGLE | 실제 |

진입에는 실제 증거가 필요 없다 (실제 증거는 그 호스트에서만 나오므로). 대신 실제 증거 없이는 **최초 실행도 종료도 없다.** 실제 증거 요구 수준은 낮추지 않는다.

## 1. 호스트 준비 (사용자 결정 뒤, 비용 $0)

1. 호스트: 사용자 PC(WSL2 아님, Linux ext4·xfs 또는 Windows 고정 디스크) 또는 OCI 무료 A1. 운영 중인 것과 **다른 사용자 계정**.
2. 전용 빈 폴더 하나(`DATA`). 기존 운영 경로(보관함·기존 체크아웃·예약 작업 폴더)는 `--protect` 로 모두 적는다.
3. 외부 연결 차단: Linux `unshare -n` 또는 방화벽 나가는 연결 거부, Windows 방화벽 나가는 연결 차단 규칙. 프록시 환경 변수 없음.
4. 운영 비밀값 없음: 그 계정의 환경 변수·`~/.git-credentials`·`gh` 로그인·SSH 키·OCI·AWS 설정 없음. 서명 키는 시험 중 도구가 매번 새로 만든다(`HQ_TEST_` 이름만 허용, 값은 읽지 않음).
5. 자원 한도: Linux `systemd-run --user --scope -p MemoryMax=2G -p TasksMax=256` (또는 `ulimit -v`·`-u`), 디스크 여유 1GB 이상. Windows 는 한도 확인을 못 하면 `NOT_RUN` → 진행 안 함.
6. 코드: 검증 커밋(40자 SHA)을 받아 둔다. 런타임 지문 = `python -c "from hq_core import integrity as i;print(i.manifest_digest(i.manifest('.')))"` (CI 에서 같은 커밋으로 낸 값과 대조).

## 2. 실행 (격리된 셸 안에서)

```
python tools/c2_host.py fingerprint --data DATA/fp                    # 환경 지문 (OS·런타임·DB·파일 시스템·런타임 지문)
python tools/c2_host.py preflight --data DATA/1 --protect 운영경로 ... --commit SHA --expect 지문 --out preflight.json
python tools/c2_host.py drill     --data DATA/2 --protect 운영경로 ... --commit SHA --expect 지문 --out drill.json
python tools/c2_host.py suite     --data DATA/3 --protect 운영경로 ... --commit SHA --expect 지문 --out suite.json
```

- `--out` 은 저장소·보호 경로·자료 폴더 밖의 새 파일 (예: `~/c2-results/`). 관리자·root 계정이면 FAIL.
- 명령마다 **새 빈 폴더**(DATA/1·2·3). drill·suite 는 파일을 믿지 않고 시작 직전에 그 폴더로 사전 점검을 다시 돌려 PASS 일 때만 실행하고, 끝나면 보호 경로가 그대로인지 다시 본다.
- `preflight` 검사: 전용 빈 폴더 · 보호 경로(있어야 하고, 2만 파일 넘으면 더 좁게) 분리 · 저장소 밖 · 외부 연결 차단(IPv4·IPv6·여러 포트·이름 풀이, 연결 시도만) · 운영 비밀값 없음(이름만: TOKEN·KEY·SECRET·AUTH·DATABASE_URL 등) · 자원 한도 · 디스크 · 중지 파일 · 커밋·작업 트리 깨끗함·런타임 지문.
- `drill`: 합성 작업 → 중지 파일(`DATA/2/STOP`) 확인 → 정지 → 스냅샷·무결성·작업 수 대조 → 정지 중 새 작업 안 받음.
- `suite`: 같은 커밋 전체 시험. 출력은 그 폴더 `suite.log` 에만 (화면에 안 냄). 시험 임시 폴더도 격리되도록 `TMPDIR`(Windows `TEMP`)을 전용 폴더로.
- 언제든 멈추기: 그 폴더에 `STOP` 파일. 그다음 정지·재개는 `hq_core` 승인 절차(`resume_clock`)만.
- 결과 하나라도 FAIL·NOT_RUN 이면 멈추고 보고. 고친 뒤 다시 돌린 PASS 는 `replaces` 로 그 FAIL 을 대체(FAIL 기록은 남김).

## 3. 증거 남기기

1. 결과 파일을 비공개 보관함 `ai-hq-inbox/c2/<날짜>/` 에 커밋 (공개 저장소에 올리지 않음).
2. `python tools/c2_host.py record --result ../ai-hq-inbox/c2/<날짜>/preflight.json --env-name c2-<호스트> --gate G-C2-ISOLATION --covers V6` → 나온 기록을 `stages.json` 그 관문 `evidence` 에 붙임. 관문 `accepts` 가 그 결과 종류(preflight·drill·suite)로 증명할 수 있는 항목만 받는다: G-C2-ISOLATION preflight→V6·drill→V5, G-P8-INTEGRITY preflight→V3, G-1B-RESTORE drill→V5, G-P2-KEYS suite→V1·V2, G-HOST suite→V4, G-P3-PRECALL suite→V1·V4.
   - `accepts` 가 없는 관문(G-P2-RESTORE·G-P2-MIGRATE·G-P4-SINGLE·G-P8-LEAK 등)은 실제 검증 도구가 아직 없어 실제 PASS 를 못 받는다 → C2 종료 전에 도구를 더 만든다(합성 범위 개발).
3. 결과 파일의 result·commit·fingerprint 가 기록과 같아야 PASS 로 센다 (판정기가 파일 내용까지 대조).
4. `stages.json` `environments` 에 `{"c2-<호스트>": {"fingerprint": "<지문>", "about": "..."}}` 등록. 운영 환경(OS·Python·SQLite·파일 시스템·런타임)이 바뀌면 지문이 달라져 RECHECK.
5. `python dashboard/gates.py` 로 최초 실행·종료 남은 항목 확인. 결과 파일이 없거나 지문이 다르면 PASS 로 안 센다.

## 4. 하지 않는 것

실데이터·실모델·유료 API·계열사 토큰·외부 알림·예약 변경·OCI 배포·권한 확대. 전부 C3 이후 각자의 승인 관문(REAL·A3·A4·LESSON·ISOLATION).
