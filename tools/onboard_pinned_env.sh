#!/bin/sh
# 편입 연결 시험용 고정 HEAD 작업 트리 (읽기·로컬만, 푸시 없음).
# 사용: sh tools/onboard_pinned_env.sh <출력 폴더> <main 40자 SHA> <브랜치>=<40자 SHA> [<브랜치>=<40자 SHA> ...]
# 정확한 SHA 만 받는다: 받아온 커밋이 적은 SHA 와 다르거나, 가져오기·병합이 실패하면 즉시 중단(종료 코드 1, 부분 조합 없음).
set -eu
fail() { echo "중단: $*" >&2; exit 1; }
[ "$#" -ge 3 ] || fail "인자 부족 (출력 폴더, main SHA, 브랜치=SHA 1개 이상)"
OUT="$1"; MAIN_SHA="$2"; shift 2
sha40() { printf '%s' "$1" | grep -Eq '^[0-9a-f]{40}$'; }
sha40 "$MAIN_SHA" || fail "main SHA 는 40자 소문자 16진수"
[ ! -e "$OUT" ] || fail "출력 폴더가 이미 있음: $OUT"
git fetch -q origin main || fail "main 가져오기 실패"
git cat-file -e "$MAIN_SHA^{commit}" 2>/dev/null || fail "main 에 그 SHA 없음: $MAIN_SHA"
git merge-base --is-ancestor "$MAIN_SHA" origin/main || fail "SHA 가 origin/main 안에 없음: $MAIN_SHA"
git worktree add -q --detach "$OUT" "$MAIN_SHA" || fail "작업 트리 만들기 실패"
cleanup() { git worktree remove --force "$OUT" 2>/dev/null || true; }
cd "$OUT"
for pair in "$@"; do
  br="${pair%%=*}"; want="${pair#*=}"
  [ "$br" != "$pair" ] || { cd - >/dev/null; cleanup; fail "형식 오류(브랜치=SHA): $pair"; }
  sha40 "$want" || { cd - >/dev/null; cleanup; fail "SHA 형식 오류: $pair"; }
  git fetch -q origin "$br" || { cd - >/dev/null; cleanup; fail "가져오기 실패: $br"; }
  got="$(git rev-parse FETCH_HEAD)"
  [ "$got" = "$want" ] || { cd - >/dev/null; cleanup; fail "SHA 불일치 $br: 원격 $got ≠ 기대 $want"; }
  if ! git merge -q --no-edit "$want" -m "pin $br"; then
    git merge --abort 2>/dev/null || true; cd - >/dev/null; cleanup; fail "병합 충돌: $br"
  fi
  git merge-base --is-ancestor "$want" HEAD || { cd - >/dev/null; cleanup; fail "병합 뒤 $want 가 HEAD 에 없음"; }
  echo "pinned $br $want"
done
echo "head $(git rev-parse HEAD)"
