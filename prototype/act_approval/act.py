"""승인 B 합성 시제품(S1): 화면 요청 → PC 서명 1회 → 실행 관문. 합성 전용이다.

- 실제 키·원장·GitHub·예산·실행 연결 0. 시험은 임시 키와 메모리 안의 가짜 예산만 쓴다.
- 쓰임 허락 전(사용자 12-15 결정 'B 합성 시험까지')에는 어떤 운영 경로에서도 이 모듈을 부르지 않는다.
- 설계: ai-hq-inbox reports/2026-12-15-claude-approval-b-design-review.md + GPT 검토 회신(차단 3건 반영).

서명하는 것 = 표시한 객체 그대로(정규화 직렬화). 인수(args)는 해시로 묶고, 요청 ID·저장소·PR·전체 SHA·동작·범위·비용·정책 버전·환경·만료·nonce 가 모두 서명에 들어간다.
관문은 검증·nonce 소비·선점을 한 잠금 안에서 하고, 실행 직전 대상을 다시 확인한 뒤에야 예산을 뺀다.
"""
import base64
import hashlib
import json
import re
import threading
import unicodedata
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

DOMAIN = b"hq-act-approval/v3\n"
ACTIONS = {"merge", "close", "dispatch"}
FIELDS = {"v", "req_id", "repo", "pr", "sha", "action", "args_sha256", "scope", "cost_currency", "cost_cap",
          "policy_version", "nonce", "expires", "at"}
REQ = re.compile(r"[A-Za-z0-9._-]{6,64}")
REPO = re.compile(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+")
SHA = re.compile(r"[0-9a-f]{40}")
HEX32 = re.compile(r"[0-9a-f]{32}")
HEX64 = re.compile(r"[0-9a-f]{64}")
SCOPE = re.compile(r"[a-z0-9-]{1,32}")
POLICY = re.compile(r"[A-Za-z0-9._-]{1,32}")
TS = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
MONEY = re.compile(r"(0|[1-9]\d{0,6})(\.\d{1,2})?")


class Reject(Exception):
    """거절 사유(글). 거절이면 실행 0·예산 출금 0."""


def _plain(v):
    """인수는 글·정수·참거짓·없음·목록·사전만, 글은 NFC, 실수 금지 → 같은 뜻의 다른 모양을 못 만든다."""
    if isinstance(v, bool) or v is None or (isinstance(v, int)):
        return v
    if isinstance(v, str):
        if unicodedata.normalize("NFC", v) != v:
            raise Reject("인수 글이 정규화(NFC) 안 됨")
        return v
    if isinstance(v, list):
        return [_plain(x) for x in v]
    if isinstance(v, dict):
        if any(not isinstance(k, str) for k in v):
            raise Reject("인수 키는 글")
        return {k: _plain(x) for k, x in v.items()}
    raise Reject("인수에 허용하지 않는 형")


def dumps(o):
    return json.dumps(o, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def args_digest(args):
    return hashlib.sha256(dumps(_plain(args)).encode()).hexdigest()


def build(req_id, repo, pr, sha, action, args, scope, cost_cap, policy_version, nonce, expires, at, cost_currency="USD"):
    o = {"v": 3, "req_id": req_id, "repo": repo, "pr": pr, "sha": sha, "action": action, "args_sha256": args_digest(args),
         "scope": scope, "cost_currency": cost_currency, "cost_cap": cost_cap, "policy_version": policy_version,
         "nonce": nonce, "expires": expires, "at": at}
    check_schema(o)
    return o


def check_schema(o):
    if not isinstance(o, dict) or set(o) != FIELDS:
        raise Reject("칸이 다름")
    s = lambda k, rx: isinstance(o[k], str) and rx.fullmatch(o[k]) is not None  # noqa: E731
    if o["v"] != 3 or type(o["v"]) is not int:
        raise Reject("v")
    if not (s("req_id", REQ) and s("repo", REPO) and s("sha", SHA) and s("scope", SCOPE) and s("policy_version", POLICY)
            and s("nonce", HEX32) and s("expires", TS) and s("at", TS) and s("args_sha256", HEX64)):
        raise Reject("칸 형식")
    if type(o["pr"]) is not int or not 0 < o["pr"] < 100000:
        raise Reject("pr")
    if o["action"] not in ACTIONS:
        raise Reject("동작")
    if o["cost_currency"] != "USD" or not (isinstance(o["cost_cap"], str) and MONEY.fullmatch(o["cost_cap"])):
        raise Reject("비용")


def canonical(o):
    check_schema(o)
    return dumps(o)


def message(o):
    return DOMAIN + canonical(o).encode()


def preview(o):
    """PC 도구가 사용자에게 보이는 글. 서명하는 객체의 모든 칸을 그대로 보인다(요약·생략 X). 끝 줄의 해시 = 서명 대상."""
    c = canonical(o)
    rows = [f"{k}: {o[k]}" for k in sorted(o)]
    return "\n".join(rows + ["서명 대상 해시: " + hashlib.sha256(DOMAIN + c.encode()).hexdigest()])


def key_id(pub):
    from cryptography.hazmat.primitives import serialization
    raw = pub.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return hashlib.sha256(raw).hexdigest()[:16]


def sign(private, o):
    return {"msg": canonical(o), "sig": base64.b64encode(private.sign(message(o))).decode(), "key_id": key_id(private.public_key())}


def _strict_load(text):
    def hook(pairs):
        d = {}
        for k, v in pairs:
            if k in d:
                raise Reject("중복 키")
            d[k] = v
        return d
    try:
        return json.loads(text, object_pairs_hook=hook, parse_float=lambda x: (_ for _ in ()).throw(Reject("실수 금지")))
    except (ValueError, RecursionError):
        raise Reject("해석 불가")


def _ts(x):
    return datetime.strptime(x, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


class Auth:
    """관문이 검증한 값. 실행은 서명 객체가 아니라 이 값만 쓴다."""
    def __init__(self, o):
        self.o = dict(o)


class Executor:
    """합성 실행기. pinned = 고정 공개키(key_id → 공개키), revoked = 폐기 key_id, live(req_id) = 지금 요청·대상 상태."""

    def __init__(self, pinned, revoked, live, policy_version, env, frozen=(), budget="5.00"):
        self.pinned, self.revoked, self.live = dict(pinned), set(revoked), live
        self.policy_version, self.env, self.frozen = policy_version, env, set(frozen)
        self.budget = Decimal(budget)
        self.used = set()           # 소비한 nonce (재시작 뒤에도 유지된다고 가정 = 영속 장부)
        self.claimed = set()        # 선점한 req_id
        self.executed = []          # 실제로 실행한 (repo, pr, sha, action)
        self.withdrawn = Decimal(0)
        self._lock = threading.Lock()

    def claim(self, signed, now, args):
        """검증 + nonce 소비 + 선점을 한 잠금 안에서. 하나라도 틀리면 아무것도 소비하지 않는다."""
        with self._lock:
            o = self._verify(signed, now, args)
            self.used.add(o["nonce"])
            self.claimed.add(o["req_id"])
            return Auth(o)

    def _verify(self, signed, now, args):
        if not isinstance(signed, dict) or not all(isinstance(signed.get(k), str) for k in ("msg", "sig", "key_id")):
            raise Reject("서명 없음")
        kid = signed["key_id"]
        if kid in self.revoked:
            raise Reject("폐기된 키")
        pub = self.pinned.get(kid)
        if pub is None:
            raise Reject("고정 공개키 아님")
        o = _strict_load(signed["msg"])
        check_schema(o)
        if canonical(o) != signed["msg"]:
            raise Reject("정규화 아님")
        from cryptography.exceptions import InvalidSignature
        try:
            pub.verify(base64.b64decode(signed["sig"], validate=True), message(o))
        except (InvalidSignature, ValueError):
            raise Reject("서명 불일치")
        if _ts(o["expires"]) <= now or _ts(o["at"]) > now:
            raise Reject("만료 또는 미래")
        if o["policy_version"] != self.policy_version:
            raise Reject("정책 버전")
        if o["scope"] != self.env:
            raise Reject("다른 환경")
        if o["nonce"] in self.used:
            raise Reject("nonce 재사용")
        if o["req_id"] in self.claimed:
            raise Reject("이미 선점된 요청")
        if o["args_sha256"] != args_digest(args):
            raise Reject("인수 불일치")
        lv = self.live(o["req_id"])
        if not lv:
            raise Reject("요청 없음")
        for k in ("repo", "pr", "action"):
            if lv.get(k) != o[k]:
                raise Reject("요청과 다름: " + k)
        if lv.get("head") != o["sha"]:
            raise Reject("HEAD 가 서명한 SHA 와 다름")
        if (o["repo"], o["pr"]) in self.frozen:
            raise Reject("동결 대상")
        try:
            cap = Decimal(o["cost_cap"])
        except InvalidOperation:
            raise Reject("비용")
        if Decimal(str(lv.get("cost", "0"))) > cap or cap > self.budget - self.withdrawn:
            raise Reject("비용 초과")
        return o

    def execute(self, auth, args, do, crash_before_withdraw=False):
        """서명 객체가 아닌 검증값(auth)으로만 실행한다. 실행 직전에 대상을 다시 확인하고, 그 뒤에 예산을 뺀다."""
        o = auth.o
        if args_digest(args) != o["args_sha256"]:
            raise Reject("인수 불일치")
        lv = self.live(o["req_id"])
        if not lv or lv.get("head") != o["sha"] or (o["repo"], o["pr"]) in self.frozen:
            raise Reject("검증 뒤 대상이 바뀜")
        if crash_before_withdraw:
            raise RuntimeError("선점 직후 장애")
        self.withdrawn += Decimal(str(lv.get("cost", "0")))
        self.executed.append((o["repo"], o["pr"], o["sha"], o["action"]))
        return do(o["repo"], o["pr"], o["sha"], o["action"], args)
