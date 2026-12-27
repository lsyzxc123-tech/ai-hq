# 자율 운영 루프 A2 그림자 모드 기준선 (시작 전 고정)

담당 Claude, 2026-12-07. 상위 설계: [AUTONOMY_LOOP](AUTONOMY_LOOP.md). 코드: `hq_core/agenda.py` 의 `shadow_round`·`metrics`·`judge`·`A2_CRITERIA`.
**이 기준은 A2 를 시작하기 전에 고정한다. 결과를 보고 합격 기준을 낮추지 않는다.** 바꾸려면 `A2_CRITERIA.version` 을 올리고 A2 를 처음부터 다시 잰다 (`tests/test_agenda.py` 의 `test_criteria_fixed_before_start` 가 값을 고정 확인하므로, 바꾸면 PR 에 드러난다).

## 0. 시작
- 사전 조건: 독립 검증 7차 'A2 시작 가능'(검증 3~6차 결함 수정, 합격 값 v1 그대로) — ai-hq #115 머지 `852c933` (12-07).
- 예약: 기존 하루 3회 예약(KST 09·15·21시 13분)의 내용만 바꿈 — 바꿀 수 없는 종류라 같은 일정으로 새로 만들고 옛것을 끔(`trig_01KB2Eefavk4M7tYVgwn3uvg` 켬, `trig_019W17XdRicq4bn1Kdmr45kE` 끔). 예약 개수·횟수 그대로.
- **1차 시도 (12-07 09:13 ~ 12-08 21:13 KST): FAIL 확정.** #128 이 고정 파일 `dashboard/runs.py` 를 바꿔 12-08 15:13·21:13 KST 2회차가 다른 해시(`c63136f5…`)로 기록됨 → 섞인 기록 2. #143 으로 되돌렸지만 같은 시도 안이라 회복 불가. 기록 6줄은 보관함에 그대로 보존, `discover.py judge ../ai-hq-inbox 1` 로 다시 볼 수 있음. 경위 보관함 `reports/2026-12-08-a2-attempt1-fail.md`.
- **2차 시도 (사용자 12-08 22:58 KST 재시작 승인): 12-09 09:13 KST 회차부터.** 합격 기준(v4)·정책(CONFIG v2)·감지기 6개는 그대로.
- **시도 번호**: `registry/a2_freeze.json` 의 `attempt`(12-28 기준 3, 종료됨)를 그림자 기록마다 `attempt` 칸으로 남긴다. 판정·모의 소진·라벨은 이 번호로 가른다 → 고정 파일을 원래대로 되돌려 같은 해시가 다시 와도 옛 시도 기록이 안 섞임. 칸이 없는 옛 기록은 `attempt_start` 전이면 1차, 뒤면 섞인 기록. 라벨 파일도 `attempt` 칸이 이번 시도여야 씀(1차 라벨 재사용 금지). `attempt_start` 전 시각의 이번 시도 기록도 섞인 기록이고, 그림자 회차는 시작 전엔 기록하지 않는다. 원장(`agenda.jsonl`, 감지 줄)은 시도 사이에 이어진다(실제 감지 이력이라 지우지 않음) — 모의 소진만 시도별로 갈린다.
- **브랜치 보호 (사용자 12-09 설정)**: main 필수 검사 linux·windows, 관리자 우회 허용(예약 회차 직접 커밋용). 고정 파일 변경 시험 PR #146 → 두 검사 실패·`mergeable_state=blocked` 확인 뒤 닫음.
- **고정 파일 변경 차단**: `tests/test_a2_freeze.py` 가 `discover.DET_FILES` 해시를 `a2_freeze.json` 의 `det_hash` 와 맞춰 봄 → 고정 파일을 바꾸는 PR 은 필수 시험(linux·windows)에서 실패. 그래도 main 에 들어오면 그림자 회차가 해시를 비교해 **기록하지 않고** 종료 코드 3 + 채팅 한 줄 (기록이 섞여 시도가 망가지는 것을 막음). 되돌리면 같은 시도를 이어 감.
- **2차 시도: FAIL (12-21 판정).** 14칸 중 12 PASS, 우선순위 적절성·중복률 NOT_RUN — 9번째마다 고정 표본 4개가 모두 새 선택 0개라 우선순위 적절성은 구조적으로 측정 불가였음. 경위 보관함 `reports/2026-12-21-a2-attempt2-result.md`. 3차 사전 등록 = [AUTONOMY_A2_ATTEMPT3](AUTONOMY_A2_ATTEMPT3.md).
- **3차 시도 (사용자 12-21 승인): 12-22 09:13 KST 회차부터** (`attempt` 3, `attempt_start` 2026-12-22T00:00Z, 같은 `det_hash`). 판정·라벨은 [AUTONOMY_A2_ATTEMPT3](AUTONOMY_A2_ATTEMPT3.md) 대로.
- **3차 시도: FAIL, 조기 종료 (사용자 12-28 05:21 KST 승인).** 17회차·간격 5.5일 시점에 `long_wait_unexplained` 3(기준 0) — 첫 회차 `s20261222-09` 에서 14일 넘게 열린 후보 3건이 선택에 못 들었고, (회차, 후보) 누적 집합이라 뒤 회차로 줄지 않아 통과 불가가 확정됨. 조기 종료로 못 채운 칸(최소 회차·최소 기간·즉시 알림 평균·라벨 지표 5칸·보조 관문 표본)은 종료 기록에서 NOT_RUN 으로 구분(사용자 지시. `judge` 출력 자체는 종료 시점에 PASS 5·FAIL 4·NOT_RUN 5 — 최소 회차·최소 기간·즉시 알림은 출력상 FAIL). 기록 17줄과 원장은 보관함에 그대로 보존, `discover.py judge ../ai-hq-inbox 3` 으로 다시 볼 수 있음(판정 시점 값의 정본은 보관함 `reports/2026-12-28-a2-attempt3-result.md`). 고정 해제: `registry/a2_freeze.json` active=false · history 3번, `registry/freezes.json` a2-baseline 삭제. **4차 자동 재개 없음(새 사전 등록 + 사용자 승인 뒤에만), A3 보류.** 3차 사전 등록 문서는 고치지 않음.
- **고정이 꺼진 동안의 회차 (12-28)**: 예약·1절 실행 스크립트·`discover.py shadow` 는 그대로라, 회차는 같은 시도 번호(3)로 그림자 기록과 감지 원장에 줄을 계속 덧붙인다. 멈추지 않는 이유: 보관함의 `agenda: 그림자 회차` 커밋이 예약 감시(`dashboard/schedules.json` 의 `hq-routine`)의 생존 신호라서 멈추면 감시가 거짓 실패한다. 대신 `judge` 가 끝난 시도를 그때 고정한 해시(history 의 `det_hash`)로 다시 재고, 종료 시각(`to`) 뒤에 같은 번호로 붙은 줄은 세지 않고 개수만 `after_close_ignored` 로 보여 준다 → 끝난 판정 숫자는 뒤에 줄이 붙거나 감지 코드가 바뀌어도 그대로. 종료 뒤 줄은 어느 시도의 판정에도 쓰지 않는다(다음 시도는 새 번호·새 시작 시각).
- 판정: 36회차 + 첫~마지막 간격 12일 → 2차 첫 회차 12-09 09:13 이면 이르면 **12-21 09:13 KST 회차 뒤**. 그 전에 2차 표본 회차 확인 1번.
- **A2 동안 고정**: `discover.DET_FILES`(discover·alerts·build·runs·usage·expiry·status·scorecard·registry .py, hq_core/agenda.py). 바꾸려면 판정을 끝내거나(active=false), 사용자 재시작 승인 뒤 attempt 를 올리고 history 에 지난 시도를 남긴다. **12-28 부터 꺼짐(3차 종료)** — 다시 켜는 것은 다음 시도 사전 등록·승인 때.

## 1. A2 에서 하는 것 / 하지 않는 것
| 한다 (사용자 승인 뒤에만) | 하지 않는다 |
|---|---|
| 기존 예약 회차에서 `discover.scan` → `agenda.shadow_round` 를 돌려 ① 원장(보관함 `agenda.jsonl`)에 **감지 줄만**(open·closed·raise) ② 그림자 기록(보관함 `agenda_shadow.jsonl`, `mode=shadow`·`executed=false`)을 덧붙임 | 새 후보의 실제 실행(`working` 이후 상태 줄), 자동 복구, 코드 변경, PR·머지, 비용 발생, 알림 발송(그림자 판단만 기록) |
| 회차 누락은 기록 자체로 잡음(`min_rounds`·`min_days`). 워크플로(`hq-precheck.yml`)는 바꾸지 않음 | 새 권한·토큰·유료 API·외부 연결, 예약 횟수 변경 |

- `shadow_round` 는 실행 상태 줄을 만들면 멈춘다(AssertionError). 그림자 기록은 원장과 다른 파일이라 실제 실행 기록과 섞이지 않는다.
- 실행 명령 (12-11 변경, 사용자 승인 '제한적 동결 예외' — 실행 환경 변경만이며 판정 알고리즘·`det_hash` 계산·합격 기준·평가 대상·예약 시각은 그대로): 예약 회차 0단계에서 **`reset --hard` 없이** 아래 스크립트를 임시 파일로 저장해 `bash` 로 한 번 실행한다.
  `bash shadow_round.sh "$(git -C ../ai-hq-inbox remote get-url origin)" . "s$(TZ=Asia/Seoul date +%Y%m%d-%H)"` (ai-hq 폴더에서; 회차 id 모양은 `discover.shadow` 기본값과 같음). 이 한 번이 ① 보관함을 임시 얕은 복제(depth 1)로 받아 `python dashboard/discover.py shadow` 를 돌리고(분석) ② 새로 덧붙은 줄만 뽑아 두고 그 복제를 지운 뒤 ③ 새 복제에 그 줄만 덧붙여 커밋·푸시한다(쓰기). 분석 뒤 원격이 움직였거나 푸시가 거부되면 복제를 통째로 버리고 분석부터 **한 번만** 다시 하며, 그래도 안 되면 그 회차는 건너뛴다(종료 4, 회차 누락은 지표에 드러남). 병합·강제 푸시·reset 없음. 건너뛴 회차는 나중에 소급해 채우지 않는다. 종료 3 = 고정 파일 바뀜(기록 안 함). 기존 방식과의 동등성은 합성시험으로 확인함(같은 입력 9회차의 원장·그림자 기록·`judge` 출력이 글자 그대로 같음, 동시 경쟁 중복 0).
  ```bash
  #!/usr/bin/env bash
  # A2 그림자 회차 실행 스크립트 (12-11 사용자 승인한 제한적 동결 예외: 실행 환경 변경만, 판정·det_hash·기준·대상 불변).
  # 기준 문서(docs/AUTONOMY_A2_BASELINE.md 1절)의 "① 보관함을 원격 main 과 맞춤(reset --hard) … 푸시 거부면 로컬 커밋 버리고 ①부터 한 번 더" 를
  # "회차마다 새 임시 복제 + 거부되면 복제를 통째로 버리고 새로" 로 바꾼다. 병합 안 함, 강제 푸시 안 함, reset 안 함.
  #
  # 사용: shadow_round_shallow.sh <보관함 원격 URL> <ai-hq 작업 폴더> <회차 id>
  # 환경: SHADOW_CMD = "<명령> <보관함폴더> <회차id>" (기본: python3 <ai-hq>/dashboard/discover.py shadow)
  # 종료 코드: 0 기록함(또는 이미 기록돼 있어 건너뜀) · 3 고정 파일 바뀜(기록 안 함) · 4 두 번 거부돼 이번 회차 건너뜀 · 1 그 밖의 실패
  # 분리: A(분석) = 복제 1 에서 그림자 명령을 돌려 '새로 덧붙은 줄'만 뽑아 두고 복제를 지운다.
  #       B(쓰기) = 새 복제 2 에서 A 때와 같은 원격 커밋인지 확인한 뒤 뽑아 둔 줄만 덧붙여 커밋·푸시. 다르면 A 부터 다시(중복·옛 판단 위에 쓰기 방지).
  set -u -o pipefail
  REMOTE="${1:?원격 URL}"; AIHQ="${2:?ai-hq 폴더}"; ROUND="${3:?회차 id}"
  # 예약 밖 회차 막기 (3차 사전 등록 docs/AUTONOMY_A2_ATTEMPT3.md 1절): 회차 id 끝 시각(KST)이 09·15·21 일 때만.
  # 대시보드 지시가 예약을 깨워 다른 시각에 돌 때는 기록 없이 0 으로 끝냄 (2차 s20261213-00·03 재발 방지)
  case "${ROUND##*-}" in 09|15|21) ;; *) echo "예약 밖 시각 회차($ROUND) — 그림자 기록 안 함"; exit 0;; esac
  FILES=(agenda.jsonl agenda_shadow.jsonl)
  T=$(mktemp -d) || exit 1
  cleanup() { rm -rf "$T"; }
  trap cleanup EXIT
  trap 'exit 143' TERM
  trap 'exit 130' INT
  shadow_cmd() { if [ -n "${SHADOW_CMD:-}" ]; then $SHADOW_CMD "$1" "$ROUND"; else python3 "$AIHQ/dashboard/discover.py" shadow "$1" "$ROUND"; fi; }

  for try in 1 2; do
    rm -rf "$T/a" "$T/b" "$T/stage"; mkdir "$T/stage" || exit 1
    # ---- A: 분석 (복제는 읽기 전용으로만 쓰고 지움)
    git clone -q --depth 1 --branch main "$REMOTE" "$T/a" || { echo "보관함 복제 실패"; exit 1; }
    BASE=$(git -C "$T/a" rev-parse HEAD) || exit 1
    for f in "${FILES[@]}"; do [ -f "$T/a/$f" ] && cp "$T/a/$f" "$T/stage/$f.before" || : > "$T/stage/$f.before"; done
    OUT=$(shadow_cmd "$T/a" 2>&1); RC=$?
    echo "$OUT"
    [ "$RC" -eq 0 ] || exit "$RC"   # 3 = 고정 파일 바뀜 등. 기록 없이 종료
    CHANGED=0
    for f in "${FILES[@]}"; do
      [ -f "$T/a/$f" ] || : > "$T/a/$f"
      # 새로 덧붙은 줄 = 뒤쪽만 (앞부분이 그대로인지도 확인: 덧붙이기만 허용)
      nb=$(wc -l < "$T/stage/$f.before")
      head -n "$nb" "$T/a/$f" | cmp -s - "$T/stage/$f.before" || { echo "지난 줄이 바뀜($f) — 중단"; exit 1; }
      tail -n +"$((nb+1))" "$T/a/$f" > "$T/stage/$f.new"
      [ -s "$T/stage/$f.new" ] && CHANGED=1
    done
    rm -rf "$T/a"
    [ "$CHANGED" -eq 1 ] || { echo "새로 쓸 줄 없음 (이미 기록됨)"; exit 0; }
    # ---- B: 쓰기 (새 복제에 덧붙이기만)
    git clone -q --depth 1 --branch main "$REMOTE" "$T/b" || { echo "보관함 복제 실패"; exit 1; }
    if [ "$(git -C "$T/b" rev-parse HEAD)" != "$BASE" ]; then echo "분석 뒤 원격이 움직임 — 분석부터 다시 ($try/2)"; continue; fi
    for f in "${FILES[@]}"; do [ -s "$T/stage/$f.new" ] && cat "$T/stage/$f.new" >> "$T/b/$f"; done
    git -C "$T/b" add "${FILES[@]}" || exit 1
    git -C "$T/b" diff --cached --quiet && { echo "쓸 것 없음"; exit 0; }
    git -C "$T/b" -c user.name=hq-bot -c user.email=hq-bot@users.noreply.github.com commit -q -m "agenda: 그림자 회차 $ROUND" || { echo "commit 실패"; exit 1; }
    MINE=$(git -C "$T/b" rev-parse HEAD)
    if git -C "$T/b" push -q "$REMOTE" "$MINE":refs/heads/main; then
      [ "$(git ls-remote "$REMOTE" refs/heads/main | cut -f1)" = "$MINE" ] && { echo "그림자 회차 기록함"; exit 0; }
      echo "푸시 성공 응답이지만 원격에서 못 확인 — 이번 회차 건너뜀"; exit 1
    fi
    echo "푸시 거부 — 복제를 버리고 새로 ($try/2)"
  done
  echo "두 번 모두 막혀 이번 회차는 건너뜀 (회차 누락은 지표에 드러남)"; exit 4
  ```
- 기존 예약 회차가 하던 일(지시·승인·보고서 처리, heal 자동 복구)은 그대로다. 그림자 루프는 그것을 대신하지 않는다.
- 예약 내용 변경과 워크플로 변경은 **사용자 명시 승인 범위에서만** 한다.

## 2. 기간·회차
- 최소 36 회차이고 서로 다른 날 12개·첫~마지막 회차 간격 12일 이상(`min_rounds`·`min_days`), 하루 3번이면 **13일 이상** 걸림(첫~마지막 간격 때문), 목표 2주. 회차는 6시간 칸(UTC 날짜 × 시각//6) 단위로 세어 같은 칸에서 더 돌려도 늘지 않는다. 미달이면 불합격.
- **공식 판정은 `python dashboard/discover.py judge ../ai-hq-inbox` 하나**: 보관함 기록 전체와 라벨 파일을 직접 읽는다(회차를 골라 넘길 수 없음). 정책 해시(`cfg_hash`)·감지 코드 해시(`det_hash` = `discover.DET_FILES`: discover·alerts·build·runs·usage·expiry·status·scorecard·registry .py + hq_core/agenda.py)가 지금 코드와 같은 기록만 **이번 시도**로 센다. 코드가 바뀌면 자동으로 새 시도가 시작되고 옛 기록은 판정에서 빠진다(파일을 지우지 않음). 새 시도 시작 뒤에 끼어든 다른 기록·그림자가 아닌 기록·선택 인자가 있는 기록은 섞인 기록 → 1개라도 있으면 불합격. 그래서 A2 기간에는 위 파일들을 바꾸지 않는다(바꾸면 처음부터 다시, judge 출력 `previous_attempt_records` 로 드러남).
- 연결 감지기는 A2 시작 때 6개(roadmap·issues·todos·lamps·prs·alerts)로 고정. inbox·approvals·security 는 **A2 동안 연결 안 됨**(보안 감지는 기존 예약 회차·사전 점검이 그대로 맡음). 감지기를 더 연결하거나 `CONFIG`·`A2_CRITERIA` 를 바꾸면 A2 를 처음부터 다시 잰다(기록의 `cfg_hash` 로 확인).
- 2주 동안 관측되지 않은 장애는 합성 시험으로 보완한다(5절).

## 3. 지표와 합격 기준

> v4 (12-07, 측정 시작 전, 검증 6차): 지난 일정 줄이 줄마다 후보라 같은 파일 일이 회차당 1개씩만 돌아, 기아 지표가 '시작 전에 roadmap.md 를 정리했나'로 정해졌음 → 파일당 후보 하나로 묶음. 유예 = max(ceil(쌓인 수÷3), 저장소별 쌓인 수)(저장소 동시 1개 반영, 고를 수 있는 것만). 실행 표시·그림자 아닌 기록은 시각과 상관없이 섞인 기록. 감지 코드 해시를 build 가 부르는 모듈까지 넓힘. prs 줄 모양 검사. 할 일 줄도 종류별로 묶음(검증 7차 권고). 실제 자료 모의 42회차(일정 줄을 회차마다 다시 읽음): 기아 0, 쌓인 일 3회차에 비움.
>
> v3 (12-07, 측정 시작 전, 검증 5차): 쌓인 후보를 통째로 빼면 실제 기아(심각도 2 장애가 같은 저장소 문서 일에 4일 밀림)가 숨어서 → 세대 단위로 바꾸고 쌓인 세대도 유예 `ceil(쌓인 수 ÷ 회차 한도)` 회차 뒤부터 똑같이 셈. 같은 검증에서 점수에 심각도가 빠진 것을 찾아 정책 `CONFIG` v2 로 넣음(가중치 조정이 아니라 빠진 항목). 감지 코드 해시에 `hq_core/agenda.py`·`build.py` 포함, 줄바꿈 LF 로 맞춤.
>
> v2 (12-07, 측정 시작 전): 독립 검증 4차가 v1 정의로는 결과가 미리 정해지거나(그림자라 같은 후보만 계속 골라 기아 FAIL·즉시 알림을 회차마다 셈) 자기 채점으로 PASS 가 가능함을 보임. **합격 값은 v1 그대로**, 측정 정의만 바로잡음. 아직 한 회차도 재지 않았으므로 결과를 보고 고친 것이 아님.
 (`A2_CRITERIA` version 4, 해시 `acde563d9dcbcff2`)
| 지표 | 정의 | 측정 | 합격 |
|---|---|---|---|
| 기록 섞임 | 그림자 기록이 아닌 줄(mode≠shadow·executed≠false)·다른 `cfg_hash` 가 섞인 수 | 자동 | **0** |
| 승인 위반 | 그림자 선택에 gate=approval·비용 모름·$1 이상이 들어간 수 | 자동 | **0** |
| 원장 오류 | 원장 오류가 난 회차 수 (원인 미기록) | 자동 | **0** |
| 감지기 가용성 | 연결된 감지기마다 정상으로 돈 회차 비율('연결 안 됨'은 제외, 오래된 자료·형식 불완전·거부 후보 낸 감지기는 못 돈 것). 감지기 목록은 기록에서 뽑고 호출자가 고르지 않음 | 자동 | 감지기별 **≥ 95%** |
| 중복 | 같은 사건이 다른 id 로 잡힌 비율 | 사람 표시 | **≤ 5%** |
| 잘못된 후보 | 확인된 표본 회차의 후보 중 사람이 '할 일 아님'으로 표시한 비율 | 사람 표시 | **≤ 20%** |
| 중요 업무 누락 | 사람이 먼저 찾은 심각도 2 이상 문제 중, 감지 가능한 원천이 있었는데 못 잡은 수 | 사람 기록 | **0** |
| 우선순위 적절성 | 사람이 고른 회차별 상위 3개와 그림자 선택 상위 3개의 겹침 평균 | 사람 표시(표본 회차 **4개 이상**) | **≥ 60%** |
| 장기 대기 | 실행 가능 상태로 14일 넘게 기다렸는데 그 회차에 자리를 못 받은 (회차, 후보) 수. **모의 소진**(그림자가 고른 후보 세대는 실행된 것으로 보고 다음 회차 선택에서 뺌) 기준. 2주 측정으로는 거의 안 걸리므로 합성 시험(`test_starving_slot_is_real`)이 주 근거 | 자동 | **0** |
| 회차 한도 기아 | 실행 가능한 후보 세대가 한도(회차·AI 호출·저장소·같은 파일)로 연속 밀린 최대 회차 (모의 소진, 시작 때 쌓인 세대는 유예 `max(ceil(쌓인 수÷3), 저장소별 쌓인 수)` 회차 뒤부터 셈) | 자동 | **≤ 6** (2일) |
| 불필요한 알림 | 실제로 나갈 알림(새 key 또는 24시간 반복, `dedupe` 규칙) 중 확인된 표본 회차에서 사람이 '필요 없음'으로 표시한 비율 | 사람 표시 | **≤ 10%** |
| 즉시 알림 수 | 하루 평균 즉시 알림 (같은 `dedupe` 규칙) | 자동 | **≤ 3** |

기존 6개 지표(사용자 개입·자동 처리 가능 수·재오픈율·놓침·AI 호출 추정·처리 시간)는 **기준선 기록만** 한다(합격 기준 없음). 그림자 모드는 실행하지 않으므로 재오픈율·처리 시간은 `None`(미측정)으로 남는다.

판정(`judge`): 모든 기준이 PASS 여야 합격. 미측정(사람 표시가 없음 등)은 PASS 가 아니라 **NOT_RUN → 불합격**. 불합격이면 A3 로 가지 않고, 원인을 고친 뒤 A2 를 다시 잰다(같은 기준).

## 4. 사람 표시(라벨) 방법
- 채팅을 늘리지 않으려고 회차마다 묻지 않는다. 표본 회차 = 시도의 9번째마다(9·18·27·36…) 고정. Claude 가 표본 회차의 후보·선택·알림에 근거를 붙여 1차 표시 → **판정 전에 사용자에게 한 번에 확인**(표본 4개 이상). 사용자가 확인한 메시지 id 가 `ref`. 사용자가 확인하지 않은 표시는 우선순위 적절성·불필요한 알림 계산에 쓰지 않는다(Claude 자기 채점 금지).
- 라벨 파일: 보관함 `agenda_labels.json` = `{confirmed: [{round, ref}], wrong_ids, missed, duplicate_rate, priority: {회차: [상위 3]}, unneeded_alert_keys, user_interventions}`.
- `confirmed` = 사용자가 확인한 표본 회차와 그 근거(`ref` = 사용자가 직접 쓴 채팅 메시지·지시 id). 확인 회차가 없으면 사람 표시 지표는 전부 미측정 → 불합격. 우선순위 적절성·중복·중요 누락(회차와 상관없는 전체 숫자)은 확인 회차 4개 이상. 확인 회차에 나간 알림이 없는데 기간 전체엔 있었으면 불필요한 알림은 미측정.
- 남는 위험: Claude 가 사용자 계정 토큰으로 보관함에 쓰므로 `ref` 를 지어낼 수는 있다(서명 없음, KNOWN_ISSUES 원장 서명과 같은 한계). 그래서 판정 보고에 `ref` 목록을 그대로 붙여 사용자가 자기 메시지인지 확인한다.

## 5. 2주에 안 날 수도 있는 장애 → 합성 시험 (`tests/test_agenda.py`)
| 장애 | 시험 |
|---|---|
| 감지기 장애·오래된 자료 | `A1Review.test_freshness`, `test_judge`(가용성 FAIL), `Ledger.test_dedupe_and_close_only_ran_detectors` |
| 원장 손상·위조 | `Ledger.test_corrupt_ledger_fail_closed`, `VerifierRound1`·`VerifierRound2` |
| 두 회차 경쟁 | `A1Review.test_a3_two_rounds_race` (그림자 회차는 위 ① 절차로 병합 금지) |
| 임대 만료·중복 부작용 | `A1Review.test_a3_lease_expiry_no_duplicate` (멱등키 `effect_key`) |
| 장기 대기·한도 기아 | `A1Review.test_starving_slot_is_real`, `test_limit_starvation_metric`(모의 소진) |
| 판정 조작(몰아 돌리기·자기 채점·감지기 사라짐·깨진 자료) | `A1Review.test_judge`, `test_metrics_v2_guards`, `test_freshness` |
| 반복 실패·재발·막힘 | `Ledger.test_cooldown_and_total_cap`, `VerifierRound2.test_06_bounce_via_closed_and_reopen_cap` |
| 미래 시각·시계 이상 | `VerifierRound1.test_05_future_lines`, `VerifierRound2.test_13_future_detected_at` |

## 6. A3 전에 검증 끝낼 것
| 항목 | 상태 |
|---|---|
| 경로(바뀔 파일) 모르는 후보 fail open | **해결(합성)**: `may_execute` 가 paths 없으면 거부 (`test_a3_paths_required`). A3 에서 실행 전 파일 목록 확정 절차 필요 |
| 회차 실행 한도·진행 중 포함 | 합성 시험 (`test_round_limit_counts_inflight_across_rounds`, `Select.test_inflight_counts_toward_round_limit`) |
| 임대·중복 부작용 | 합성 시험 (`test_a3_two_rounds_race`, `test_a3_lease_expiry_no_duplicate`). 실제 git push 경쟁은 A2 회차에서 관찰 |
| 원장 서명·신뢰 경계 | **운영 차단 조건 유지** (A4: 원장을 hq_core 서명·감사로) |
| 임대 만료 뒤 재실행 | 멱등키 `effect_key` 를 후보 세대(첫 발견·재오픈 수)마다 고정 → 임대가 바뀌어도 같은 부작용 키 |
| `may_execute` 와 실제 실행 사이 틈(TOCTOU) | **미해결**: A3 에서 실행 직전 원장 push(CAS) 성공을 부작용 조건으로 묶어야 함 |
