#!/bin/sh
# 고정 HEAD 시험: 본사 main(#318 성숙도·#315 기억이 머지된 지점)과 #322(회귀) 지정 SHA 를 임시 작업 폴더로 받아 실제 코드로 통합 흐름을 돌린다.
# 저장소 쓰기 없음, 비용 0. 시험 프로세스는 자격증명 없는 빈 환경(env -i)에서 돌고, 후보 시험 실행은 prototype/improve_loop/isolate.py 격리 안에서만 돈다.
# 받은 SHA 가 다르면 중단. #322 는 GPT 검토에서 아직 HOLD 이므로 이 조합은 '최종 검증된 조합'이 아니다(HOLD 해소 뒤 SHA 인자로 다시).
# 사용: sh prototype/improve_loop/run_pinned.sh [main_sha] [sha322]
set -e
SMAIN=${1:-999cc356ec52aa5273d0a2782bb26ffc85206299}
S322=${2:-241692cd77453527f0b0fd5edc39b1d540a55924}
T=$(mktemp -d)
trap 'for d in main p322; do git worktree remove --force "$T/$d" 2>/dev/null || true; done; rm -rf "$T"' EXIT
git fetch -q origin main pull/322/head
git worktree add -q --detach "$T/main" "$SMAIN"
git worktree add -q --detach "$T/p322" "$S322"
for p in main:$SMAIN p322:$S322; do test "$(git -C "$T/${p%%:*}" rev-parse HEAD)" = "${p##*:}" || { echo "고정 SHA 불일치 ${p%%:*}"; exit 3; }; done
env -i PATH=/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin HOME="$T" LANG=C.UTF-8 PINNED_318="$T/main" PINNED_315="$T/main" PINNED_322="$T/p322" \
  SIBLINGS="$(dirname "$(pwd)")" python3 -W ignore -m unittest tests.test_improve_pipeline tests.test_improve_cycle
