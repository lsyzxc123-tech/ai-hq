import sys, pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools"))
import http.server, json, threading, time, unittest, a1_watch
class H(http.server.BaseHTTPRequestHandler):
    body = {}; code = 200
    def do_GET(self): self.send_response(H.code); self.end_headers(); self.wfile.write(json.dumps(H.body).encode())
    def log_message(self, *a): pass
f = lambda s: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - s))
class T(unittest.TestCase):
    def setUp(self):
        self.s = http.server.HTTPServer(("127.0.0.1", 0), H); threading.Thread(target=self.s.serve_forever, daemon=True).start(); H.code = 200
        self.api = "http://127.0.0.1:%d" % self.s.server_port; self.addCleanup(self.s.server_close); self.addCleanup(self.s.shutdown)
    def chk(self, upd, body, **k): H.body = {"updated_at": f(upd), "body": body}; return a1_watch.check(self.api, 1, "t", **k)
    def test_fresh_clean_ok(self): self.assertTrue(self.chk(120, "박동 x 이상 0건"))
    def test_fresh_but_fault_fails(self): self.assertFalse(self.chk(120, "박동 x 이상 1건"))
    def test_server_off_stale_fails(self): self.assertFalse(self.chk(3600, "박동 x 이상 0건"))
    def test_unparsable_body_fails(self): self.assertFalse(self.chk(60, "????"))
    def test_unreadable_or_404_or_dead_fails(self):
        H.code = 404; self.assertFalse(a1_watch.check(self.api, 1, "t")); self.s.shutdown(); self.s.server_close(); self.assertFalse(a1_watch.check(self.api, 1, "t"))
    @unittest.skipIf(sys.platform == "win32", "실제 실행은 리눅스 러너 — -I 는 PYTHONIOENCODING 을 무시해 윈도 콘솔 인코딩으로 출력이 깨짐")
    def test_output_has_no_state_details(self):
        import subprocess, os, sys
        H.body = {"updated_at": f(60), "body": "박동 SECRET 이상 2건"}
        r = subprocess.run([sys.executable, "-I", str(pathlib.Path(__file__).resolve().parents[1] / "tools" / "a1_watch.py")], env={**os.environ, "A1_API": self.api, "A1_COMMENT_ID": "1", "GH_TOKEN": "TOK", "GITHUB_OUTPUT": "", "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual((r.returncode, r.stdout.strip(), r.stderr), (0, "실패", "")); self.assertNotIn("SECRET", r.stdout + r.stderr)
class M(T):
    def test_maintenance_valid_expired_and_too_long(self):
        iso = lambda s: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + s))
        self.assertTrue(self.chk(60, "박동 x 점검 until " + iso(1800)))
        self.assertFalse(self.chk(60, "박동 x 점검 until " + iso(-10)))          # 만료
        self.assertFalse(self.chk(60, "박동 x 점검 until " + iso(86400)))        # 갱신+2시간 초과
M.test_fresh_clean_ok = M.test_fresh_but_fault_fails = M.test_server_off_stale_fails = M.test_unparsable_body_fails = M.test_unreadable_or_404_or_dead_fails = M.test_output_has_no_state_details = None
class D(unittest.TestCase):
    def test_dedupe(self):
        sf = a1_watch.should_fail
        self.assertFalse(sf(None, [])); self.assertTrue(sf("stale", []))
        self.assertTrue(sf("stale", [("success", None)]))              # 새 장애
        self.assertFalse(sf("stale", [("failure", "stale")]))          # 같은 장애 지속 -> 조용
        self.assertTrue(sf("fault", [("failure", "stale")]))           # 분류 바뀜 -> 즉시
        self.assertTrue(sf("stale", [("suppressed", "stale")] * 5 + [("failure", "stale")]))     # 90분마다 재알림
        self.assertFalse(sf("stale", [("suppressed", "stale")] * 4 + [("failure", "stale")]))
        self.assertTrue(sf("stale", [("suppressed", "stale")] * 8))                              # 실패가 창 밖이어도 재알림(창이 가득 차도 사라지지 않음)


class E(unittest.TestCase):
    def test_suppressed_is_visible_and_never_counts_as_normal(self):
        d = a1_watch.decide("stale", [("failure", "stale")])
        self.assertEqual(d, "suppressed"); self.assertEqual(a1_watch.label(d), "장애 계속 중(메일 줄임)")
        self.assertFalse(a1_watch.counts_as_normal(a1_watch.label(d))); self.assertFalse(a1_watch.counts_as_normal(a1_watch.label("fail")))
        self.assertTrue(a1_watch.counts_as_normal(a1_watch.label("ok")))
    def test_suppressed_runs_still_count_in_streak_and_repeat_fires(self):
        h = [("suppressed", "stale")] * 5 + [("failure", "stale")]
        self.assertEqual(a1_watch.decide("stale", h), "fail")                    # 첫 실패 뒤 6회 지속 → 7번째 실행(약 105분)에 다시 실패
        self.assertEqual(a1_watch.decide("stale", h[1:]), "suppressed")
    def test_long_outage_keeps_renotifying_with_the_real_8_run_window(self):
        """GPT r1 ②: 20회 넘게 이어지는 장애에서도 6회 간격 재실패가 계속 나야 한다(창 8개, 절대 연속 횟수 modulo 금지)."""
        hist, fails = [], []
        for i in range(60):
            d = a1_watch.decide("stale", hist[:8])
            fails.append(d == "fail")
            hist.insert(0, ("failure", "stale") if d == "fail" else ("suppressed", "stale"))
        self.assertEqual([i for i, f in enumerate(fails) if f], list(range(0, 60, 6)))
        for i in range(3):                                   # 창이 전부 억제 초록이어도(실패가 창 밖) 다시 실패
            self.assertEqual(a1_watch.decide("stale", [("suppressed", "stale")] * 8), "fail")
        d2 = [a1_watch.decide("fault", hist[:8])]            # 분류가 바뀌면 억제하지 않음
        self.assertEqual(d2, ["fail"])
        self.assertEqual(a1_watch.decide("stale", [("success", None)] + hist[:7]), "fail")   # 사이에 정상이 끼면 새 장애
        self.assertEqual(a1_watch.decide("stale", [("suppressed", "fault"), ("failure", "stale")]), "fail")   # 다른 분류의 억제 실행은 이어 붙이지 않음
    def test_class_change_and_recovery_never_suppressed(self):
        self.assertEqual(a1_watch.decide("fault", [("suppressed", "stale")]), "fail")
        self.assertEqual(a1_watch.decide(None, [("failure", "stale")]), "ok")
    def test_history_from_jobs_reads_step_names(self):
        runs = {"workflow_runs": [{"id": 2, "status": "completed", "conclusion": "success"}, {"id": 1, "status": "completed", "conclusion": "failure"}]}
        jobs = {2: [{"steps": [{"name": "장애 계속 중(메일 줄임):stale", "conclusion": "success"}]}], 1: [{"steps": [{"name": "실패 — 박동 오래됨", "conclusion": "failure"}]}]}
        self.assertEqual(a1_watch.history_from_jobs(runs, jobs), [("suppressed", "stale"), ("failure", "stale")])
        self.assertEqual(a1_watch.decide("stale", a1_watch.history_from_jobs(runs, jobs)), "suppressed")
    def test_diagnose_classes(self):
        s = http.server.HTTPServer(("127.0.0.1", 0), H); threading.Thread(target=s.serve_forever, daemon=True).start(); api = "http://127.0.0.1:%d" % s.server_port
        try:
            H.code = 200; H.body = {"updated_at": f(60), "body": "박동 x 이상 0건"}; self.assertIsNone(a1_watch.diagnose(api, 1, "t"))
            H.body = {"updated_at": f(60), "body": "박동 x 이상 2건"}; self.assertEqual(a1_watch.diagnose(api, 1, "t"), "fault")
            H.body = {"updated_at": f(4000), "body": "박동 x 이상 0건"}; self.assertEqual(a1_watch.diagnose(api, 1, "t"), "stale")
            H.code = 404; self.assertEqual(a1_watch.diagnose(api, 1, "t"), "stale")
        finally: s.shutdown(); s.server_close()

if __name__ == "__main__": unittest.main()


class WorkflowSteps(unittest.TestCase):
    """단계 이름은 증거 기준선(alert_a1_baseline: ok_step·drill_step)과 억제 표시가 읽는 값 — 바뀌면 증거가 깨짐."""
    def test_step_names_and_least_privilege(self):
        wf = (pathlib.Path(__file__).resolve().parents[1] / ".github" / "workflows" / "hq-a1-watch.yml").read_text(encoding="utf-8")
        for name in ("박동 확인", "실패 — 박동 오래됨", "실패 — 이상 보고", "장애 계속 중(메일 줄임)"):
            self.assertIn(name, wf)
        self.assertIn("contents: read", wf); self.assertIn("actions: read", wf)
        self.assertNotIn("pull_request_target", wf); self.assertNotIn("contents: write", wf)
        self.assertIn('cron: "7,22,37,52 * * * *"', wf)
        self.assertIn("python3 -I tools/a1_watch.py", wf)
