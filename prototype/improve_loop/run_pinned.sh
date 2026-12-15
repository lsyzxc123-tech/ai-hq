#!/bin/sh
# 고정 HEAD 시험: #318(성숙도)·#322(회귀)·#315(기억)의 지정 SHA 를 임시 작업 폴더로 받아 실제 코드로 통합 흐름을 돌린다.
# 저장소 쓰기 없음, 비용 0. 시험 프로세스는 자격증명 없는 빈 환경(env -i)에서 돈다. 받은 SHA 가 다르면 중단.
# 사용: sh prototype/improve_loop/run_pinned.sh [sha318] [sha322] [sha315]   (기본 = 12-16 GPT 검토 뒤 HEAD)
set -e
S318=${1:-3fa426554641caa1d43f828bad21bf2c12e8f1db}
S322=${2:-75ea040a4444aba1b4213881b9f6ba426099b350}
S315=${3:-19059382030841b912e0a3020efd7f8b3389bab4}
T=$(mktemp -d)
trap 'for d in p318 p322 p315; do git worktree remove --force "$T/$d" 2>/dev/null || true; done; rm -rf "$T"' EXIT
git fetch -q origin pull/318/head pull/322/head pull/315/head
git worktree add -q --detach "$T/p318" "$S318"
git worktree add -q --detach "$T/p322" "$S322"
git worktree add -q --detach "$T/p315" "$S315"
for p in p318:$S318 p322:$S322 p315:$S315; do test "$(git -C "$T/${p%%:*}" rev-parse HEAD)" = "${p##*:}" || { echo "고정 SHA 불일치 ${p%%:*}"; exit 3; }; done
env -i PATH=/usr/local/bin:/usr/bin:/bin HOME="$T" LANG=C.UTF-8 PINNED_318="$T/p318" PINNED_322="$T/p322" PINNED_315="$T/p315" \
  SIBLINGS="$(dirname "$(pwd)")" python3 -W ignore -m unittest tests.test_improve_pipeline tests.test_improve_cycle
