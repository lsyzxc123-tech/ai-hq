"""박동 push (시제품, 합성 시험만). A1 tick 이 로컬에 쓴 heartbeat.json 을 보관함 status/ 파일 하나로 올리는 로직.

실제 GitHub 호출은 put(path, text, sha, branch) 로 주입한다 (운영 연결·토큰 0). tick 을 절대 깨뜨리지 않는다: 예외 없음, 실패는 결과 문자열로만.
 - 올리는 내용은 허용 목록 키(at·status·tick)만. 단계 출력·경보 줄·경로·호스트는 넣지 않는다 (보관함은 비공개지만 최소 노출).
 - 커밋이 생기려면 내용이 매번 달라야 하므로 at(회차 시각)이 항상 들어간다. 같은 회차 재실행은 건너뜀.
 - 올리는 간격: push_min(기본 30분) 이상이거나 상태가 바뀌었을 때. 외부 감시 기준(stale 90분)보다 짧아야 한다.
 - sha 충돌(다른 쪽이 먼저 씀)은 최신 sha 로 한 번만 다시 시도.
반환: PUSHED · SKIP_INTERVAL · SKIP_SAME_TICK · NO_HEARTBEAT · BAD_HEARTBEAT · CONFLICT · FAIL
"""
import json
from datetime import datetime, timedelta, timezone

ALLOWED = ("at", "status", "tick")
BRANCH = "heartbeat"   # main 이 아닌 전용 브랜치에만 쓴다 (main 커밋 수·bridge 100개 한도 보호)


def _t(s):
    t = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise ValueError("시간대 없음")
    return t.astimezone(timezone.utc)


def body(hb):
    return json.dumps({k: hb[k] for k in ALLOWED if k in hb}, ensure_ascii=False, sort_keys=True)


def push(hb_text, last, put, get_sha, path, now, push_min=30, branch=BRANCH):
    """hb_text: 로컬 heartbeat.json 내용(없으면 None). last: {'at','status','tick'} 마지막 성공 push 기록 또는 None.
    put(path, text, sha, branch)->'ok'|'conflict'|'error'. get_sha(path, branch)->sha|None|'error'. 반환 (결과, 새 last)."""
    if not check_branch(branch):
        return "FAIL", last
    if hb_text is None:
        return "NO_HEARTBEAT", last
    try:
        hb = json.loads(hb_text)
        at = _t(hb["at"])
        status = hb["status"]
    except (ValueError, KeyError, TypeError):
        return "BAD_HEARTBEAT", last
    if last and last.get("at") == hb["at"]:
        return "SKIP_SAME_TICK", last
    if last and last.get("status") == status:
        try:
            if now - _t(last["pushed"]) < timedelta(minutes=push_min):
                return "SKIP_INTERVAL", last
        except (ValueError, KeyError, TypeError):
            pass
    text = body(hb)
    for attempt in range(2):
        sha = get_sha(path, branch)
        if sha == "error":
            return "FAIL", last
        r = put(path, text, sha, branch)
        if r == "ok":
            return "PUSHED", {"at": hb["at"], "status": status, "pushed": now.strftime("%Y-%m-%dT%H:%M:%SZ")}
        if r != "conflict":
            return "FAIL", last
    return "CONFLICT", last


def check_branch(branch):
    """main 에 쓰려는 설정을 막는 안전 검사: 박동은 main·기본 브랜치에 쓰지 않는다."""
    return branch not in ("main", "master", "")
