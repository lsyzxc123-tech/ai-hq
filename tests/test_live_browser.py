"""실시간 관제 시제품 실제 브라우저 시험 (Playwright 가 없으면 건너뜀). 화면(DOM)이 정답(/api/truth)과 같은지 본다."""
import http.client
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "dashboard"))
import live_sim  # noqa: E402
import live_state as L  # noqa: E402
from live_server import LiveServer  # noqa: E402


def have_playwright():
    if not shutil.which("node"):
        return False
    return subprocess.run(["node", "-e", "require('playwright')"], capture_output=True, cwd=str(HERE)).returncode == 0


@unittest.skipUnless(have_playwright(), "node/playwright 없음")
class Browser(unittest.TestCase):
    def setUp(self):
        self.a, self.b = live_sim.Source("queue", "hq"), live_sim.Source("actions", "pta")
        self.st = L.LiveState(["securities", "pta", "hq"], task_ttl=10**9, src_ttl=10**9)
        now = L_now()
        for s, t, who in ((self.a, "job-1", "claude"), (self.b, "render", "gpt")):
            self.st.ingest(s.emit("task_start", now, task=t, actor=who))
        self.srv = LiveServer(self.st, [self.a, self.b], tick=0.3).start()
        self.proc = subprocess.Popen(["node", str(HERE / "live_browser_driver.js"), str(self.srv.port), "2000"],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, cwd=str(HERE))
        self.assertTrue(json.loads(self.proc.stdout.readline())["ready"])
        self.addCleanup(self.finish)

    def finish(self):
        try:
            self.cmd({"cmd": "quit"}, expect=False)
        except Exception:
            pass
        self.proc.kill(); self.proc.wait()
        self.srv.close()

    def cmd(self, c, expect=True):
        self.proc.stdin.write(json.dumps(c) + "\n"); self.proc.stdin.flush()
        if not expect:
            return None
        return json.loads(self.proc.stdout.readline())

    def truth(self):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.port); c.request("GET", "/api/truth")
        return json.loads(c.getresponse().read())

    def matches_truth(self, snap):
        t = self.truth()
        self.assertEqual(snap["units"], {u["unit"]: u["state"] for u in t["units"]})
        self.assertEqual(snap["tasks"], {x["unit"] + "/" + x["task"]: x["state"] for x in t["tasks"]})
        self.assertEqual(snap["digest"], t["digest"])

    def wait_task(self, key, state):
        js = "!!document.querySelector('tr.t[data-unit=\"%s\"][data-task=\"%s\"][data-state=\"%s\"]')" % (
            key.split("/")[0], key.split("/")[1], state)
        r = self.cmd({"cmd": "wait", "js": js})
        self.assertTrue(r["ok"], r)
        return r["snap"]

    def test_live_update_disconnect_recover_and_match(self):
        s = self.cmd({"cmd": "wait", "js": "document.querySelectorAll('tr.t').length>=2"})["snap"]
        self.assertTrue(s["verify"].startswith("전송 검증 ✓"), s["verify"])
        self.matches_truth(s)
        # 1) 새로고침 없이 새 일감·승인 요청이 나타난다
        n = L_now()
        self.st.ingest(self.a.emit("task_progress", n, task="job-1", actor="claude", pct=50))
        self.st.ingest(self.a.emit("approval_request", n, task="job-1", ref="ap1", expires=n + 10**6, detail="합성 승인"))
        s = self.wait_task("hq/job-1", "APPROVAL_REQUIRED")
        self.matches_truth(s)
        self.assertEqual(s["marker"], 1, "페이지가 새로고침됨")
        # 2) 서버가 말을 멈추면 화면은 '끊김'을 드러낸다 (마지막 값을 현재처럼 두지 않음)
        self.srv.paused = True
        r = self.cmd({"cmd": "wait", "js": "document.body.classList.contains('down')"})
        self.assertTrue(r["ok"], r)
        self.assertTrue(r["snap"]["bannerShown"]); self.assertIn("끊김", r["snap"]["conn"])
        # 끊긴 동안 생긴 일은 못 본다 → 복구 뒤 따라잡는다
        self.st.ingest(self.a.emit("approval_resolve", L_now(), task="job-1", ref="ap1", decision="approved"))
        self.st.ingest(self.a.emit("task_end", L_now(), task="job-1", result="ok"))
        self.srv.paused = False
        s = self.wait_task("hq/job-1", "PASS")
        self.assertFalse(s["down"]); self.assertIn("연결", s["conn"])
        self.matches_truth(s)
        self.assertEqual(s["marker"], 1)

    def test_lossy_path_shows_missing_then_heals(self):
        self.cmd({"cmd": "wait", "js": "document.querySelectorAll('tr.t').length>=2"})
        e1 = self.a.emit("task_progress", L_now(), task="job-1", actor="claude", pct=30)     # seq1 유실
        e2 = self.a.emit("task_end", L_now(), task="job-1", result="fail", detail="합성 실패")  # seq2 도착
        self.st.ingest(e2)
        r = self.cmd({"cmd": "wait", "js": "document.querySelector('.src[data-src=queue]').textContent.includes('누락')"})
        self.assertTrue(r["ok"], r)                       # 구멍이 화면에 드러남
        live_sim.Collector(self.st, [self.a, self.b]).backfill()
        r = self.cmd({"cmd": "wait", "js": "!document.querySelector('.src[data-src=queue]').textContent.includes('누락')"})
        self.assertTrue(r["ok"], r)
        self.matches_truth(r["snap"])

    def test_poll_fallback_after_server_restart(self):
        self.cmd({"cmd": "wait", "js": "document.querySelectorAll('tr.t').length>=2"})
        port = self.srv.port
        self.srv.close()
        r = self.cmd({"cmd": "wait", "js": "window.__live && document.body.classList.contains('down')", "timeout": 15000})
        self.assertTrue(r["ok"], r)
        self.st.ingest(self.b.emit("task_end", L_now(), task="render", result="ok"))
        self.srv = LiveServer(self.st, [self.a, self.b], port=port, tick=0.3).start()
        r = self.cmd({"cmd": "wait", "js": "!document.body.classList.contains('down') && "
                      "!!document.querySelector('tr.t[data-task=render][data-state=PASS]')", "timeout": 40000})
        self.assertTrue(r["ok"], r)
        self.matches_truth(r["snap"])
        self.assertEqual(r["snap"]["marker"], 1)

    def test_no_external_requests_no_page_errors(self):
        r = self.cmd({"cmd": "wait", "js": "document.querySelectorAll('tr.t').length>=2"})
        self.assertEqual(r["external"], []); self.assertEqual(r["errs"], [])


def L_now():
    import time
    return time.time_ns() // 1_000_000


if __name__ == "__main__":
    unittest.main()
