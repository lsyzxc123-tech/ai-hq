#!/usr/bin/env bash
# 암호화된 본사 사이트(site/)를 ai-hq-dashboard main 에 올린다. 일반 커밋 푸시만 쓴다 (저장소 규칙이 강제 푸시·삭제를 막음, 12-10).
# 내용은 매번 통째로 바꾸되 기록은 이어 붙인다. 푸시가 거부되면 최신 상태를 다시 받아 그 위에 올린다(최대 3회).
# 이 실행이 시작된 뒤 더 새 게시가 이미 올라와 있으면 덮어쓰지 않고 건너뛴다.
# 실행: 저장소 루트에서 bash dashboard/publish_site.sh   (환경: HQ_DASHBOARD_TOKEN. 시험용으로만 HQ_DASHBOARD_REMOTE_URL)
set -u
SITE_DIR="${SITE_DIR:-$(pwd)/site}"
if [ -z "${HQ_DASHBOARD_TOKEN:-}" ] && [ -z "${HQ_DASHBOARD_REMOTE_URL:-}" ]; then echo "HQ_DASHBOARD_TOKEN 없음 — 게시 생략"; exit 1; fi
[ -d "$SITE_DIR" ] || { echo "site 폴더 없음 — 게시 못 함"; exit 1; }
URL="${HQ_DASHBOARD_REMOTE_URL:-https://x-access-token:${HQ_DASHBOARD_TOKEN:-}@github.com/lsyzxc123-tech/ai-hq-dashboard.git}"
START_TS=$(date +%s)
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
HERE=$(pwd)
for i in 1 2 3; do
  cd "$HERE" || exit 1
  rm -rf "$WORK/repo"
  if ! git clone -q --depth 1 --branch main "$URL" "$WORK/repo" 2>/dev/null; then
    # main 이 아직 없는 빈 저장소일 때만 새로 시작한다. 그 밖의 읽기 실패(권한·네트워크)는 재시도.
    if git ls-remote --exit-code "$URL" >/dev/null 2>&1 && ! git ls-remote --exit-code --heads "$URL" main >/dev/null 2>&1; then
      git init -q -b main "$WORK/repo"
    else
      echo "게시 저장소 읽기 실패 ($i/3)"; sleep $(( ${HQ_PUBLISH_RETRY_SLEEP:-$((i*10))} )); continue
    fi
  fi
  cd "$WORK/repo" || exit 1
  HEAD_TS=$(git log -1 --format=%ct 2>/dev/null || echo 0)
  if [ "${HEAD_TS:-0}" -gt "$START_TS" ]; then echo "게시 건너뜀 — 이 실행이 시작된 뒤 더 새 게시가 이미 올라와 있음"; exit 0; fi
  find . -mindepth 1 -maxdepth 1 ! -name .git -exec rm -rf {} +
  cp -a "$SITE_DIR"/. .
  git add -A
  if git diff --cached --quiet; then echo "게시 내용 변화 없음"; exit 0; fi
  git -c user.name=hq-bot -c user.email=hq-bot@users.noreply.github.com commit -q -m "본사 대시보드 갱신 $(TZ=Asia/Seoul date '+%F %H:%M') KST"
  if git push -q "$URL" HEAD:main; then echo "게시 완료"; exit 0; fi
  echo "게시 실패 ($i/3) — 최신 상태를 다시 받아 재시도"
  sleep $(( ${HQ_PUBLISH_RETRY_SLEEP:-$((i*10))} ))
done
echo "게시 실패 — HQ_DASHBOARD_TOKEN 권한(Contents 읽기·쓰기)·브랜치 규칙을 확인하세요"
exit 1
