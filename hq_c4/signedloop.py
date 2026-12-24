"""G-A4-SIGN: 자율 루프 원장 줄 서명 사슬 (HMAC-SHA256, 키는 쓰기 계정만 가짐).
줄 = {seq, prev, at, round, body, sig}. 검증: 서명·prev 연결·seq 연속·시각 비역행·회차 id 형식·기준점 단조."""
import hashlib
import hmac
import json
import re

ROUND_RE = re.compile(r"^[A-Za-z0-9_.:-]{4,64}$")


class ChainError(ValueError):
    pass


def _canon(row):
    return json.dumps({k: row[k] for k in ("seq", "prev", "at", "round", "body")}, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def _sig(key, row):
    return hmac.new(key, _canon(row), hashlib.sha256).hexdigest()


def row_hash(row):
    return hashlib.sha256(_canon(row) + row["sig"].encode()).hexdigest()


def append(rows, key, at, round_id, body):
    """키가 있어야만 줄을 만든다. at 은 UTC 숫자(초)."""
    if not key:
        raise ChainError("서명 키 없음 -> 쓰기 불가")
    if not ROUND_RE.match(str(round_id)):
        raise ChainError("회차 id 형식 오류")
    if rows and at < rows[-1]["at"]:
        raise ChainError("시각 역행")
    row = {"seq": len(rows) + 1, "prev": row_hash(rows[-1]) if rows else "0" * 64, "at": at, "round": round_id, "body": body}
    row["sig"] = _sig(key, row)
    return rows + [row]


def verify(rows, key, anchor=None):
    """anchor=(seq, hash): 복원·잘림 감지용 외부 기준점. 사슬이 그 줄을 포함해야 하고 더 짧으면 안 됨."""
    prev, last_at = "0" * 64, None
    for i, r in enumerate(rows, 1):
        if r.get("seq") != i:
            raise ChainError(f"seq 불연속 {i}")
        if r.get("prev") != prev:
            raise ChainError(f"prev 불일치 {i}")
        if not ROUND_RE.match(str(r.get("round", ""))):
            raise ChainError(f"회차 id 형식 {i}")
        if last_at is not None and r["at"] < last_at:
            raise ChainError(f"시각 역행 {i}")
        if not hmac.compare_digest(str(r.get("sig", "")), _sig(key, r)):
            raise ChainError(f"서명 불일치 {i}")
        prev, last_at = row_hash(r), r["at"]
    if anchor:
        s, h = anchor
        if len(rows) < s or row_hash(rows[s - 1]) != h:
            raise ChainError("기준점 불일치(잘림·되돌림)")
    return True
