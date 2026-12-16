#!/bin/sh
# 고정 HEAD 시험: 본사 main 한 지점(#318 성숙도·#315 기억·#365 회귀/격리 가 모두 머지된 SHA)을 임시 작업 폴더로 받아 실제 코드로 통합 흐름을 돌린다.
# 저장소 쓰기 없음, 비용 0. 시험 프로세스는 자격증명 없는 빈 환경(env -i)에서 돌고, 후보 시험 실행은 tools/regress/jail.py(#365) 격리 안에서만 돈다.
# 받은 SHA 가 다르면 중단. 사용: sh prototype/improve_loop/run_pinned.sh [main_sha] [시험 모듈...]
set -e
SMAIN=${1:-85cbdc912257e9e783fef351c68fc162d3cd0229}
[ $# -gt 0 ] && shift
MODS=${*:-tests.test_improve_pipeline tests.test_improve_cycle}
T=$(mktemp -d)
trap 'git worktree remove --force "$T/main" 2>/dev/null || true; rm -rf "$T"' EXIT
git fetch -q origin main
git worktree add -q --detach "$T/main" "$SMAIN"
test "$(git -C "$T/main" rev-parse HEAD)" = "$SMAIN" || { echo "고정 SHA 불일치 main"; exit 3; }
env -i PATH=/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin HOME="$T" LANG=C.UTF-8 PINNED_318="$T/main" PINNED_322="$T/main" PINNED_315="$T/main" \
  SIBLINGS="$(dirname "$(pwd)")" python3 -W ignore -m unittest $MODS
