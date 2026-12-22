# C2 실제 호스트 격리 검증 절차서 (Claude, 2026-12-07)

> 운영 전환 C2 = 실제 호스트에서 **합성 자료만**으로 돌려 보는 단계. 실데이터·실모델·외부 연결·운영 비밀값·비용 없음.
> 이 문서와 `tools/c2_host.py` 는 합성 범위에서 준비한 것이다. **호스트에서 실제로 돌리는 것은 사용자 승인(C2 단계 승인) 뒤.**
> 판정 원본 `registry/stages.json` (관문 `required_for` 의 `C2.entry`·`C2.first_run`·`C2.exit`), 판정기 `python dashboard/gates.py`.

## 0. 시점 3개 (순환 의존 없음)

| 시점 | 필요한 것 | 수준 |
|---|---|---|
| 진입 전 | C1 완료 · 이 절차서(`plan`) · 진입 관문 합성 PASS · **호스트 승인**(사용자, cmsg 기록, 승인 `env` = 등록된 그 호스트 환경 이름) | 합성 + 승인 |
| 최초 실행 전 | 그 호스트에서 **정적 점검만**: `preflight`(G-C2-ISOLATION·G-P8-INTEGRITY) · `keys`(G-P2-KEYS) 실제 PASS | 실제 |
| C2 종료 전 | 실행 점검: `drill`+`restore`(G-1B-RESTORE) · `soak`+`reboot`(G-HOST) · `precall`(G-P3-PRECALL) · `leak`(G-P8-LEAK) · `suite`(G-C2-SUITE) 실제 PASS | 실제 |
| C3 진입 전 | `sidefx`(G-1B-SIDEFX) · `anchor`(G-P2-RESTORE) · `migrate`(G-P2-MIGRATE) · `single`(G-P4-SINGLE) · `sign`(G-P6-SIGN) · `store`(G-P7-STORE) 실제 PASS. 점검 종류는 있으나 **혼자서는 PASS 못 하는 것이 있다**(아래 표의 NOT_RUN 칸 — 운영 코드가 먼저). G-P8-ALERT 는 점검 종류 없음(아래) | 실제 |

- 최초 실행 전 관문은 **작업을 돌리지 않는 점검**(preflight·keys)만 요구 → drill·suite 같은 실행 점검이 자기 자신을 막는 순환이 없다 (시험 tests/test_hq_c2_trust.py).
- **증거는 환경을 섞지 않는다**: 단계 승인의 `env` 한 곳에서 나온 실제 PASS 만 그 단계에 센다. 관문 하나도 검사 항목·종류를 한 환경이 모두 채워야 한다 (PC 결과 + OCI 결과를 합쳐 PASS 불가). 기능 활성화는 관문들의 실제 증거 환경이 같아야 한다.
- 진입에는 실제 증거가 필요 없다 (실제 증거는 그 호스트에서만 나오므로). 실제 증거 요구 수준은 낮추지 않는다.
- **suite(같은 커밋 전체 합성 시험)는 G-C2-SUITE 만 증명한다.** suite PASS 로 G-P2-KEYS·G-P3-PRECALL 을 닫지 않는다 — 각 관문은 자기 전용 점검 종류만 받는다(`accepts`)·모두 있어야 한다(`require`).

## 1. 호스트 (사용자 결정 뒤, 비용 $0)

**1순위 OCI 무료 A1 (오사카, 2 OCPU · 12GB).** 사용자 결정 전 확인할 것:
- 자리: 오사카 A1 은 자주 "Out of capacity". 기존 저장소 `oci-auto-retry` 가 자리 확보 재시도를 하지만 **켜기·Apply 는 그 저장소 규칙상 승인 대상**.
- 비용 (Oracle 문서 Always Free Resources, 12-06 확인): A1 무료분 = 월 1,500 OCPU시간·9,000 GB시간 = **합계 2 OCPU·12GB**(예전 4·24 에서 절반), 블록+부트 볼륨 합계 200GB·백업 5개, **홈 리전에서만**(오사카가 홈 리전이어야 함). PAYG 로 올렸으면 넘는 만큼 과금 → 모양을 정확히 2 OCPU·12GB·부트 50~100GB 로 고정, 다른 A1 인스턴스 없음 확인, 예산 경보 $1.
- 7일 동안 CPU·네트워크·메모리 사용이 20% 미만이면 Oracle 이 회수할 수 있음 → C2 는 기간을 정해 몰아서 돌리고, 회수돼도 운영 영향 없음(합성 자료만).
- 격리: 인스턴스 메타데이터(169.254.169.254)·IAM: 인스턴스 주체(동적 그룹·정책) **만들지 않음**, 메타데이터는 호스트 방화벽에서 시험 계정 차단(`iptables -A OUTPUT -m owner --uid-owner <시험계정> -j REJECT` — 나가는 연결 전체 거부에 포함). 보안 목록은 들어오는 SSH(사용자 IP 만)만, 나가는 것은 OS 패키지 설치 끝나면 거부. preflight 가 169.254.169.254:80 연결 시도로 확인.
- OCI 콘솔 계정·API 키·`~/.oci` 는 그 서버에 두지 않는다 (preflight 가 이름으로 확인).

**기존 운영과 완전 분리 (preflight `separation`·`credentials`·`network`·`protect` 가 확인).**
- C2 호스트는 지금 운영(예약 작업·대시보드 게시·보관함·계열사 실행)이 도는 기계·계정이 아니다. OCI 서버엔 운영을 올리지 않는다.
- 시험 계정에서 Claude Code 등 운영 AI 를 돌리지 않는다(명령은 사용자가 직접). 시험 계정 홈에 비공개 보관함 체크아웃(숨은 폴더·bare 복제 포함)(또는 보관함을 원격으로 둔 저장소)·운영 AI 설정(`~/.claude` 등)·운영 자격 증명이 있으면 FAIL.
- 공유 폴더·네트워크 드라이브·동기화 폴더(OneDrive·Dropbox 등)를 쓰지 않는다. 결과 파일은 사용자가 직접 옮겨 보관함에 커밋한다.
- 같은 기계에서 사전 시험을 할 때(PC 대안) 운영 경로는 모두 `--protect` 로 적는다.

**대안: 사용자 PC 격리 사전 시험** (자리가 끝내 안 나면). Linux ext4·xfs (WSL2 아님). Windows 는 preflight·drill·suite 만 되고 keys(소유자)·soak(메모리)·reboot(부팅 식별자)를 확인 못 해 C2 를 끝낼 수 없다. **PC 결과는 PC 환경 지문으로 기록되고 OCI 실제 검증을 대신하지 않는다** — OCI 로 옮기면 지문이 달라 RECHECK, 같은 절차를 다시 돌린다.

공통 준비:
1. 운영 중인 것과 **다른 OS 사용자 계정**(관리자·root 아님). 승인 키(`--approval-key`)와 제어 DB(`--control-db`)는 다른 계정 소유로, 시험 계정은 읽기만(제어 DB)/못 읽음(키) — `keys` 가 확인.
2. 전용 빈 폴더 하나(`DATA`). 기존 운영 경로(보관함·기존 체크아웃·예약 작업 폴더)는 `--protect` 로 모두 적는다.
3. 외부 연결 차단: Linux `unshare -n` 또는 계정 단위 방화벽 거부, Windows 방화벽 나가는 연결 차단 규칙. 프록시 환경 변수 없음.
4. 운영 비밀값 없음: 그 계정의 환경 변수·`~/.git-credentials`·`gh` 로그인·SSH 키·OCI·AWS 설정 없음. 서명 키는 시험 중 도구가 매번 새로 만든다(`HQ_TEST_` 이름만 허용, 값은 읽지 않음). `keys` 는 서명 관련 환경 변수가 아예 없어야 PASS.
5. 자원 한도: Linux `systemd-run --user --scope -p MemoryMax=2G -p TasksMax=256` (또는 `ulimit -v`·`-u`), 디스크 여유 1GB 이상. Windows 는 한도 확인을 못 하면 `NOT_RUN` → 진행 안 함.
6. 코드: 검증 커밋(40자 SHA)을 받아 둔다. 런타임 지문 = `python -c "from hq_core import integrity as i;print(i.manifest_digest(i.manifest('.')))"` (CI 에서 같은 커밋으로 낸 값과 대조).

## 2. 실행 (격리된 셸 안에서, 순서대로)

공통 인자 `C="--protect 운영경로 ... --commit SHA --expect 지문"`, 명령마다 **새 빈 폴더**.

```
python tools/c2_host.py fingerprint --data DATA/fp
python tools/c2_host.py preflight --data DATA/1 $C --out ~/c2/preflight.json
python tools/c2_host.py keys      --data DATA/2 $C --approval-key 키경로 --control-db 제어DB --out ~/c2/keys.json
#   ── 여기까지 PASS·기록 = 최초 실행 가능 ──
python tools/c2_host.py drill     --data DATA/3 $C --out ~/c2/drill.json
python tools/c2_host.py restore   --data DATA/4 $C --out ~/c2/restore.json
python tools/c2_host.py soak      --data DATA/5 $C --minutes 60 --out ~/c2/soak.json
#   (호스트 재부팅)
python tools/c2_host.py reboot    --data DATA/6 $C --previous ~/c2/soak.json --out ~/c2/reboot.json   # soak 결과 파일 그대로
python tools/c2_host.py precall   --data DATA/7 $C --out ~/c2/precall.json
python tools/c2_host.py suite     --data DATA/8 $C --out ~/c2/suite.json
python tools/c2_host.py leak      --data DATA/9 $C --scan 저장소 --scan 로그폴더 --scan 백업폴더 --out ~/c2/leak.json
#   ── C3 진입 종류 (C3 승인 뒤. 종류마다 새 빈 폴더) ──
python tools/c2_host.py sidefx    --data DATA/10 $C --out ~/c2/sidefx.json
python tools/c2_host.py anchor    --data DATA/11 $C --out ~/c2/anchor.json
python tools/c2_host.py migrate   --data DATA/12 $C --out ~/c2/migrate.json
python tools/c2_host.py single    --data DATA/13 $C --out ~/c2/single.json
python tools/c2_host.py sign      --data DATA/14 $C --out ~/c2/sign.json
python tools/c2_host.py store     --data DATA/15 $C --out ~/c2/store.json
```

| 종류 | 확인하는 것 (모두 PASS 여야 그 종류 PASS) | 관문 |
|---|---|---|
| preflight | 전용 빈 폴더·보호 경로 분리·저장소 밖·외부 연결 차단(메타데이터 포함)·운영 비밀값 없음·자원 한도·디스크·중지 파일·커밋·작업 트리·런타임 지문 | G-C2-ISOLATION, G-P8-INTEGRITY |
| keys | 승인 키 못 읽음·키 소유자가 다른 계정·제어 DB·저널 파일 쓰기 불가·키와 DB 위 모든 폴더(sticky 제외)에 쓰기 불가(폴더째 바꿔치기 방지)·서명 환경 변수 없음. 확인한 실제 경로를 결과에 남김(서명 전 사용자가 봄) | G-P2-KEYS |
| drill | 합성 작업 → 중지 파일 → 정지 → 스냅샷·무결성·작업 수 → 정지 중 새 작업 거부 | G-1B-RESTORE |
| restore | 정지 안 한 운영 중 큐의 스냅샷을 새 위치에 실제 복원 → 절차대로 운영자 정지 → 정지 유지·승인 재개·실행 중이던 작업 재실행 안 함·과거 승인 무효. 같은 부팅 복원의 **자체 감지는 아직 못 함**(`self_detected` 기록, G-P2-RESTORE·C3) | G-1B-RESTORE |
| soak | 최소 60분 연속·작업 처리·죽은 실행기 임대 회수·메모리 상한 | G-HOST |
| reboot | 그 soak 결과 파일(같은 커밋 PASS)의 큐만 연다 · 큐에 남은 부팅 식별자가 서명된 soak 결과의 것과 같고 지금과 다름 · 단조 시계가 다시 시작됨 · 큐가 **스스로** 재시작 감지해 정지(사유 restart). 결과에 soak 파일 지문 → 판정기가 같은 관문의 soak 증거와 연결 | G-HOST |
| precall | 호출 직전 통제 시험만(승인 자원·비용 한도·민감도 하한·재시도 상한, 모의 실행기·실제 모델 호출 없음), 0개 실행은 FAIL. 실제 모델 켜기 전 통제는 G-P3-PRECALL-LIVE(REAL 활성화 전) 별도 | G-P3-PRECALL |
| suite | 같은 커밋 전체 합성 시험 (출력은 폴더 `suite.log` 에만), 0개 실행은 FAIL | G-C2-SUITE |
| leak | `--scan` 경로마다(저장소·로그·백업 각각) 파일이 1개 이상이어야 하고, 자격 증명 모양 문자열 — 경로별 파일 수·발견 수만 기록, 찾은 글자는 남기지 않음. 압축 백업은 풀어서 지정 | G-P8-LEAK |

**C3 진입 종류** — 관문의 통제 시험을 호스트에서 돌리고(precall 방식, 0개 실행·**건너뜀(skip)이 하나라도 있으면 FAIL**: 이 호스트에서 안 돈 시험은 증거 아님. `migrate` 의 백업 복원 시험은 호스트에 git·age 가 있어야 돌아감 — 없으면 FAIL 이니 먼저 설치 확인), 시험으로는 못 보이는 운영 사실 1개를 따로 본다. 그 사실을 아직 못 보이면 **NOT_RUN** 이라 종류가 혼자 PASS 하지 못한다(관문 기준을 낮추지 않음, 도구 지문이 묶여 있어 점검을 붙이려면 이 도구를 검토받아 고쳐야 함).

| 종류 | 호스트에서 돌리는 통제 시험 | 시험으로 못 보이는 사실 (현재 결과) | 관문 |
|---|---|---|---|
| sidefx | V5 긴급 중단·복구·정산(실행 중이던 작업 재실행 안 함·비용 모름 동결·사람 정산), 멱등키 충돌 거부, 서버 중단 중 작업 재실행 안 함 | `glue_in_operation` — 한 작업 종류=한 실행기·결과 확인 뒤 완료(OPS_GLUE G6~G8)를 운영 접착 함수가 하는지. 접착 함수(`hq_core/glue.py`)와 그 시험(`test_hq_glue_ops`)은 이 종류가 돌리지만, 운영 실행기가 그것을 거친다는 확인은 없음 → **NOT_RUN** | G-1B-SIDEFX |
| anchor | 원장 기준점(끝 줄 잘림·고쳐 쓰기·옛 백업·기준점 되돌림·재생성 차단), 복원 표시·복원 줄 | `hub_restore_detect` — 정지 안 한 운영 큐의 복원본이 스스로 멈추는지(실측). DB 밖 기준점(`Queue(anchor=…)`, 기준점 파일·복원본·정지 사유 `restore`·새 작업 거부)으로 실측 → 통과하면 PASS. 운영 큐에 기준점을 쓰는 것은 별도 승인(`adopt_anchor` 절차) | G-P2-RESTORE |
| migrate | 마이그레이션 원자성·실패 뒤 재열기, 백업→복원 왕복·손상·잘림·바꿔치기 거부, 원장 디스크 가득(쓰기 실패)·손상 큐 fail-closed | `disk_alarm` — 경보 함수(`dashboard/watchdog.py disk_alerts`)가 기준 위·아래·못 읽음에서 맞게 울리는지 실측. 예약·알림에 연결하는 것은 별도 승인 → **NOT_RUN** | G-P2-MIGRATE |
| single | 진입점 전부 분류(우회 경로 없음), 동시 claim 배타, claim 순서 | `glue_in_operation` (위와 같음; 추가 갭: 경계 훅은 프로세스 메모리라 같은 DB 를 연 다른 Hub 프로세스는 접착을 안 거치고 claim 가능 — 부모 Queue 는 정책 강제 뒤 차단됨 → 호스트 권한 분리나 DB 안 허가 표로 닫는 것은 C4 설계 결정) → **NOT_RUN** | G-P4-SINGLE |
| sign | 장부 정정·수기 줄 서명·덧붙이기 전용 저장(`finance_store`)과 서명 사슬 보강(`signed_log` 사슬 키·strict·부분 쓰기·잠금) 시험 | `store_host_probe` — 이 호스트의 파일 시스템에서 변조·잘림·위조·재생·찢긴 줄·쓰기 실패·잠금을 실제로 잡는지 임시 로그로 실측(실패하면 FAIL). `store_in_operation` — 운영 장부가 이 방식으로 저장되는지: 연결 없음 → **NOT_RUN** | G-P6-SIGN |
| store | 교훈 추가·평가 줄 서명·덧붙이기 전용 저장(`memory_store`)과 같은 서명 사슬 시험 | 위와 같음 → **NOT_RUN**(운영 교훈 저장 연결 전) | G-P7-STORE |

- **G-P8-ALERT 는 점검 종류가 없다**: '실제 전달 확인'에 외부 연결이 필요한데 C2 는 외부 연결 차단 → C3 설계에서 전달 경로와 함께 (Micro 감시, C2 뒤). G-P6-SIGN·G-P7-STORE 는 위 표의 sign·store 로 붙였다.

- `--out` 은 저장소·보호 경로·자료 폴더 밖의 새 파일. 관리자·root 계정이면 FAIL.
- preflight 외 종류는 파일을 믿지 않고 시작 직전에 그 폴더로 사전 점검을 다시 돌려 PASS 일 때만 실행하고, 끝나면 보호 경로가 그대로인지 다시 본다. 시험 임시 폴더(TMPDIR·TEMP·TMP)는 전용 폴더 안.
- 결과 파일에 생성 도구 지문(`tool_sha` = 그 커밋의 tools/c2_host.py, 줄바꿈 통일)이 들어간다. 다른 커밋·실수로 바뀐 도구의 결과를 거르는 용도일 뿐 **위조 방지는 아니다** (누구나 그 값을 적을 수 있음). 위조 방지 = 3절 사용자 서명.
- 언제든 멈추기: 그 폴더에 `STOP` 파일. 그다음 정지·재개는 `hq_core` 승인 절차(`resume_clock`)만.
- 결과 하나라도 FAIL·NOT_RUN 이면 멈추고 보고. 고친 뒤 다시 돌린 PASS 는 `replaces` 로 그 FAIL 을 대체(FAIL 기록은 남김).

## 3. 증거 남기기

1. 결과 파일을 비공개 보관함 `ai-hq-inbox/c2/<날짜>/` 에 커밋 (공개 저장소에 올리지 않음).
2. `python tools/c2_host.py record --result ../ai-hq-inbox/c2/<날짜>/keys.json --env-name c2-<호스트> --gate G-P2-KEYS --covers V1 V2` → 나온 기록을 `stages.json` 그 관문 `evidence` 에 붙임.
3. **사용자 서명** (사용자 장치에서): 호스트에서 직접 돌린 결과 파일마다 `python tools/approve.py attest --private … --seq N --env c2-<호스트> --until YYYY-MM-DD --at YYYY-MM-DD --ref cmsg_… --ledger ai-hq-inbox/approvals/signed.jsonl ~/c2/*.json` → 출력 줄을 그 장부 끝에. 서명은 그 결과 파일 지문·환경·검증 커밋·만료일에 묶인다. 서명 없는(또는 다른 환경·커밋·만료된) 결과 파일은 실제 PASS 로 안 센다. 만료되면 같은 파일을 새 번호로 다시 서명해 갱신한다(호스트 재실행은 필요 없음, 환경·커밋은 그대로여야 함).
4. 판정기가 확인하는 것: 사용자 서명(환경·커밋·만료) · 결과 파일 지문·내용(result·commit·fingerprint) · 결과 종류가 관문 `accepts` 에 있음 · covers ⊆ 그 종류가 증명할 수 있는 항목 · 그 종류의 검사 항목 전부 PASS · 생성 도구 지문 · 환경 지문 등록 · 관문 `require` 종류 전부.
5. `stages.json` `environments` 에 `{"c2-<호스트>": {"fingerprint": "<지문>", "about": "..."}}` 등록. 운영 환경이 바뀌면 지문이 달라져 RECHECK.
6. `python dashboard/gates.py` 로 최초 실행·종료 남은 항목 확인.

## 3-1. 서명 승인 (C3·C4·기능 활성화)

hq_core 감사 서명은 대칭 키(HMAC)라 사용자 승인 증명으로 못 쓴다. 사용자 Ed25519 키로 서명한 승인만 `audit:<번호>` 로 인정(`dashboard/gates.py ledger_check`).
1. **개인 키는 사용자 장치에서만.** 사용자 PC(저장소 체크아웃, `pip install cryptography`)에서 한 번: `python tools/approve.py keygen --private <개인 폴더>/approver.key` (저장소·보관함 안이면 도구가 거부, 파일 권한 소유자만). 출력된 공개 키와 지문을 채팅에 올림. `registry/approver.pub` = `<공개 키>` + 줄바꿈 + `ref <그 메시지 cmsg_…>` (이 파일 변경 = 보안 승인 대상). 개인 키는 Claude·저장소·보관함·채팅·C2 호스트 어디에도 두지 않는다.
2. **지문 고정 (필수).** 사용자가 직접 저장소 변수 `HQ_APPROVER_FP`(Settings → Secrets and variables → Actions → Variables)에 지문 16자를 넣는다. 판정기는 이 고정값이 **없거나** 공개 키와 다르면 서명 승인·실제 증거를 하나도 인정하지 않는다. 로컬 확인: `HQ_APPROVER_FP=<지문> python dashboard/gates.py`.
3. 승인할 때: `python tools/approve.py version --what C3` 로 대상의 지금 버전을 보고, `python tools/approve.py sign --private … --seq N --what C3 --scope c2-<호스트> --version <버전> --until YYYY-MM-DD --at YYYY-MM-DD --ref cmsg_… --ledger ai-hq-inbox/approvals/signed.jsonl` → 한 줄을 그 장부 끝에. 단계 승인 `approval` = `{by: user, at, ref, env: c2-<호스트>, audit: N}`.
   - 대상(`what`) 하나 · 범위(`scope` = 그 단계 승인의 환경, 관문 승인처럼 호스트와 무관하면 `-`) · 버전(대상 정의와 절차서의 지문 — 승인 뒤 정의·절차서가 바뀌면 무효, 다시 승인) · 유효 기간(`at` 부터 `until` 까지, 최대 90일 — `at` 전에는 효력 없음, 도구가 90일 넘는 서명 거부) · 날짜·채팅 메시지가 모두 맞아야 인정.
   - 사용자 키로 서명이 확인된 줄만 센다 — 위조·변조·깨진 줄은 무시하고 판정기가 개수를 보고, 같은 번호를 두 번 서명하면 그 번호는 무효. `--ledger` 는 필수이고 이미 쓴 번호를 거부한다.
4. 공개 키·지문 고정이 없으면 서명 승인은 UNVERIFIED (C3·C4·활성화 불가, 실제 PASS 없음).

## 4. 하지 않는 것

실데이터·실모델·유료 API·계열사 토큰·외부 알림·예약 변경·OCI 배포·권한 확대. 전부 C3 이후 각자의 승인 관문(REAL·A3·A4·LESSON·ISOLATION).

## 5. 증명 칸 (S3 PC 안내 등 단계 실행 — 2026-12-22)
판정용 기록이다. 위 절차·규칙을 바꾸지 않고, 어떤 동작도 새로 켜지 않는다. 읽는 곳은 `prototype/followup/manuals.py`(형식 검사)와 약속 장부 `promises.json` 의 `manual_proof`(PASS·FAIL·WAIT·OVERDUE·UNKNOWN 판정). 증거 칸 글의 `{이름}` 자리는 장부 probe.params 로 채운다. 사람이 말로 닫는 증거는 두지 않는다.
서버 실행 단계 결과 파일의 `result` 가 증거다. 절차·도구는 바꾸지 않는다.

```proof
{
 "manual": "s3-pc-guide",
 "process": "## 2. 실행 (격리된 셸 안에서, 순서대로)",
 "tools": [
  "tools/c2_host.py",
  "tools/c3_facts.py",
  "tools/approve.py"
 ],
 "proofs": [
  {
   "id": "host-script-pin",
   "kind": "sha_equals",
   "what": "실행한 점검 도구 지문이 고정한 값과 같다 (다르면 근거가 반대)",
   "repo": "ai-hq",
   "path": "tools/c2_host.py",
   "sha256": "{c2_sha256}"
  },
  {
   "id": "step-result",
   "kind": "result_pass",
   "what": "단계 결과 파일(<kind>.result.json)의 result 가 PASS (FAIL 이면 근거가 반대, NOT_RUN 이면 아직)",
   "repo": "ai-hq-inbox",
   "path": "{result_path}"
  },
  {
   "id": "pc-capture",
   "kind": "file_exists",
   "what": "대표 PC 화면 캡처가 보관함에 올라왔다",
   "repo": "ai-hq-inbox",
   "path": "{capture_path}"
  }
 ]
}
```
