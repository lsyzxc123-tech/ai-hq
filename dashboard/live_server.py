"""실시간 관제 시제품 서버 — 내 컴퓨터(127.0.0.1)에서만 열리는 읽기 전용 서버. 운영 연결·Worker·토큰 없음.

  GET /            live_proto.html (외부 요청 0, 한 파일)
  GET /api/view    지금 화면용 상태 (JSON, digest 포함)
  GET /api/stream  서버 보내기(SSE): 상태가 바뀌거나 2초마다 새 상태를 보냄 → 새로고침 없이 갱신
  GET /api/truth   (합성 모드 전용) 원본 기록만으로 계산한 정답 — 화면과 맞는지 검증용

쓰기 길이 없다: GET 만 받고 나머지는 405. 합성 사건은 같은 프로세스 안에서 LiveServer.state 로 넣는다.
실행(합성 데모): python dashboard/live_server.py [포트]
"""
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import live_state  # noqa: E402

TICK = 2.0   # 상태가 안 바뀌어도 이 초마다 한 번 보냄 (시간이 지나 '모름'으로 바뀌는 것 반영 + 연결 확인)


def now_ms():
    return time.time_ns() // 1_000_000


class LiveServer:
    def __init__(self, state, truth_sources=None, clock=now_ms, port=0, tick=TICK):
        self.state, self.clock, self.tick = state, clock, tick
        self.truth_sources = truth_sources    # None 이면 /api/truth 없음
        self.paused = False                   # 시험용: 보내기 멈춤 (연결 끊김 재현)
        self.stop = threading.Event()
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            def log_message(self, *a): pass

            def _json(self, obj, code=200):
                body = json.dumps(obj, ensure_ascii=False).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                path = self.path.split("?")[0]
                if path == "/":
                    body = (HERE / "live_proto.html").read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; "
                                     "style-src 'unsafe-inline'; connect-src 'self'")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif path == "/api/view":
                    if outer.paused:
                        return self._json({"error": "paused"}, 503)
                    self._json(outer.payload())
                elif path == "/api/truth" and outer.truth_sources is not None:
                    self._json(outer.truth())
                elif path == "/api/stream":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    last = None
                    try:
                        while not outer.stop.is_set():
                            if not outer.paused:
                                p = outer.payload()
                                msg = "event: view\ndata: %s\n\n" % json.dumps(p, ensure_ascii=False)
                                self.wfile.write(msg.encode())
                                self.wfile.flush()
                            outer.stop.wait(outer.tick)
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass
                else:
                    self._json({"error": "not found"}, 404)

            def _no(self):
                self._json({"error": "read only"}, 405)
            do_POST = do_PUT = do_DELETE = do_PATCH = _no

        class Quiet(ThreadingHTTPServer):
            def handle_error(self, request, client_address):   # 화면이 연결을 끊는 건 정상
                if not isinstance(sys.exc_info()[1], (ConnectionError, OSError)):
                    super().handle_error(request, client_address)

        self.httpd = Quiet(("127.0.0.1", port), H)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def payload(self):
        v = self.state.view(self.clock())
        v["digest"] = live_state.digest(v)
        return v

    def truth(self):
        t = live_state.LiveState(self.state.units, self.state.task_ttl, self.state.src_ttl)
        for s in self.truth_sources:
            for e in s.log:
                t.ingest(e)
        v = t.view(self.clock())
        v["digest"] = live_state.digest(v)
        return v

    def start(self):
        self.thread.start()
        return self

    def close(self):
        self.stop.set()
        self.httpd.shutdown()
        self.httpd.server_close()


def _demo():
    import live_sim
    units = ["securities", "pta", "hq"]
    st = live_state.LiveState(units, task_ttl=20_000, src_ttl=10_000)
    a, b = live_sim.Source("queue", "hq"), live_sim.Source("actions", "pta")
    t = now_ms()
    for s, ev in ((a, ("task_start", dict(task="job-1", actor="claude"))), (b, ("task_start", dict(task="render", actor="gpt")))):
        st.ingest(s.emit(ev[0], t, **ev[1]))
    srv = LiveServer(st, [a, b], port=int(sys.argv[1]) if len(sys.argv) > 1 else 8765).start()
    print("합성 데모 http://127.0.0.1:%d/ (Ctrl+C 로 끝)" % srv.port)
    n = 0
    try:
        while True:
            time.sleep(3)
            n += 1
            now = now_ms()
            st.ingest(a.emit("task_progress", now, task="job-1", actor="claude", pct=min(n * 10, 100)))
            st.ingest(b.emit("heartbeat", now))
            if n == 5:
                st.ingest(a.emit("approval_request", now, task="job-1", ref="ap-1", expires=now + 60_000, detail="합성 승인"))
    except KeyboardInterrupt:
        srv.close()


if __name__ == "__main__":
    _demo()
