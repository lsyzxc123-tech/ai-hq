"""G-A4-SIGN: 자율 루프 원장 줄 서명 사슬 (HMAC-SHA256, 격리 합성 구현).

줄 = {seq, prev, at, round, body, ledger, kid, sig}  (정확히 이 8개 필드, 추가·누락 거부).
- seq: 1부터 양의 int(bool 제외), 연속. prev/sig: 소문자 hex 64자 fullmatch.
- at: UTC 초 정수(bool·float·NaN 거부), 하한 EPOCH_FLOOR, 직전 행 이상(동시각 허용), 쓸 때 now+FUTURE_SKEW 이하. 하한(절대 과거)과 역행(직전 대비)은 서로 다른 검사.
- round: 문자열 fullmatch. 같은 회차 id 는 **연속 구간에서만** 반복 가능(다른 회차로 넘어간 뒤 옛 id 재등장 거부).
- body: dict, 정규화 JSON(NaN·무한대 거부) 64KB 이하. 쓸 때 깊은 복사(호출자 객체와 분리).
- ledger: 원장 id(다른 원장 줄 섞임 거부). kid: 키 버전(사슬 안 동일, 검증 때 기대값과 일치).
- 키: bytes 32바이트 이상. 빈·짧은 키 거부.
기준점(Anchor)은 외부 독립 저장소가 가진 (ledger, env, kid, seq, hash) 이고 verify 는 **필수**다(초기화만 mode="init").
기준점 확정 전에는 완료로 안 본다(commit 의 complete). HMAC 은 검증 키 보유자도 쓸 수 있다 -> '키를 가진 쓰기 계정이 썼다'까지만 증명,
역할 분리(쓰기 계정만 키 읽기, 검증자는 읽기 전용 복사본 확인)는 A1 실제 증거(OPERATIONAL) 몫이다.
"""
import copy
import hashlib
import hmac
import json
import re
import threading

ROUND_RE = re.compile(r"[A-Za-z0-9_.:-]{4,64}")
HEX64 = re.compile(r"[0-9a-f]{64}")
LEDGER_RE = re.compile(r"[A-Za-z0-9_.:-]{4,64}")
KID_RE = re.compile(r"[A-Za-z0-9_.:-]{1,32}")
FIELDS = ("seq", "prev", "at", "round", "body", "ledger", "kid", "sig")
EPOCH_FLOOR = 1767225600          # 2026-01-01T00:00:00Z
FUTURE_SKEW = 300
BODY_MAX = 65536
GENESIS = "0" * 64


class ChainError(ValueError):
    pass


def _int(x):
    return type(x) is int


def _check_key(key):
    if type(key) is not bytes or len(key) < 32:
        raise ChainError("서명 키 없음·형식 오류·너무 짧음 -> 쓰기/검증 불가")


def _canon_body(body):
    if not isinstance(body, dict):
        raise ChainError("body 는 dict")
    try:
        raw = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError):
        raise ChainError("body 가 유한 JSON 이 아님")
    if len(raw.encode()) > BODY_MAX:
        raise ChainError("body 너무 큼")
    return json.loads(raw)


def _canon(row):
    return json.dumps({k: row[k] for k in FIELDS if k != "sig"}, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def _sig(key, row):
    return hmac.new(key, _canon(row), hashlib.sha256).hexdigest()


def row_hash(row):
    return hashlib.sha256(_canon(row) + row["sig"].encode()).hexdigest()


def _shape(row, i):
    if not isinstance(row, dict) or set(row) != set(FIELDS):
        raise ChainError(f"필드 집합 불일치 {i}")
    if not (_int(row["seq"]) and row["seq"] >= 1):
        raise ChainError(f"seq 형식 {i}")
    for k in ("prev", "sig"):
        if not (isinstance(row[k], str) and HEX64.fullmatch(row[k])):
            raise ChainError(f"{k} 형식 {i}")
    if not (_int(row["at"]) and EPOCH_FLOOR <= row["at"] <= 4102444800):
        raise ChainError(f"at 범위·형식 {i}")
    if not (isinstance(row["round"], str) and ROUND_RE.fullmatch(row["round"])):
        raise ChainError(f"회차 id 형식 {i}")
    if not (isinstance(row["ledger"], str) and LEDGER_RE.fullmatch(row["ledger"])):
        raise ChainError(f"원장 id 형식 {i}")
    if not (isinstance(row["kid"], str) and KID_RE.fullmatch(row["kid"])):
        raise ChainError(f"키 버전 형식 {i}")
    try:
        if _canon_body(row["body"]) != row["body"]:
            raise ChainError(f"body 정규형 아님 {i}")
    except ChainError:
        raise
    except Exception:
        raise ChainError(f"body 검증 실패 {i}")


def _walk(rows, key, ledger, kid):
    if not isinstance(rows, list):
        raise ChainError("rows 는 list")
    prev, last_at, seen, cur = GENESIS, None, set(), None
    for i, r in enumerate(rows, 1):
        _shape(r, i)
        if r["seq"] != i:
            raise ChainError(f"seq 불연속 {i}")
        if r["prev"] != prev:
            raise ChainError(f"prev 불일치 {i}")
        if r["ledger"] != ledger:
            raise ChainError(f"다른 원장 줄 {i}")
        if r["kid"] != kid:
            raise ChainError(f"키 버전 불일치 {i}")
        if last_at is not None and r["at"] < last_at:
            raise ChainError(f"시각 역행 {i}")
        if r["round"] != cur:
            if r["round"] in seen:
                raise ChainError(f"회차 id 재등장 {i}")
            seen.add(r["round"]); cur = r["round"]
        if not hmac.compare_digest(r["sig"], _sig(key, r)):
            raise ChainError(f"서명 불일치 {i}")
        prev, last_at = row_hash(r), r["at"]
    return prev


class Anchor:
    """외부 독립 저장소의 신뢰값. 불변."""
    __slots__ = ("ledger", "env", "kid", "seq", "hash")

    def __init__(self, ledger, env, kid, seq, hash_):
        if not (isinstance(ledger, str) and LEDGER_RE.fullmatch(ledger) and isinstance(env, str) and LEDGER_RE.fullmatch(env)
                and isinstance(kid, str) and KID_RE.fullmatch(kid) and _int(seq) and seq >= 1 and isinstance(hash_, str) and HEX64.fullmatch(hash_)):
            raise ChainError("기준점 형식 오류")
        object.__setattr__(self, "ledger", ledger); object.__setattr__(self, "env", env); object.__setattr__(self, "kid", kid)
        object.__setattr__(self, "seq", seq); object.__setattr__(self, "hash", hash_)

    def __setattr__(self, *a):
        raise AttributeError("불변")

    def astuple(self):
        return (self.ledger, self.env, self.kid, self.seq, self.hash)

    def __eq__(self, o):
        return isinstance(o, Anchor) and self.astuple() == o.astuple()

    def __hash__(self):
        return hash(self.astuple())


def verify(rows, key, ledger, kid, env, anchor=None, mode="require"):
    """mode='require'(기본): 기준점 필수. mode='init': 빈 원장 최초 생성 확인용(rows 가 비어 있어야 하고 기준점이 없어야 함).
    반환: {"len": n, "protected_to": anchor.seq, "unprotected_tail": n-anchor.seq}"""
    _check_key(key)
    if mode == "init":
        if rows or anchor is not None:
            raise ChainError("init 은 빈 원장·기준점 없음에서만")
        return {"len": 0, "protected_to": 0, "unprotected_tail": 0}
    if mode != "require":
        raise ChainError("mode 오류")
    if not isinstance(anchor, Anchor):
        raise ChainError("기준점 없음 -> 소실·잘림과 구분 불가, 거부")
    try:
        a_led, a_env, a_kid, _, _ = anchor.astuple()
    except AttributeError:
        raise ChainError("기준점 초기화 안 됨")
    if (a_led, a_env, a_kid) != (ledger, env, kid):
        raise ChainError("기준점이 이 원장·환경·키 버전의 것이 아님")
    _walk(rows, key, ledger, kid)
    if len(rows) < anchor.seq:
        raise ChainError("기준점보다 짧음(잘림·옛 사본)")
    if row_hash(rows[anchor.seq - 1]) != anchor.hash:
        raise ChainError("기준점 해시 불일치(되돌림·분기)")
    return {"len": len(rows), "protected_to": anchor.seq, "unprotected_tail": len(rows) - anchor.seq}


def append(rows, key, ledger, kid, env, anchor, at, now, round_id, body):
    """기존 사슬을 기준점으로 먼저 확인한 뒤에만 새 줄을 만든다(원본 rows 는 안 바꿈)."""
    _check_key(key)
    if rows or anchor is not None:
        verify(rows, key, ledger, kid, env, anchor)   # 기존 사슬·기준점이 맞아야만 이어 씀(빈 원장 소실도 여기서 걸림)
    if not (_int(now) and _int(at)):
        raise ChainError("at·now 는 정수")
    if at > now + FUTURE_SKEW:
        raise ChainError("미래 시각")
    row = {"seq": len(rows) + 1, "prev": row_hash(rows[-1]) if rows else GENESIS, "at": at, "round": round_id,
           "body": _canon_body(copy.deepcopy(body)), "ledger": ledger, "kid": kid}
    _check_key(key)
    row["sig"] = "0" * 64
    _shape(row, row["seq"])
    row["sig"] = _sig(key, row)
    new = list(rows) + [row]
    _walk(new, key, ledger, kid)
    return new


class AnchorStore:
    """외부 독립 저장소 모사: 조건부 갱신(cas)만 허용, 후퇴·같은 seq 다른 값 거부, 조회 불가는 예외."""
    def __init__(self, initial=None):
        self._v, self._lock, self.down = initial, threading.Lock(), False

    def get(self):
        if self.down:
            raise OSError("기준점 저장소 조회 불가")
        return self._v

    def cas(self, old, new):
        if self.down:
            raise OSError("기준점 저장소 조회 불가")
        with self._lock:
            if self._v != old:
                return False
            if old is not None and not (new.seq > old.seq):
                raise ChainError("기준점 후퇴·같은 seq 거부")
            self._v = new
            return True


def commit(rows, key, ledger, kid, env, store, at, now, round_id, body):
    """줄 추가 + 기준점 갱신. 기준점이 확정돼야 complete=True. 중간에 멈추면 complete=False(완료로 보지 말 것)."""
    try:
        old = store.get()
    except Exception as e:
        raise ChainError("기준점 조회 불가 -> 쓰기 거부(%s)" % type(e).__name__)
    if old is None and rows:
        raise ChainError("기준점 없는데 원장이 있음 -> 초기화 절차 밖")
    if old is None:
        verify(rows, key, ledger, kid, env, None, mode="init")
    new_rows = append(rows, key, ledger, kid, env, old, at, now, round_id, body)
    new_anchor = Anchor(ledger, env, kid, len(new_rows), row_hash(new_rows[-1]))
    try:
        ok = store.cas(old, new_anchor)
    except Exception as e:
        return {"rows": new_rows, "complete": False, "why": "기준점 갱신 실패 %s" % type(e).__name__}
    if ok is not True:
        return {"rows": new_rows, "complete": False, "why": "기준점 경쟁 패배(동시 writer 분기)"}
    return {"rows": new_rows, "complete": True, "anchor": new_anchor}
