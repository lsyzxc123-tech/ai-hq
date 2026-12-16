"""PR 시험 깨우기 시제품 (합성 전용: 실제 dispatch·토큰·예약 연결 없음).

흐름: PR 을 연 세션 -> request() 로 요청 1건 남김 -> 깨우기 실행기 run_once() 가 claim 해서 dispatch 1회.
멱등키 = sha256(저장소|PR번호|head SHA). 같은 키는 요청도 dispatch 도 한 번만.
패턴은 ai-hq prototype/bridge/gpt_wake.py (due / 원자적 claim / 표식 / 상한) 를 따른다.
- 원자적 선점: 로컬은 O_EXCL 파일 생성 (실제 연결 땐 gpt_wake 처럼 보관함 non-force push 표식으로 대체)
- 상태 파일은 요청 키 이름만 쓰고 PR 제목·본문·수치는 받지도 저장하지도 않는다.
- 공개 로그에는 키 앞 8자리와 동작 이름만 남긴다 (저장소·PR번호·SHA 도 안 적음).
"""
import hashlib
import json
import os
import re
import time
from pathlib import Path

MAX_ATTEMPTS = 3        # dispatch 실패 재시도 상한 (처음 시도 포함)
LEASE_SEC = 300         # claim 후 이 시간 안에 끝내지 못하면 죽은 실행기로 보고 인수 가능
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def key_of(repo, pr, head):
    return hashlib.sha256(f"{repo}|{int(pr)}|{head}".encode()).hexdigest()[:32]


def _dirs(root):
    root = Path(root)
    for d in ("requests", "claims"):
        (root / d).mkdir(parents=True, exist_ok=True)
    return root


def _write_atomic(path, data):
    tmp = Path(f"{path}.{os.getpid()}.{time.monotonic_ns()}.tmp")
    tmp.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def _read(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def public_log(sink, key, action, **kw):
    """공개 로그 한 줄. 허용 칸만: 키 앞 8자리·동작·시도 횟수·사유 코드."""
    parts = [f"wake key={key[:8]} action={action}"]
    for k in ("attempt", "reason"):
        if k in kw:
            parts.append(f"{k}={kw[k]}")
    sink(" ".join(parts))


def request(root, repo, pr, head, now=None, log=print):
    """PR 생성 직후 1회. 같은 (저장소,PR,head) 는 이미 있으면 새로 만들지 않는다. → (key, created)"""
    if not REPO_RE.fullmatch(repo) or not SHA_RE.fullmatch(head) or int(pr) <= 0:
        raise ValueError("저장소·PR번호·head SHA 형식이 틀림 (제목·본문은 받지 않음)")
    root = _dirs(root)
    key = key_of(repo, pr, head)
    path = root / "requests" / f"{key}.json"
    rec = {"repo": repo, "pr": int(pr), "head": head, "state": "pending", "attempts": 0,
           "at": now if now is not None else time.time()}
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)  # 원자적: 둘이 동시에 불러도 1명만 성공
    except FileExistsError:
        public_log(log, key, "request_dup")
        return key, False
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(rec, f, sort_keys=True)
    public_log(log, key, "requested")
    return key, True


def _try_claim(root, key, runner, now):
    """claims/<key>.lock 을 O_EXCL 로 만든다. 이미 있으면 임대가 안 끝났을 땐 실패, 끝났으면 rename 으로 인수.
    한계(독립 검토 12-17): 만료 인수에는 확인-실행 틈이 있어 둘 다 성공할 수 있고, dispatch 가 LEASE_SEC 를 넘기면
    중복 dispatch 가 난다. 실제 연결 전에 세대 번호(fencing, cutover_rehearsal 방식)로 바꿔야 한다. 합성 시제품 전용."""
    lock = root / "claims" / f"{key}.lock"
    for _ in range(2):
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            cur = _read(lock)
            if cur is None:
                # 방금 O_EXCL 로 만들고 아직 쓰는 중일 수 있다 → 남의 임대로 본다(fail-closed).
                # 빈/깨진 표식이 실제 시계로 임대 시간보다 오래되면 그때만 인수한다.
                try:
                    if time.time() - os.stat(lock).st_mtime < LEASE_SEC:
                        return False
                except OSError:
                    return False
            elif now - cur.get("at", 0) < LEASE_SEC:
                return False
            stale = root / "claims" / f"{key}.stale.{runner}"
            try:
                os.rename(lock, stale)  # 동시에 여럿이 인수하려 해도 rename 은 1명만 성공
            except OSError:
                return False
            try:
                os.remove(stale)
            except OSError:
                pass
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"runner": runner, "at": now}, f)
        return True
    return False


def run_once(root, dispatch, has_result, runner="r1", now=None, log=print):
    """깨우기 실행기 1회. dispatch(repo, pr, head) -> bool(성공). has_result(repo, pr, head) -> bool(이미 시험 결과 있음).
    → 동작 목록 [(key앞8, action)]"""
    root = _dirs(root)
    now = now if now is not None else time.time()
    acts = []
    for rp in sorted((root / "requests").glob("*.json")):
        key = rp.stem
        rec = _read(rp)
        if not rec or rec.get("state") in ("done", "skipped", "exhausted"):
            continue
        if not _try_claim(root, key, runner, now):
            acts.append((key[:8], "claim_lost"))
            public_log(log, key, "claim_lost")
            continue
        lock = root / "claims" / f"{key}.lock"
        try:
            rec = _read(rp) or rec  # claim 한 뒤 다시 읽어 최신 상태로 판단
            if rec.get("state") in ("done", "skipped", "exhausted"):
                continue
            if has_result(rec["repo"], rec["pr"], rec["head"]):
                rec["state"] = "skipped"
                _write_atomic(rp, rec)
                acts.append((key[:8], "skipped"))
                public_log(log, key, "skipped", reason="result_exists")
                continue
            rec["attempts"] += 1
            try:
                ok = bool(dispatch(rec["repo"], rec["pr"], rec["head"]))
            except Exception:  # 오류 내용은 공개 로그에 안 남김 (사유 코드만)
                ok = False
            if ok:
                rec["state"] = "done"
                _write_atomic(rp, rec)
                acts.append((key[:8], "dispatched"))
                public_log(log, key, "dispatched", attempt=rec["attempts"])
            elif rec["attempts"] >= MAX_ATTEMPTS:
                rec["state"] = "exhausted"  # 더 안 부름. 사람/보고에 '시험 대기'로만 알림
                _write_atomic(rp, rec)
                acts.append((key[:8], "exhausted"))
                public_log(log, key, "exhausted", attempt=rec["attempts"], reason="dispatch_failed")
            else:
                _write_atomic(rp, rec)
                acts.append((key[:8], "retry_later"))
                public_log(log, key, "retry_later", attempt=rec["attempts"], reason="dispatch_failed")
        finally:
            try:
                os.remove(lock)  # 완료·실패 모두 임대 반납 (done/exhausted 는 상태로 막힘)
            except OSError:
                pass
    return acts
