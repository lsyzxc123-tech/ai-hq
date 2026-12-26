"""고정 복사본 묶음: 만들기·검증·활성화·되돌리기. 표준 라이브러리만, 네트워크 없음.

묶음 = 불변 폴더 `sets/<digest12>/` (files/ + MANIFEST.json). 활성 표시 = `current` 한 줄(원자적 교체), 내역 = `history.jsonl` 덧붙이기.
복사본은 원본 저장소를 읽기만 해서 만들고, 원본에 쓰지 않는다. 결과는 판정 자료와 섞이지 않게 항상 COPY_NOT_FOR_VERDICT 표시."""
import hashlib
import json
import os
import re
import shutil
import tempfile
import time

CONTRACT = "hq.c3copy.v1"
LABEL = "COPY_NOT_FOR_VERDICT"
ALLOW = ("ledger/shadow_book.csv", "ledger/shadow_equity.csv")   # 공개 이름만; 값은 여기 없음
MAX_FILE = 5_000_000
SHA = re.compile(r"[0-9a-f]{64}")
COMMIT = re.compile(r"[0-9a-f]{40}")
DIG12 = re.compile(r"[0-9a-f]{12}")
SECRET = re.compile(rb"(?i)(api[_-]?key|secret|token|password|passwd|BEGIN [A-Z ]*PRIVATE KEY|sk-ant-|ghp_|github_pat_)")


class CopyError(Exception):
    pass


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def _digest(files, commit):
    return _sha(json.dumps({"contract": CONTRACT, "commit": commit, "files": files}, sort_keys=True,
                           separators=(",", ":")).encode())


def _read_regular(path):
    if os.path.islink(path) or not os.path.isfile(path):
        raise CopyError("일반 파일만 허용 (링크·폴더 거부)")
    if os.path.getsize(path) > MAX_FILE:
        raise CopyError("파일이 너무 큼")
    with open(path, "rb") as f:
        return f.read()


def build(src_root, commit, root, now=None):
    """원본 폴더(읽기만)에서 허용 파일만 복사본 묶음으로. commit = 원본 저장소 HEAD(40자 16진) — 호출자가 방금 읽어 넣는다."""
    if not isinstance(commit, str) or not COMMIT.fullmatch(commit):
        raise CopyError("기준 커밋은 40자 16진")
    entries, blobs = [], {}
    for rel in ALLOW:
        b = _read_regular(os.path.join(src_root, rel))
        if SECRET.search(b):
            raise CopyError(f"비밀값 의심 문자열: {rel}")
        entries.append({"path": rel, "sha256": _sha(b), "size": len(b)})
        blobs[rel] = b
    dig = _digest(entries, commit)
    dest = os.path.join(root, "sets", dig[:12])
    if os.path.exists(dest):
        raise CopyError("같은 묶음이 이미 있음(불변)")
    os.makedirs(os.path.join(root, "sets"), mode=0o755, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix=".build-", dir=os.path.join(root, "sets"))
    try:
        for rel, b in blobs.items():
            p = os.path.join(tmp, "files", rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "xb") as f:
                f.write(b)
            os.chmod(p, 0o444)
        man = {"contract": CONTRACT, "label": LABEL, "source_commit": commit, "files": entries, "digest": dig,
               "created_at": int(time.time() if now is None else now)}
        with open(os.path.join(tmp, "MANIFEST.json"), "x") as f:
            json.dump(man, f, sort_keys=True)
        os.chmod(os.path.join(tmp, "MANIFEST.json"), 0o444)
        for dp, dn, _ in os.walk(tmp):   # mkdtemp 는 0700 — 서비스 계정이 읽을 수 있게 폴더만 0755 (파일은 0444 그대로)
            os.chmod(dp, 0o755)
        os.rename(tmp, dest)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return dig


def verify(set_dir):
    """묶음 폴더를 처음부터 다시 검증. 맞으면 (매니페스트, {경로: 바이트}), 아니면 CopyError."""
    mp = os.path.join(set_dir, "MANIFEST.json")
    try:
        man = json.loads(_read_regular(mp))
    except (ValueError, OSError) as e:
        raise CopyError(f"매니페스트 읽기 실패: {type(e).__name__}")
    if not isinstance(man, dict) or set(man) != {"contract", "label", "source_commit", "files", "digest", "created_at"}:
        raise CopyError("매니페스트 칸 불일치")
    if man["contract"] != CONTRACT or man["label"] != LABEL:
        raise CopyError("계약·표시 불일치")
    if not (isinstance(man["source_commit"], str) and COMMIT.fullmatch(man["source_commit"])):
        raise CopyError("기준 커밋 형식")
    fl = man["files"]
    if not (isinstance(fl, list) and [e.get("path") if isinstance(e, dict) else None for e in fl] == list(ALLOW)):
        raise CopyError("파일 목록이 허용 목록과 다름")
    if _digest(fl, man["source_commit"]) != man["digest"] or os.path.basename(os.path.normpath(set_dir)) != man["digest"][:12]:
        raise CopyError("묶음 지문 불일치")
    on_disk = set()
    for dp, dn, fn in os.walk(os.path.join(set_dir, "files")):
        for n in fn:
            on_disk.add(os.path.relpath(os.path.join(dp, n), os.path.join(set_dir, "files")))
    if on_disk != set(ALLOW):
        raise CopyError("묶음에 허용 밖 파일 또는 빠진 파일")
    data = {}
    for e in fl:
        if set(e) != {"path", "sha256", "size"} or not SHA.fullmatch(str(e["sha256"])):
            raise CopyError("파일 항목 형식")
        b = _read_regular(os.path.join(set_dir, "files", e["path"]))
        if _sha(b) != e["sha256"] or len(b) != e["size"]:
            raise CopyError(f"변조 의심: {e['path']}")
        data[e["path"]] = b
    return man, data


def _hist(root, rec):
    with open(os.path.join(root, "history.jsonl"), "a") as f:
        f.write(json.dumps(rec, sort_keys=True) + "\n")


def current(root):
    try:
        with open(os.path.join(root, "current")) as f:
            d = f.read().strip()
    except FileNotFoundError:
        return None
    return d if DIG12.fullmatch(d) else None


def _point(root, dig12):
    tmp = os.path.join(root, f".current.{os.getpid()}")
    with open(tmp, "w") as f:
        f.write(dig12 + "\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, os.path.join(root, "current"))


def activate(root, dig12, now=None):
    """검증을 통과한 묶음만 활성화. 바로 앞 활성 묶음은 그대로 남아 있어 되돌릴 수 있다."""
    if not DIG12.fullmatch(dig12):
        raise CopyError("지문 형식")
    verify(os.path.join(root, "sets", dig12))
    prev = current(root)
    if prev == dig12:
        return prev
    _point(root, dig12)
    _hist(root, {"op": "activate", "to": dig12, "from": prev, "at": int(time.time() if now is None else now)})
    return prev


def rollback(root, now=None):
    """가장 최근 activate 의 이전 묶음으로 되돌림(그 묶음이 아직 검증을 통과해야 함). 반복 호출은 한 칸씩 더 되돌리지 않음."""
    try:
        with open(os.path.join(root, "history.jsonl")) as f:
            rows = [json.loads(x) for x in f if x.strip()]
    except FileNotFoundError:
        raise CopyError("내역 없음")
    cur = current(root)
    last = next((r for r in reversed(rows) if r.get("op") == "activate" and r.get("to") == cur), None)
    if last is None or not last.get("from"):
        raise CopyError("되돌릴 이전 묶음 없음")
    verify(os.path.join(root, "sets", last["from"]))
    _point(root, last["from"])
    _hist(root, {"op": "rollback", "to": last["from"], "from": cur, "at": int(time.time() if now is None else now)})
    return last["from"]
