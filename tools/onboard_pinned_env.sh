#!/bin/sh
# 편입 연결 시험용 고정 HEAD 작업 트리 만들기 (읽기·로컬만, 푸시 없음). 사용: sh tools/onboard_pinned_env.sh /tmp/pinned
# 각 브랜치의 현재 HEAD 를 합쳐서 본다. 머지된 PR 은 이미 main 에 있으니 'already up to date' 로 넘어간다.
set -e
OUT="${1:-/tmp/pinned}"
git worktree add -q --detach "$OUT" origin/main
cd "$OUT"
for b in "$@"; do :; done
for br in claude/project-thread-6n2xem claude/project-thread-kxzibr claude/project-thread-03u74u; do
  git fetch -q origin "$br" 2>/dev/null && git merge -q --no-edit "origin/$br" -m "pin $br" || true
done
git rev-parse --short HEAD
