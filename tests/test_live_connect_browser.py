"""실시간 관제 통합 — 진짜 hq_core 큐 + Hub + 서버 + 실제 브라우저. 새로고침 없이 화면이 큐 표와 같아지는지 본다 (합성, 운영 연결 없음)."""
import json
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "dashboard")); sys.path.insert(0, str(HERE))
import approval_queue  # noqa: E402
import live_connect as C  # noqa: E402
from live_server import LiveServer  # noqa: E402
from hq_core.queue import Queue  # noqa: E402
from test_live_browser import have_playwright  # noqa: E402


def now_ms():
    return time.time_ns() // 1_000_000


@unittest.skipUnless(have_playwright(), "node/playwright 없음")
class IntegratedBrowser(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.q = Queue(self.tmp.name, clock=now_ms); self.addCleanup(self.q.close)
        self.db = Path(self.tmp.name) / "synthetic-queue.sqlite3"
        self.prs = []
        self.state = C.HubState(["hq", "approvals", "securities", "pta"], task_ttl=10**9, src_ttl=2500)
        self.hub = C.Hub(self.state, {
            "queue": lambda now: C.read_queue(self.db, now),
            "approvals": lambda now: C.read_approvals(approval_queue.build(self.prs, {}, "")),
        })
        self.run = threading.Event(); self.run.set(); self.stop = threading.Event()
        threading.Thread(target=self.loop, daemon=True).start()
        self.srv = LiveServer(self.state, None, tick=0.3).start()
        self.proc = subprocess.Popen(["node", str(HERE / "live_browser_driver.js"), str(self.srv.port), "2500"],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, cwd=str(HERE))
        self.assertTrue(json.loads(self.proc.stdout.readline())["ready"])
        self.addCleanup(self.finish)

    def loop(self):
        while not self.stop.is_set():
            if self.run.is_set():
                self.hub.poll(now_ms())
            self.stop.wait(0.2)

    def finish(self):
        self.stop.set()
        try:
            self.proc.stdin.write(json.dumps({"cmd": "quit"}) + "\n"); self.proc.stdin.flush()
        except Exception:
            pass
        self.proc.kill(); self.proc.wait(); self.srv.close()

    def cmd(self, c):
        self.proc.stdin.write(json.dumps(c) + "\n"); self.proc.stdin.flush()
        return json.loads(self.proc.stdout.readline())

    def wait(self, js, timeout=8000):
        r = self.cmd({"cmd": "wait", "js": js, "timeout": timeout})
        self.assertTrue(r["ok"], r)
        return r["snap"]

    def row(self, task, state):
        return "!!document.querySelector('tr.t[data-task=\"%s\"][data-state=\"%s\"]')" % (task, state)

    def expected(self):
        m = {"running": "RUNNING", "queued": "RUNNING", "retry_wait": "RUNNING", "succeeded": "PASS", "failed": "FAIL", "cancelled": "NOT_RUN",
             "blocked": "APPROVAL_REQUIRED"}
        return {"job-%d" % r["id"]: m[r["state"]] for r in self.q.db.execute("SELECT id, state, attempt FROM jobs")
                if r["state"] in m and not (r["state"] == "queued" and r["attempt"] == 0)}

    def dom_jobs(self, snap):
        return {k.split("/")[1]: v for k, v in snap["tasks"].items() if k.split("/")[1].startswith("job-")}

    def match_queue(self, timeout=8):
        end = time.time() + timeout
        while True:
            snap = self.cmd({"cmd": "snap"})["snap"]
            if self.dom_jobs(snap) == self.expected():
                return snap
            if time.time() > end:
                self.fail("화면 %s != 큐 %s" % (self.dom_jobs(snap), self.expected()))
            time.sleep(0.2)

    def test_end_to_end_no_reload(self):
        s = self.wait("document.querySelectorAll('.unit').length>=4")
        w = self.q.register("claude")
        self.wait(self.row("ai:claude", "RUNNING"))                                   # AI 작업자가 나타남
        a, b, c = (self.q.submit("k%d" % i, {"value": i}, max_attempts=1) for i in range(3))
        d = self.q.submit("k9", {"value": 9})
        c1 = self.q.claim(w)
        self.wait(self.row("job-%d" % a, "RUNNING"))
        self.q.act(c1, "block")                                                       # 승인 대기
        s = self.wait(self.row("job-%d" % a, "APPROVAL_REQUIRED") + " && document.getElementById('mode').textContent.includes('승인 대기 1')")
        attempt = self.q.db.execute("SELECT attempt FROM jobs WHERE id=?", (a,)).fetchone()[0]
        self.q.issue_approval("r1", a, attempt, now_ms() + 10**6); self.q.resume("r1", a, attempt)
        for i in range(3):                                                            # 남은 일감을 차례로 처리 (일부 성공·일부 실패)
            cl = self.q.claim(w)
            if cl is None:
                break
            self.q.act(cl, "complete" if i % 2 == 0 else "fail", 1 if i % 2 == 0 else None)
        self.match_queue()
        # 승인 목록 출처: 새 PR 이 열리면 새로고침 없이 '승인 필요'
        self.prs.append({"repo": "ai-hq", "number": 99, "title": "t", "url": "u", "opened": "2026-12-15T00:00:00Z",
                         "head": "abcdef0", "draft": False, "mergeable_state": "clean"})
        self.wait(self.row("ai-hq#99", "APPROVAL_REQUIRED"))
        # 부서 연결 장애
        rw = sqlite3.connect(self.db); rw.execute("INSERT INTO unit_links VALUES('pta','disconnected','v1',1,'합성')"); rw.commit(); rw.close()
        self.wait("document.querySelector('.unit[data-unit=pta]').dataset.state==='FAIL'")
        rw = sqlite3.connect(self.db); rw.execute("UPDATE unit_links SET state='connected'"); rw.commit(); rw.close()
        s = self.wait("document.querySelector('.unit[data-unit=pta]').dataset.state==='NOT_RUN'")
        # 수집이 멈추면 '실행 중'을 그대로 두지 않는다 (실제는 모르는데 초록으로 두지 않음)
        rw = sqlite3.connect(self.db); rw.execute("DELETE FROM unit_links"); rw.commit(); rw.close()   # 큐가 연결 표가 있으면 비허브 접근을 거부함
        c3 = self.q.claim(w)
        self.assertIsNotNone(c3)
        d = c3[0]
        self.wait(self.row("job-%d" % d, "RUNNING") + " && !document.querySelector('tr.t[data-task=\"job-%d\"] td:last-child').textContent" % d)
        self.run.clear()
        s = self.wait(self.row("job-%d" % d, "UNKNOWN"), 12000)
        self.q.act(c3, "complete", 1)                                                 # 멈춘 동안 실제는 끝남
        self.run.set()
        s = self.wait(self.row("job-%d" % d, "PASS"))                                 # 복구 뒤 따라잡음
        s = self.match_queue()
        self.assertEqual(s["marker"], 1, "페이지가 새로고침됨")
        r = self.cmd({"cmd": "snap"})
        self.assertEqual(r["external"], []); self.assertEqual(r["errs"], [])


if __name__ == "__main__":
    unittest.main()
