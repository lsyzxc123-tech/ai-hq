"""실시간 관제 시제품 모바일(390×844 터치) 화면 시험 — 가로 넘침·글자 크기·카드형 행·끊김 표시 (합성, 운영 연결 없음)."""
import json
import subprocess
import sys
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "dashboard")); sys.path.insert(0, str(HERE))
import live_sim  # noqa: E402
import live_state as L  # noqa: E402
from live_server import LiveServer  # noqa: E402
from test_live_browser import have_playwright  # noqa: E402


def now_ms():
    return time.time_ns() // 1_000_000


@unittest.skipUnless(have_playwright(), "node/playwright 없음")
class Mobile(unittest.TestCase):
    def setUp(self):
        self.a, self.b = live_sim.Source("queue", "hq"), live_sim.Source("actions", "pta")
        # src_ttl 짧게: b 가 박동을 멈추면 곧 '끊김'
        self.st = L.LiveState(["securities", "pta", "hq", "chart", "earnings", "momentum"], task_ttl=10**9, src_ttl=2500)
        n = now_ms()
        for i in range(6):
            self.st.ingest(self.a.emit("task_start", n, task="아주-긴-일감-이름-%d-abcdefghijklmnop" % i, actor="claude"))
        self.st.ingest(self.b.emit("task_start", n, task="render", actor="gpt"))
        self.st.ingest(self.b.emit("task_end", n, task="render", result="ok"))
        self.srv = LiveServer(self.st, None, tick=0.3).start()
        self.proc = subprocess.Popen(["node", str(HERE / "live_browser_driver.js"), str(self.srv.port), "2500", "mobile"],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, cwd=str(HERE))
        self.assertTrue(json.loads(self.proc.stdout.readline())["ready"])
        self.addCleanup(self.finish)
        self.hb = True

    def finish(self):
        try:
            self.proc.stdin.write(json.dumps({"cmd": "quit"}) + "\n"); self.proc.stdin.flush()
        except Exception:
            pass
        self.proc.kill(); self.proc.wait(); self.srv.close()

    def cmd(self, c):
        self.proc.stdin.write(json.dumps(c) + "\n"); self.proc.stdin.flush()
        return json.loads(self.proc.stdout.readline())

    def ev(self, js):
        return self.cmd({"cmd": "eval", "js": js})["value"]

    def wait(self, js, timeout=8000):
        r = self.cmd({"cmd": "wait", "js": js, "timeout": timeout}); self.assertTrue(r["ok"], r); return r

    def test_mobile_layout_and_stale_not_healthy(self):
        self.wait("document.querySelectorAll('tr.t').length>=7")
        self.assertEqual(self.ev("innerWidth"), 390)
        self.assertLessEqual(self.ev("document.documentElement.scrollWidth"), 390, "가로로 넘침")
        self.assertEqual(self.ev("getComputedStyle(document.querySelector('tr.t')).display"), "block")       # 카드형
        self.assertEqual(self.ev("getComputedStyle(document.querySelector('thead')).display"), "none")
        small = self.ev("[...document.querySelectorAll('body *')].filter(e=>e.children.length===0&&e.textContent.trim()&&"
                        "parseFloat(getComputedStyle(e).fontSize)<12).map(e=>e.textContent.slice(0,20))")
        self.assertEqual(small, [], "12px 미만 글자")
        self.cmd({"cmd": "shot", "path": "/tmp/live_mobile_ok.png"})
        # actions 출처가 박동을 안 보내면(그 뒤로 사건 없음) 그 부서(pta)는 '완료'로 남지 않고 모름이 된다
        # queue 출처는 계속 살아 있게 박동
        end = time.time() + 7
        while time.time() < end:
            self.st.ingest(self.a.emit("heartbeat", now_ms())); time.sleep(0.4)
            snap = self.cmd({"cmd": "snap"})["snap"]
            if snap["units"].get("pta") == "UNKNOWN":
                break
        self.assertEqual(snap["units"]["pta"], "UNKNOWN")
        self.assertEqual(snap["units"]["hq"], "RUNNING")                              # 살아 있는 출처는 그대로
        self.assertIn("오래됨", snap["conn"])                                         # 연결선이 초록이 아님
        self.assertEqual(self.ev("document.getElementById('conn').className"), "lag")
        self.assertLessEqual(self.ev("document.documentElement.scrollWidth"), 390)
        self.cmd({"cmd": "shot", "path": "/tmp/live_mobile_stale.png"})


if __name__ == "__main__":
    unittest.main()
