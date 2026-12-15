#!/bin/sh
# 고정 HEAD 시험: #318(성숙도)·#322(회귀)·#315(기억)의 지정 SHA 를 임시 작업 폴더로 받아 실제 코드로 통합 흐름을 돌린다. 저장소 쓰기·네트워크(깃허브 읽기 제외)·비용 0.
# 사용: sh prototype/improve_loop/run_pinned.sh [sha318] [sha322] [sha315]   (기본 = 12-15 검증한 HEAD)
set -e
S318=${1:-6e9825fc503e6b6490e7c743ee754a7fe77fd2f1}
S322=${2:-47daae7bfaae0a8eec9f7176416f8d28a8c83e7c}
S315=${3:-19059382030841b912e0a3020efd7f8b3389bab4}
T=$(mktemp -d)
git fetch -q origin pull/318/head pull/322/head pull/315/head
git worktree add -q --detach "$T/p318" "$S318"
git worktree add -q --detach "$T/p322" "$S322"
git worktree add -q --detach "$T/p315" "$S315"
trap 'git worktree remove --force "$T/p318"; git worktree remove --force "$T/p322"; git worktree remove --force "$T/p315"; rm -rf "$T"' EXIT
PINNED_318="$T/p318" PINNED_322="$T/p322" PINNED_315="$T/p315" SIBLINGS="$(dirname "$(pwd)")" python3 -W ignore -m unittest tests.test_improve_pipeline tests.test_improve_cycle
