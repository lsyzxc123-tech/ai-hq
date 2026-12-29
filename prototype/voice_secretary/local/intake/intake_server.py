#!/usr/bin/env python3
"""접수 전용 로컬 서버 (방법 B 시제품). 기본 꺼짐. 읽기 서버(local_server.py)와 별도 프로세스·별도 포트.

약속: 이 PC 의 화면은 기본이 읽기 전용이다. 이 파일은 '명시 승인으로 켜는 접수 길 하나'다.
- 하는 일은 하나: 대표가 화면에서 본 최종 글을 비공개 보관함에 `[지시]` 이슈 1개로 만든다.
- 그 밖의 GitHub 길(댓글·수정·닫기·읽기·다른 저장소)은 코드에 없다. 고정: POST /repos/<owner>/<repo>/issues 하나.
- 켜는 조건 둘 다: 환경 변수 INTAKE_ENABLE=1, 그리고 토큰 공급자가 토큰을 준다. 하나라도 없으면 시작하지 않는다(fail closed).
- 토큰은 이 시제품에 만들어 넣지 않았다. 실제 보관 방식(Windows 자격 증명 관리자/DPAPI)은 아직 미구현 → 켤 수 없다.

흐름: GET /session → POST /prepare {text} → (화면이 최종 제목·본문·저장소·라벨을 그대로 보여 줌) → POST /submit {nonce, digest}.
- 정화(링크·이미지·멘션·HTML·보이지 않는 글자 제거, 인용 블록, 800자)는 /prepare 에서 끝난다. 서버는 그 최종 글(canonical bytes)을 기억하고,
  /submit 은 글을 받지 않는다. 받는 건 예측 불가능한 일회용 값(nonce)과 화면에 보인 글의 sha256(digest)뿐이다.
- nonce: 세션에 묶임, 120초 만료, 원자적 1회 소비, 재사용 거부.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

OWNER_REPO = "lsyzxc123-tech/ai-hq-inbox"
GITHUB_BASE = "https://api.github.com"
ISSUES_PATH = "/repos/" + OWNER_REPO + "/issues"
LABEL = "hq-order"
PREFIX = "[지시] "
FOOTER = "\n\n— via-secretary"
MAX_BODY = 800
MAX_TITLE = 60
NONCE_TTL = 120
SESSION_TTL = 3600
LIMIT_HOUR = 3
LIMIT_DAY = 10
MAX_REQ = 16384
MAX_NONCES = 50
MAX_SESSIONS = 20


class IntakeDisabled(Exception):
    pass


class RefusedUpstream(Exception):
    pass


# ---------- 글 정화: 보내기 전에, 한 번만, 대표가 보게 될 최종 글을 만든다 ----------
_IMG = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_URL = re.compile(r"(?i)\b(?:https?://|ftp://|www\.)\S+")
_HTML = re.compile(r"<[^>]*>")
_FENCE = re.compile(r"`{3,}|~{3,}")
_REF = re.compile(r"#(?=\d)")


def sanitize(text):
    """(제목, 본문) 을 돌려준다. 못 보내는 글이면 ValueError."""
    if not isinstance(text, str):
        raise ValueError("글이 아니야")
    t = unicodedata.normalize("NFC", text)
    t = "".join(c for c in t if c == "\n" or (unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Co", "Cn") and c not in "\u2028\u2029"))
    t = _IMG.sub("", t)
    t = _LINK.sub(lambda m: m.group(1), t)
    t = _URL.sub("[링크 뺌]", t)
    t = _HTML.sub("", t)
    t = _FENCE.sub("", t)
    t = t.replace("@", "").replace("＠", "")
    t = _REF.sub("", t)
    lines = [ln.strip() for ln in t.replace("\r", "").split("\n")]
    lines = [ln for ln in lines if ln]
    if not lines:
        raise ValueError("보낼 글이 비었어")
    title = (PREFIX + lines[0])[:MAX_TITLE]
    body = "\n".join("> " + ln for ln in lines) + FOOTER
    if len(body) > MAX_BODY:
        raise ValueError("글이 너무 길어 (정리 뒤 %d자, 상한 %d자)" % (len(body), MAX_BODY))
    return title, body


def canonical(title, body):
    obj = {"repo": OWNER_REPO, "label": LABEL, "title": title, "body": body}
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


# ---------- 상류(GitHub): 길이 하나뿐 ----------
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


class IssueClient:
    def __init__(self, token, base=GITHUB_BASE):
        self._token = token
        self._base = base.rstrip("/")
        self._opener = urllib.request.build_opener(NoRedirect)

    def request(self, method, path, payload):
        if method != "POST" or path != ISSUES_PATH:  # 다른 방법·다른 경로는 코드에서 막는다
            raise RefusedUpstream("허용된 길이 아니야")
        data = json.dumps({"title": payload["title"], "body": payload["body"], "labels": [LABEL]}, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(self._base + path, data=data, method="POST", headers={
            "Authorization": "Bearer " + self._token, "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "cheonchuk-intake", "Content-Type": "application/json"})
        try:
            with self._opener.open(req, timeout=15) as r:
                code, raw = r.status, r.read(65536)
        except urllib.error.HTTPError as e:
            return e.code, None
        except Exception:
            return 0, None
        try:
            j = json.loads(raw.decode("utf-8"))
            num, url = int(j["number"]), str(j["html_url"])
        except Exception:
            return code, None
        if code != 201 or not url.startswith("https://github.com/" + OWNER_REPO + "/issues/"):
            return code, None
        return 201, {"number": num, "url": url}


# ---------- 서버 ----------
class Core:
    """상태·검사. HTTP 와 분리해 시험하기 쉽게 둔다."""

    def __init__(self, token_provider, github_base=GITHUB_BASE, clock=time.time):
        token = token_provider() if token_provider else None
        if not token:
            raise IntakeDisabled("토큰이 없어 켜지 않아")
        self.client = IssueClient(token, github_base)
        self.clock = clock
        self.secret = secrets.token_bytes(32)
        self.lock = threading.Lock()
        self.sessions = {}
        self.nonces = {}
        self.sent = []
        self.inflight = False

    def _purge(self, now):
        self.sessions = {k: v for k, v in self.sessions.items() if v > now}
        self.nonces = {k: v for k, v in self.nonces.items() if v["exp"] > now and not v["used"]}

    def csrf_of(self, sid):
        return hmac.new(self.secret, b"csrf|" + sid.encode(), hashlib.sha256).hexdigest()

    def new_session(self):
        with self.lock:
            now = self.clock()
            self._purge(now)
            if len(self.sessions) >= MAX_SESSIONS:
                self.sessions.pop(min(self.sessions, key=self.sessions.get))
            sid = secrets.token_urlsafe(24)
            self.sessions[sid] = now + SESSION_TTL
            return {"sid": sid, "csrf": self.csrf_of(sid), "limits": self.left(now)}

    def session_ok(self, sid, csrf):
        with self.lock:
            now = self.clock()
            exp = self.sessions.get(sid or "")
            return bool(exp and exp > now and csrf and hmac.compare_digest(csrf, self.csrf_of(sid)))

    def left(self, now):
        h = [t for t in self.sent if t > now - 3600]
        d = [t for t in self.sent if t > now - 86400]
        return {"hour": max(0, LIMIT_HOUR - len(h)), "day": max(0, LIMIT_DAY - len(d))}

    def prepare(self, sid, text):
        title, body = sanitize(text)  # ValueError → 400
        cb = canonical(title, body)
        digest = hashlib.sha256(cb).hexdigest()
        with self.lock:
            now = self.clock()
            self._purge(now)
            if len(self.nonces) >= MAX_NONCES:
                raise OverflowError("준비된 글이 너무 많아")
            nonce = secrets.token_urlsafe(32)
            bind = hmac.new(self.secret, ("n|%s|%s|%s" % (nonce, sid, digest)).encode(), hashlib.sha256).hexdigest()
            self.nonces[nonce] = {"sid": sid, "digest": digest, "title": title, "body": body, "exp": now + NONCE_TTL, "used": False, "bind": bind}
        return {"repo": OWNER_REPO, "label": LABEL, "title": title, "body": body, "digest": digest, "nonce": nonce, "expires_in": NONCE_TTL}

    def submit(self, sid, nonce, digest):
        """(상태코드, 본문). nonce 는 한도·검사를 모두 통과했을 때만, 원자적으로 한 번 소비한다."""
        with self.lock:
            now = self.clock()
            rec = self.nonces.get(nonce if isinstance(nonce, str) else "")
            if not rec or rec["used"] or rec["exp"] <= now:
                return 409, {"error": "준비한 글이 없거나 이미 썼거나 만료됐어. 다시 준비해."}
            bind = hmac.new(self.secret, ("n|%s|%s|%s" % (nonce, rec["sid"], rec["digest"])).encode(), hashlib.sha256).hexdigest()
            if rec["sid"] != sid or not hmac.compare_digest(bind, rec["bind"]):
                return 403, {"error": "이 화면에서 준비한 글이 아니야."}
            if not isinstance(digest, str) or not hmac.compare_digest(digest, rec["digest"]):
                return 409, {"error": "화면에 보인 글과 달라. 다시 준비해."}
            if self.inflight:
                return 429, {"error": "지금 다른 접수를 처리 중이야."}
            left = self.left(now)
            if left["hour"] <= 0 or left["day"] <= 0:
                return 429, {"error": "접수 한도 도달(시간당 %d·하루 %d)." % (LIMIT_HOUR, LIMIT_DAY), "limits": left}
            rec["used"] = True  # 소비: 이 뒤로는 상류가 실패해도 이 nonce 는 못 쓴다(이중 접수 방지)
            self.inflight = True
            self.sent.append(now)
            payload = {"title": rec["title"], "body": rec["body"]}
        try:
            code, res = self.client.request("POST", ISSUES_PATH, payload)
        finally:
            with self.lock:
                self.inflight = False
        if res is None:
            return 502, {"error": "접수 실패(GitHub 응답 %s). 다시 준비해서 보내." % (code or "없음")}
        return 201, {"ok": True, "number": res["number"], "url": res["url"]}


def make_handler(core, port, ui_port):
    hosts = {"127.0.0.1:%d" % port, "localhost:%d" % port}
    origins = {"http://127.0.0.1:%d" % ui_port, "http://localhost:%d" % ui_port}

    class H(BaseHTTPRequestHandler):
        server_version = "intake"
        sys_version = ""

        def log_message(self, *a):  # 요청·글을 기록하지 않는다
            pass

        def _send(self, code, obj=None, origin=None):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8") if obj is not None else b""
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Vary", "Origin")
            if origin:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Access-Control-Allow-Methods", "GET, POST")
                self.send_header("Access-Control-Allow-Headers", "content-type, x-intake-session, x-intake-csrf")
                self.send_header("Access-Control-Max-Age", "60")
            self.end_headers()
            if body:
                self.wfile.write(body)

        def _gate(self):
            """공통 검사. 통과하면 허용된 Origin 을 돌려준다. 실패하면 이미 응답했고 None."""
            if (self.headers.get("Host") or "") not in hosts:
                self._send(403, {"error": "host"})
                return None
            origin = self.headers.get("Origin")
            if origin not in origins:  # 없거나 다르면 거절(정확히 일치만)
                self._send(403, {"error": "origin"})
                return None
            if (self.headers.get("Sec-Fetch-Site") or "") == "cross-site":
                self._send(403, {"error": "site"})
                return None
            return origin

        def do_OPTIONS(self):
            origin = self._gate()
            if origin:
                self._send(204, None, origin)

        def do_GET(self):
            origin = self._gate()
            if not origin:
                return
            if self.path != "/session":
                return self._send(404, {"error": "없는 길"}, origin)
            self._send(200, core.new_session(), origin)

        def do_POST(self):
            origin = self._gate()
            if not origin:
                return
            if self.path not in ("/prepare", "/submit"):
                return self._send(404, {"error": "없는 길"}, origin)
            ct = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ct != "application/json":
                return self._send(415, {"error": "json 만 받아"}, origin)
            sid, csrf = self.headers.get("X-Intake-Session"), self.headers.get("X-Intake-CSRF")
            if not core.session_ok(sid, csrf):
                return self._send(403, {"error": "세션"}, origin)
            try:
                n = int(self.headers.get("Content-Length") or "-1")
            except ValueError:
                n = -1
            if n < 0 or n > MAX_REQ:
                return self._send(413, {"error": "크기"}, origin)
            try:
                j = json.loads(self.rfile.read(n).decode("utf-8"))
                assert isinstance(j, dict)
            except Exception:
                return self._send(400, {"error": "json 모양"}, origin)
            if self.path == "/prepare":
                if set(j) != {"text"}:
                    return self._send(400, {"error": "칸"}, origin)
                try:
                    return self._send(200, core.prepare(sid, j["text"]), origin)
                except ValueError as e:
                    return self._send(400, {"error": str(e)}, origin)
                except OverflowError as e:
                    return self._send(429, {"error": str(e)}, origin)
            if set(j) != {"nonce", "digest"}:  # 글은 받지 않는다
                return self._send(400, {"error": "칸"}, origin)
            code, obj = core.submit(sid, j["nonce"], j["digest"])
            self._send(code, obj, origin)

        def _no(self):
            self._send(405, {"error": "method"})

        do_PUT = do_DELETE = do_PATCH = do_HEAD = _no

    return H


def make_server(port, ui_port, enabled, token_provider, github_base=GITHUB_BASE, clock=time.time):
    """기본 꺼짐: enabled 가 참이고 토큰이 있을 때만 만든다."""
    if not enabled:
        raise IntakeDisabled("접수 기능이 꺼져 있어")
    core = Core(token_provider, github_base, clock)
    srv = ThreadingHTTPServer(("127.0.0.1", port), lambda *a, **k: None)
    srv.RequestHandlerClass = make_handler(core, srv.server_address[1], ui_port)
    srv.core = core
    return srv


def production_token_provider():
    """실제 토큰 보관(Windows 자격 증명 관리자/DPAPI)은 아직 만들지 않았다. 켜지 못하게 막아 둔다."""
    raise IntakeDisabled("토큰 보관 방식이 아직 없어 켤 수 없어")


def main():
    if os.environ.get("INTAKE_ENABLE") != "1":
        print("접수 기능은 꺼져 있어 (INTAKE_ENABLE=1 이 아니야).")
        return 2
    try:
        srv = make_server(8766, 8765, True, production_token_provider)
    except IntakeDisabled as e:
        print("안 켬:", e)
        return 3
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
