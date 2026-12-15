#!/bin/sh
# 고정 HEAD 시험: #318(성숙도)·#322(회귀)의 지정 SHA 를 임시 작업 폴더로 받아 실제 코드로 통합 흐름을 돌린다. 저장소 쓰기·네트워크(깃허브 읽기 제외)·비용 0.
# 사용: sh prototype/improve_loop/run_pinned.sh [sha318] [sha322]   (기본 = 12-15 검증한 HEAD)
set -e
S318=${1:-3fa426554641caa1d43f828bad21bf2c12e8f1db}
S322=${2:-75ea040a4444aba1b4213881b9f6ba426099b350}
T=$(mktemp -d)
trap 'git worktree remove --force "$T/p318"; git worktree remove --force "$T/p322"; rm -rf "$T"' EXIT
git fetch -q origin pull/318/head pull/322/head
git worktree add -q --detach "$T/p318" "$S318"
git worktree add -q --detach "$T/p322" "$S322"
for p in p318:$S318 p322:$S322; do test "$(git -C "$T/${p%%:*}" rev-parse HEAD)" = "${p##*:}" || { echo "고정 SHA 불일치 ${p%%:*}"; exit 3; }; done
# 시험 프로세스는 자격증명 없는 빈 환경에서 (토큰·API 키·git 설정을 물려받지 않음)
env -i PATH=/usr/local/bin:/usr/bin:/bin HOME="$T" LANG=C.UTF-8 PINNED_318="$T/p318" PINNED_322="$T/p322" SIBLINGS="$(dirname "$(pwd)")" python3 -W ignore -m unittest tests.test_improve_pipeline
