#!/usr/bin/env python3
"""대표 PC 전용 로컬 서버 (읽기 전용). 비공개 보관함의 진행 요약 파일 하나를 읽어 화면에 준다.

- 127.0.0.1 에서만 듣는다. Host 가 127.0.0.1/localhost 가 아니면 거절 (DNS 재바인딩 방어). GET 만 받는다.
- 이 PC 에 이미 로그인된 gh 만 쓴다 (새 토큰·권한 없음). gh 가 없거나 로그인이 안 돼 있으면 그 사실을 화면에 알리고, 화면은 공개 자료만으로 뜬다.
- 읽는 파일은 하나: ai-hq-inbox 의 status/progress.json (고정 경로, GET). gh 를 못 쓰면 서버 옆 progress.json 을 읽는다. 쓰기 0, 저장 0, 요청 기록 0.
- 비공개 내용은 이 PC 화면에만 간다. 공개 저장소·공개 페이지에 올리지 않는다.
- 120초 캐시(백그라운드 갱신). 응답의 generatedAt·progressAsOf 로 화면이 '몇 분 전 자료'를 항상 보여 준다.

실행:  python local_server.py [포트]     → 브라우저에서 http://127.0.0.1:8765/
"""
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from urllib.parse import parse_qs, urlparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
INDEX = HERE / "index.html" if (HERE / "index.html").exists() else HERE.parent / "index.html"
GH_REPO = "repos/lsyzxc123-tech/ai-hq-inbox"
GH_PATH = GH_REPO + "/contents/status/progress.json"  # 고정 경로 하나
LINKS = {"dashboard": "https://lsyzxc123-tech.github.io/ai-hq-dashboard/",  # 공개 대시보드(새 탭으로 열기만)
         "orderNew": "https://github.com/lsyzxc123-tech/ai-hq-inbox/issues/new"}  # 방법 A: 채워진 새 글 화면을 열기만(제출은 대표가 GitHub 에서)
FILE_OK = re.compile(r"^reports/[A-Za-z0-9_.\-/]{1,120}\.(md|txt)$")
TTL = 60
FRESH_GAP = 15  # 질문할 때 새로 읽기 요청이 와도 GitHub 호출은 15초에 1번까지
TOKEN = secrets.token_hex(16)  # 이 서버를 켤 때마다 새로 만든다. 같은 출처 화면만 /api/state 로 받아 간다.
try:  # 머리(Claude Code) 어댑터는 승인 전이라 zip 에 없다. 없으면 규칙 답만 쓴다.
    import brain_cc
except ImportError:
    brain_cc = None
_ask = {"busy": False, "last": 0.0}
_cache = {"v": None, "t": 0.0}
_lock = threading.Lock()


def _gh(args, timeout=25):
    return subprocess.run(["gh", *args], capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace")


def _s(x, n):
    return str(x)[:n]


def approvals(j):
    """승인 대기 카드 요약(안내용). 링크는 claude.ai 주소만 받는다. 이 값은 승인·실행의 근거가 아니다."""
    out = []
    for it in (j.get("approvals") or [])[:8]:
        if not isinstance(it, dict):
            continue
        d = {f: _s(it.get(f, ""), 200) for f in ("id", "title", "grade", "what", "why", "cost", "impact", "undo", "recommend", "asOf", "expires", "urgency")}
        link = str(it.get("link", ""))
        d["link"] = link[:300] if link.startswith("https://claude.ai/") else ""
        out.append(d)
    return out


def stages(j):
    """단계 상태(예: C2 끝, C3 준비 중, C4 대기). state 는 done/doing/wait 만 받는다."""
    out = []
    for it in (j.get("stages") or [])[:8]:
        if isinstance(it, dict):
            st = it.get("state") if it.get("state") in ("done", "doing", "wait") else "wait"
            out.append({"name": _s(it.get("name", ""), 40), "plain": _s(it.get("plain", ""), 40), "state": st, "note": _s(it.get("note", ""), 80)})
    return out


def results(j):
    """결과 목록(안내용). 화면 안에서 열 수 있는 건 보고서 글(md/txt)뿐, 나머지는 https 링크(claude.ai·github.com)만."""
    out = []
    for it in (j.get("results") or [])[:12]:
        if not isinstance(it, dict):
            continue
        d = {"title": _s(it.get("title", ""), 80), "kind": "md", "path": "", "link": "", "at": _s(it.get("at", ""), 30)}
        path = str(it.get("path", ""))
        link = str(it.get("link", ""))
        if FILE_OK.match(path) and ".." not in path:
            d["path"] = path
        elif link.startswith(("https://claude.ai/", "https://github.com/")):
            d["kind"], d["link"] = "link", link[:300]
        else:
            continue
        out.append(d)
    return out


def clean(j):
    """모양 검사: 모르는 칸은 버리고 글자 수를 자른다. 틀리면 None."""
    if not isinstance(j, dict) or j.get("v") != 1 or not isinstance(j.get("asOf"), str):
        return None
    def items(k, fields):
        out = []
        for it in (j.get(k) or [])[:12]:
            if isinstance(it, dict):
                out.append({f: _s(it.get(f, ""), 120) for f in fields})
        return out
    return {"v": 1, "asOf": _s(j["asOf"], 40), "doing": items("doing", ("name", "where", "next", "owner")),
            "todo_ceo": items("todo_ceo", ("what", "why", "where")), "cards": items("cards", ("title", "kind")),
            "upcoming": items("upcoming", ("what", "when")), "suggest": items("suggest", ("what", "why", "where")), "headline": _s(j.get("headline", ""), 120),
            "approvals": approvals(j), "stages": stages(j), "results": results(j),
            "stagesPct": (j.get("stagesPct") if isinstance(j.get("stagesPct"), (int, float)) and 0 <= j.get("stagesPct") <= 100 else None),
            "stagesPctBasis": _s(j.get("stagesPctBasis", ""), 120),
            "roadmap": items("roadmap", ("name", "state", "note")), "next_candidates": items("next_candidates", ("what", "why", "who", "recommend")),
            "decisions": items("decisions", ("when", "what")), "limits": _s(j.get("limits", ""), 160)}


def _version():
    try:
        return (HERE / "VERSION.txt").read_text(encoding="utf-8").strip()[:12]
    except Exception:
        return ""


def _local_file():
    """gh 로 못 읽을 때의 길: 서버 옆에 둔 progress.json (대표가 GitHub 화면에서 받아 놓은 것). 읽기만 한다."""
    f = HERE / "progress.json"
    if not f.exists():
        return None
    try:
        return clean(json.loads(f.read_text(encoding="utf-8")))
    except Exception:
        return None


def compute():
    out = {"source": "local", "generatedAt": int(time.time() * 1000), "gh": "ok", "progress": None, "progressErr": None, "progressFrom": None}
    def fallback():
        p = _local_file()
        if p:
            out["progress"], out["progressFrom"] = p, "file"
        return out
    if not shutil.which("gh"):
        out["gh"] = "missing"
        return fallback()
    try:
        if _gh(["auth", "status"], 15).returncode != 0:
            out["gh"] = "no_login"
            return fallback()
        r = _gh(["api", "-H", "Accept: application/vnd.github.raw", GH_PATH])
        if r.returncode != 0:
            # 404 는 '파일 없음'과 '권한 없음'이 같은 모양이라 저장소 자체가 보이는지로 가른다
            seen = _gh(["api", GH_REPO, "--jq", ".full_name"]).returncode == 0
            out["progressErr"] = "not_found" if seen else "no_access"
            return fallback()
        p = clean(json.loads(r.stdout))
        if p is None:
            out["progressErr"] = "bad_shape"
        else:
            out["progress"], out["progressFrom"] = p, "gh"
    except Exception:
        out["progressErr"] = "read_failed"
    return out


def state(fresh=False):
    need = False
    with _lock:
        if _cache["v"] is None:
            _cache["v"], _cache["t"] = compute(), time.time()
        elif fresh and time.time() - _cache["t"] > FRESH_GAP and not _cache.get("busy"):
            _cache["busy"], need = True, True
        elif time.time() - _cache["t"] > TTL and not _cache.get("busy"):
            _cache["busy"] = True
            def bg():
                v = compute()
                with _lock:
                    _cache["v"], _cache["t"], _cache["busy"] = v, time.time(), False
            threading.Thread(target=bg, daemon=True).start()
    if need:
        v = compute()
        with _lock:
            _cache["v"], _cache["t"], _cache["busy"] = v, time.time(), False
    with _lock:
        return _cache["v"]


class H(BaseHTTPRequestHandler):
    server_version = "vs-local"

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        b = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(b)

    def _host_ok(self):
        port = self.server.server_address[1]
        return (self.headers.get("Host") or "") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, '{"error":"host"}')
        if (self.headers.get("Sec-Fetch-Site") or "same-origin") == "cross-site":
            return self._send(403, '{"error":"cross-site"}')  # 다른 웹페이지가 브라우저로 부르는 것 한 겹 더 차단
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            return self._send(200, INDEX.read_bytes(), "text/html; charset=utf-8")
        if path == "/api/state":
            st = dict(state(fresh="fresh=1" in self.path))
            st["brain"] = bool(brain_cc and brain_cc.available())
            st["askToken"] = TOKEN
            st["links"] = LINKS
            st["brainUsed"], st["brainCap"] = (brain_cc.usage() if brain_cc else (0, 0))
            st["version"] = _version()
            st["brainWhy"] = brain_cc.why() if brain_cc else "꺼짐: brain_cc.py 가 폴더에 없어 (새 zip 을 통째로 덮어써)"
            st["brainNote"] = brain_cc.expiry_note() if st["brain"] else ""
            return self._send(200, json.dumps(st, ensure_ascii=False))
        if path == "/api/ask":
            return self._ask()
        if path == "/api/file":
            return self._file()
        self._send(404, '{"error":"not found"}')

    def _file(self):
        """결과 목록에 있는 보고서 글(md/txt) 하나를 읽어 글자로 돌려준다. 읽기만, 2MB 상한."""
        if not secrets.compare_digest((self.headers.get("X-Ask-Token") or "").encode("utf-8", "replace"), TOKEN.encode()):
            return self._send(403, '{"error":"token"}')
        try:
            i = int((parse_qs(urlparse(self.path).query).get("i") or ["-1"])[0])
            item = ((state() or {}).get("progress") or {}).get("results", [])[i]
            path = item["path"]
        except Exception:
            return self._send(404, '{"error":"not in list"}')
        if not FILE_OK.match(path) or ".." in path:
            return self._send(404, '{"error":"not in list"}')
        try:
            r = _gh(["api", "-H", "Accept: application/vnd.github.raw", GH_REPO + "/contents/" + path], 30)
        except Exception:
            return self._send(502, '{"error":"read failed"}')
        if r.returncode != 0 or len(r.stdout) > 2_000_000:
            return self._send(502, '{"error":"read failed"}')
        return self._send(200, r.stdout, "text/plain; charset=utf-8")

    def _ask(self):
        """머리에게 질문 하나. 읽기 전용(답 글자만 돌려줌). 토큰·Host 확인, 동시 1건, 1초 간격."""
        if not (brain_cc and brain_cc.available()):
            return self._send(404, '{"error":"brain off"}')
        if not secrets.compare_digest((self.headers.get("X-Ask-Token") or "").encode("utf-8", "replace"), TOKEN.encode()):
            return self._send(403, '{"error":"token"}')
        q = parse_qs(urlparse(self.path).query)
        text = (q.get("q") or [""])[0][:200].strip()
        if not text:
            return self._send(400, '{"error":"empty"}')
        try:
            hist = json.loads((q.get("h") or ["[]"])[0][:800])
            hist = [t for t in hist if isinstance(t, dict)] if isinstance(hist, list) else []
        except Exception:
            hist = []
        with _lock:
            if _ask["busy"] or time.time() - _ask["last"] < 1:
                return self._send(429, '{"error":"busy"}')
            _ask["busy"] = True
        try:
            P = (state() or {}).get("progress")
            res = brain_cc.ask(text, P, hist)
            return self._send(200, json.dumps(res, ensure_ascii=False))
        except Exception:
            return self._send(502, '{"error":"brain failed"}')
        finally:
            with _lock:
                _ask["busy"], _ask["last"] = False, time.time()

    def _no(self):
        self._send(405, '{"error":"read only"}')

    do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _no

    def log_message(self, *a):  # 요청 기록을 남기지 않는다
        pass


def main(argv):
    port = int(argv[0]) if argv else 8765
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    print(f"천축 음성 비서 (이 PC 전용, 읽기 전용): http://127.0.0.1:{port}/  — 끄려면 이 창을 닫거나 Ctrl+C")
    if brain_cc:
        print("판(VERSION):", _version() or "알 수 없음")
        print("머리(Claude Code):", brain_cc.why())
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
