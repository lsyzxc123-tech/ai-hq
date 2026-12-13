#!/usr/bin/env bash
# 암호화된 본사 사이트(site/)를 ai-hq-dashboard main 에 올린다. 일반 커밋 푸시만 쓴다 (저장소 규칙이 강제 푸시·삭제를 막음, 12-10).
# 내용은 매번 통째로 바꾸되 기록은 이어 붙인다. 푸시가 거부되면 최신 상태를 다시 받아 그 위에 올린다(최대 3회).
#
# 안전 규칙 (하나라도 어기면 게시하지 않고 종료 코드 1 — 불완전한 사이트를 올리지 않는다):
#  - 복사·삭제·add·commit 어느 단계든 실패하면 즉시 중단. 푸시는 '내가 만든 커밋'이 있을 때만 한다.
#  - 필수 산출물(site/index.html)이 비어 있거나 없으면 중단. 복사 뒤에도 원본과 같은지 확인.
#  - 푸시가 성공이라고 해도 원격 main 이 내 커밋(또는 그 뒤 커밋)인지 다시 확인해야 성공 처리.
#  - 최신성: HQ_RUN_START_TS(이 실행의 첫 단계에서 찍은 시각)가 있어야 한다. 없거나 숫자가 아니면 중단.
#    원격 main 의 마지막 커밋 시각이 그 시각보다 뒤(>)면 이 실행이 시작된 뒤 다른 게시가 이미 있었다는 뜻이므로 덮어쓰지 않고 건너뛴다(성공 0).
#    같은 초는 덮어쓴다(그 게시는 이 실행의 자료보다 먼저 만들어진 것).
# 실행: 저장소 루트에서 bash dashboard/publish_site.sh   (환경: HQ_DASHBOARD_TOKEN, HQ_RUN_START_TS, 선택 HQ_SITE_CNAME. 시험용으로만 HQ_DASHBOARD_REMOTE_URL)
set -u -o pipefail
die() { echo "게시 중단 — $*"; exit 1; }
SITE_DIR="${SITE_DIR:-$(pwd)/site}"
if [ -z "${HQ_DASHBOARD_TOKEN:-}" ] && [ -z "${HQ_DASHBOARD_REMOTE_URL:-}" ]; then die "HQ_DASHBOARD_TOKEN 없음"; fi
case "${HQ_RUN_START_TS:-}" in ''|*[!0-9]*) die "HQ_RUN_START_TS(실행 시작 시각)가 없거나 숫자가 아님";; esac
START_TS="$HQ_RUN_START_TS"
SITE_CNAME="${HQ_SITE_CNAME:-}"
# 도메인 한 개만, 소문자·숫자·하이픈·점, 점 1개 이상 (다른 글자가 섞이면 게시하지 않음 — 이상한 값이 공개 저장소에 올라가지 않게)
CNAME_RE='^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?[.])+[a-z]{2,63}$'   # 문자열 전체에 맞춤(grep -x 는 줄마다라 줄바꿈 낀 값을 통과시킴)
if [ -n "$SITE_CNAME" ] && { [ "${#SITE_CNAME}" -gt 253 ] || ! [[ "$SITE_CNAME" =~ $CNAME_RE ]]; }; then die "HQ_SITE_CNAME 모양이 이상함"; fi
[ -d "$SITE_DIR" ] || die "site 폴더 없음"
[ -s "$SITE_DIR/index.html" ] || die "필수 산출물 site/index.html 이 없거나 비어 있음"
URL="${HQ_DASHBOARD_REMOTE_URL:-https://x-access-token:${HQ_DASHBOARD_TOKEN:-}@github.com/lsyzxc123-tech/ai-hq-dashboard.git}"
WORK=$(mktemp -d) || die "임시 폴더 만들기 실패"
trap 'rm -rf "$WORK"' EXIT
HERE=$(pwd)
SLEEP="${HQ_PUBLISH_RETRY_SLEEP:-}"

for i in 1 2 3; do
  cd "$HERE" || die "작업 폴더 이동 실패"
  rm -rf "$WORK/repo"
  if ! git clone -q --depth 1 --branch main "$URL" "$WORK/repo" 2>/dev/null; then
    # main 이 아직 없는 빈 저장소일 때만 새로 시작한다. 그 밖의 읽기 실패(권한·네트워크)는 재시도.
    if git ls-remote --exit-code "$URL" >/dev/null 2>&1 && ! git ls-remote --exit-code --heads "$URL" main >/dev/null 2>&1; then
      git init -q -b main "$WORK/repo" || die "빈 저장소 초기화 실패"
    else
      echo "게시 저장소 읽기 실패 ($i/3)"; sleep "${SLEEP:-$((i*10))}"; continue
    fi
  fi
  cd "$WORK/repo" || die "받은 저장소로 이동 실패"
  HEAD_TS=$(git log -1 --format=%ct 2>/dev/null || echo 0)
  case "$HEAD_TS" in ''|*[!0-9]*) die "원격 마지막 커밋 시각을 못 읽음";; esac
  if [ "$HEAD_TS" -gt "$START_TS" ]; then echo "게시 건너뜀 — 이 실행이 시작된 뒤 더 새 게시가 이미 올라와 있음"; exit 0; fi

  find . -mindepth 1 -maxdepth 1 ! -name .git -exec rm -rf {} + || die "옛 내용 지우기 실패"
  cp -a "$SITE_DIR"/. . || die "사이트 복사 실패"
  [ -s index.html ] && cmp -s "$SITE_DIR/index.html" index.html || die "복사 뒤 index.html 이 원본과 다름"
  # 사용자 지정 도메인 (선택, 2026-12-12): 저장소 변수 HQ_SITE_CNAME 이 있을 때만 CNAME 파일을 남긴다.
  # 위에서 옛 내용을 통째로 지우므로, 이 줄이 없으면 GitHub Pages 의 사용자 지정 도메인이 게시 때마다 풀린다. 비우면 지금과 같음(파일 없음).
  if [ -n "$SITE_CNAME" ]; then printf '%s\n' "$SITE_CNAME" > CNAME || die "CNAME 쓰기 실패"; fi
  git add -A || die "git add 실패"
  git diff --cached --quiet --exit-code && { echo "게시 내용 변화 없음"; exit 0; }
  BEFORE=$(git rev-parse -q --verify HEAD 2>/dev/null || echo none)
  git -c user.name=hq-bot -c user.email=hq-bot@users.noreply.github.com commit -q -m "본사 대시보드 갱신 $(TZ=Asia/Seoul date '+%F %H:%M') KST" || die "git commit 실패"
  MINE=$(git rev-parse HEAD) || die "내 커밋 확인 실패"
  [ -n "$MINE" ] && [ "$MINE" != "$BEFORE" ] || die "내 커밋이 만들어지지 않음"

  if git push -q "$URL" "$MINE":refs/heads/main; then
    # 푸시 성공 응답만 믿지 않고 원격 main 이 내 커밋 이후인지 확인
    REMOTE=$(git ls-remote "$URL" refs/heads/main 2>/dev/null | cut -f1)
    if [ "$REMOTE" = "$MINE" ]; then echo "게시 완료"; exit 0; fi
    if [ -n "$REMOTE" ] && git fetch -q --depth 50 "$URL" main 2>/dev/null && git merge-base --is-ancestor "$MINE" FETCH_HEAD 2>/dev/null; then
      echo "게시 완료 (이후 다른 게시가 더 올라옴)"; exit 0
    fi
    die "푸시는 성공으로 답했지만 원격 main 에서 내 커밋을 확인하지 못함"
  fi
  echo "게시 실패 ($i/3) — 최신 상태를 다시 받아 재시도"
  sleep "${SLEEP:-$((i*10))}"
done
die "3번 모두 푸시 실패 — HQ_DASHBOARD_TOKEN 권한(Contents 읽기·쓰기)·브랜치 규칙을 확인하세요"
