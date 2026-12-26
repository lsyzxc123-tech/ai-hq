#!/usr/bin/env python3
"""대표 PC 전용 로컬 서버 (읽기 전용). 이 PC 의 gh 로그인으로 열린 PR 상태를 읽어 화면에 준다.

- 127.0.0.1 에서만 듣는다 (밖에서 못 들어옴). Host 가 127.0.0.1/localhost 가 아니면 거절 (DNS 재바인딩 방어).
- GET 만 받는다. 파일·저장소·원장에 아무것도 쓰지 않는다. 새 토큰을 만들지 않는다 — 이미 로그인된 gh 만 쓴다.
- 비공개 저장소 PR 제목이 섞일 수 있다: 이 서버의 응답은 이 PC 화면에만 가고, 저장·전송·커밋하지 않는다.
- 상태는 60초 캐시. 응답의 generatedAt 으로 화면이 '몇 분 전 자료'를 항상 보여 준다.

실행:  python prototype/voice_secretary/local/local_server.py [포트]   → 브라우저에서 http://127.0.0.1:8765/
"""
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / "dashboard"))
TTL = 60
KEEP = ("repo", "number", "title", "group", "wait", "wait_label", "url")
_cache = {"t": 0.0, "v": None}
_lock = threading.Lock()


def slim(m):
    rows = [{k: (str(r.get(k, ""))[:100] if k == "title" else r.get(k, "")) for k in KEEP} for r in m.get("rows", [])]
    return {"ok": True, "source": "local", "generatedAt": int(time.time() * 1000), "queueAt": m.get("at"),
            "complete": bool(m.get("complete")), "failed": m.get("failed", []), "summary": m.get("summary", {}),
            "waits": m.get("waits", {}), "rows": rows, "effect": "none"}


def state():
    with _lock:
        if _cache["v"] is None or time.time() - _cache["t"] > TTL:
            try:
                import approval_queue  # dashboard/approval_queue.py: 읽기 전용, gh 로 열린 PR 조회
                _cache["v"] = slim(approval_queue.model())
            except Exception as e:  # 못 읽으면 그대로 드러낸다 (빈 목록으로 위장하지 않음)
                _cache["v"] = {"ok": False, "source": "local", "generatedAt": int(time.time() * 1000), "error": str(e)[:120]}
            _cache["t"] = time.time()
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
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            return self._send(200, (HERE.parent / "index.html").read_bytes(), "text/html; charset=utf-8")
        if path == "/api/state":
            return self._send(200, json.dumps(state(), ensure_ascii=False))
        self._send(404, '{"error":"not found"}')

    def _no(self):
        self._send(405, '{"error":"read only"}')

    do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _no

    def log_message(self, *a):  # 요청 기록을 남기지 않는다
        pass


def main(argv):
    port = int(argv[0]) if argv else 8765
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    print(f"천축 음성 비서 (이 PC 전용, 읽기 전용): http://127.0.0.1:{port}/  — 끄려면 Ctrl+C")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
