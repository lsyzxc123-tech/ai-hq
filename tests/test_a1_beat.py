import sys, pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools"))
import http.server, json, os, shutil, stat, sys, tempfile, threading, time, unittest
import a1_beat

class H(http.server.BaseHTTPRequestHandler):
    log, status = [], 200
    def _do(self):
        n = int(self.headers.get("Content-Length", 0)); H.log.append((self.command, self.path, json.loads(self.rfile.read(n))["body"], self.headers.get("Authorization")))
        self.send_response(H.status); self.end_headers(); self.wfile.write(b"{}")
    do_PATCH = do_POST = _do
    def log_message(self, *a): pass

@unittest.skipIf(sys.platform == "win32", "서버(리눅스)용 프로그램 — 가짜 systemctl 이 셸 스크립트")
class T(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.d, True)
        for s in ("alerts", "state", "bin"): os.makedirs(os.path.join(self.d, s))
        H.log, H.status = [], 200
        self.srv = http.server.HTTPServer(("127.0.0.1", 0), H); threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close); self.addCleanup(self.srv.shutdown)
        sc = os.path.join(self.d, "bin", "systemctl")
        open(sc, "w").write('#!/bin/sh\n[ -n "$FAKE_SYSTEMCTL_FAIL" ] && exit 1\necho "${FAKE_UNIT_STATE:-active}"\n'); os.chmod(sc, 0o755)
        self.env = dict(os.environ); os.environ["PATH"] = self.d + "/bin:" + os.environ["PATH"]
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(self.env)))
        os.environ.pop("FAKE_SYSTEMCTL_FAIL", None); os.environ["FAKE_UNIT_STATE"] = "active"
        self.tok = self.d + "/tok"; open(self.tok, "w").write("TESTTOKEN")
        self.ledger = self.d + "/ledger.jsonl"; open(self.ledger, "w").write("x\n")
    def args(self, *extra):
        return ["--api", "http://127.0.0.1:%d" % self.srv.server_port, "--issue", "7", "--comment-id", "99", "--token-file", self.tok,
                "--unit", "hq-c3-runner.service", "--ledger", self.ledger, "--alerts-dir", self.d + "/alerts", "--state", self.d + "/state", *extra]
    def beat(self, *extra): return a1_beat.main(self.args(*extra))
    def age(self, path, s): t = time.time() - s; os.utime(path, (t, t))
    def posts(self): return [b for m, p, b, t in H.log if m == "POST"]
    def codes(self): return [b.split()[1] for b in self.posts()]

    def test_healthy_only_patches_heartbeat(self):
        self.assertEqual(self.beat(), 0)
        self.assertEqual([(m, p) for m, p, b, t in H.log], [("PATCH", "/issues/comments/99")])
    def test_runner_dead_but_server_alive_is_caught(self):          # 12-26 E4 사례: 실행기 정지(종료 코드 3 = failed), 서버는 정상
        os.environ["FAKE_UNIT_STATE"] = "failed"
        self.beat(); self.beat()
        self.assertEqual(self.codes(), ["A1-RUNNER-DOWN"])            # 상태 바뀔 때 한 번만
        os.environ["FAKE_UNIT_STATE"] = "active"; self.beat()
        self.assertEqual([b.split()[:2] for b in self.posts()][-1], ["회복", "A1-RUNNER-DOWN"])
    def test_runner_hung_alive_but_ledger_not_growing(self):
        self.age(self.ledger, 4000); self.beat()
        self.assertEqual(self.codes(), ["A1-RUNNER-STALL"])
    def test_default_mode_without_ledger_never_checks_stall(self):
        a = self.args(); i = a.index("--ledger"); del a[i:i+2]
        self.age(self.ledger, 99999); self.assertEqual(a1_beat.main(a), 0); self.assertEqual(self.posts(), [])
    def test_job_interval_is_not_a_false_alarm(self):               # 주기 900초 = 원장이 15분 전 갱신이어도 정상
        self.age(self.ledger, 1000); self.beat(); self.assertEqual(self.posts(), [])
    def test_missing_ledger_or_unreadable_systemctl_is_abnormal_not_crash(self):
        os.remove(self.ledger); self.beat(); self.assertEqual(self.codes(), ["A1-RUNNER-STALL"])
        os.environ["FAKE_SYSTEMCTL_FAIL"] = "1"; self.beat()
        self.assertIn("A1-RUNNER-DOWN", self.codes())
    def test_disk_alert_once_with_code_only(self):
        open(self.d + "/alerts/disk.log", "w").write("/var/lib/secret/path 95% free\n")
        self.beat(); self.beat()
        self.assertEqual(self.codes(), ["A1-DISK"]); t = json.dumps(self.posts())
        self.assertNotIn("/var/lib", t); self.assertNotIn("95", t)
    def test_expired_token_or_blocked_api_fails_softly_and_retries(self):
        H.status = 401
        self.assertEqual(self.beat(), 2); self.assertEqual(self.beat(), 2)
        self.assertEqual(open(self.d + "/state/api-fail").read(), "2")
        self.assertFalse(os.path.exists(self.d + "/state/state.json"))   # 보고 못 했으니 상태 확정 안 함
        H.status = 200; open(self.d + "/alerts/ledger.log", "w").write("x\n")
        self.assertEqual(self.beat(), 0); self.assertEqual(self.codes(), ["A1-DISK"])   # 실패 중 생긴 경보도 복구 뒤 전달
        self.assertFalse(os.path.exists(self.d + "/state/api-fail"))
    def test_missing_token_file_or_dead_endpoint_does_not_crash(self):
        os.remove(self.tok); self.assertEqual(self.beat(), 2)
        open(self.tok, "w").write("T"); self.srv.shutdown(); self.srv.server_close()
        self.assertEqual(self.beat(), 2)
    def test_token_expiring_and_address_list_stale(self):
        self.age(self.tok, 84 * 86400); af = self.d + "/addr"; open(af, "w").write("x"); self.age(af, 100 * 86400)
        self.beat("--addr-file", af)
        self.assertEqual(sorted(self.codes()), ["A1-ADDR-STALE", "A1-TOKEN-EXPIRING"])
    def test_fresh_token_and_address_list_are_quiet(self):
        af = self.d + "/addr"; open(af, "w").write("x"); self.beat("--addr-file", af); self.assertEqual(self.posts(), [])
    def test_persistent_fault_reminds_every_six_hours_only(self):
        os.environ["FAKE_UNIT_STATE"] = "failed"; self.beat(); self.assertEqual(len(self.posts()), 1)
        p = self.d + "/state/state.json"; st = json.load(open(p)); st["A1-RUNNER-DOWN"]["sent"] -= 3600; json.dump(st, open(p, "w"))
        self.beat(); self.assertEqual(len(self.posts()), 1)               # 1시간 뒤엔 안 보냄
        st["A1-RUNNER-DOWN"]["sent"] -= 7 * 3600; json.dump(st, open(p, "w")); self.beat(); self.assertEqual(len(self.posts()), 2)
    def test_token_only_in_header_dry_run_sends_nothing(self):
        self.beat(); self.assertNotIn("TESTTOKEN", json.dumps([b for m, p, b, t in H.log])); self.assertEqual(H.log[0][3], "Bearer TESTTOKEN")
        H.log.clear(); os.environ["FAKE_UNIT_STATE"] = "failed"; self.beat("--dry-run"); self.assertEqual(H.log, [])
    def test_server_off_or_network_down_is_caught_by_watcher_side_only(self):
        now = time.time(); f = lambda s: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - s))
        self.assertFalse(a1_beat.stale(f(60), now)); self.assertTrue(a1_beat.stale(f(4000), now))   # 박동이 끊김 = 서버 꺼짐·네트워크 끊김
        self.assertTrue(a1_beat.stale("garbage", now)); self.assertTrue(a1_beat.stale(f(-600), now))

class T2(T):
    def test_heartbeat_text_matches_watcher_and_count_is_right(self):
        import a1_watch
        self.beat(); hb = H.log[-1][2]; self.assertIn("이상 0건", hb)
        os.environ["FAKE_UNIT_STATE"] = "failed"; H.log.clear(); self.beat(); self.assertIn("이상 1건", [b for m, p, b, t in H.log if m == "PATCH"][0])
    def test_stall_not_computed_when_unit_failed(self):
        os.environ["FAKE_UNIT_STATE"] = "failed"; self.age(self.ledger, 9999); self.beat(); self.assertEqual(self.codes(), ["A1-RUNNER-DOWN"])
    def test_token_boundary_83_vs_84_days(self):
        self.age(self.tok, 82 * 86400); self.beat(); self.assertEqual(self.posts(), [])
        self.age(self.tok, 84 * 86400); self.beat(); self.assertEqual(self.codes(), ["A1-TOKEN-EXPIRING"])
    def test_truncated_log_rearms(self):
        open(self.d + "/alerts/disk.log", "w").write("a\nb\n"); self.beat(); H.log.clear()
        open(self.d + "/alerts/disk.log", "w").write("a\n"); self.beat(); self.assertEqual(self.codes(), ["A1-DISK"])
    def test_corrupt_state_files_do_not_crash(self):
        open(self.d + "/state/state.json", "w").write('{"A1-DISK": 5, "x": {"bad": "no"}}'); open(self.d + "/state/lines-seen", "w").write("zz")
        self.assertEqual(self.beat(), 0)
    def test_alert_survives_heartbeat_patch_failure_order(self):
        os.environ["FAKE_UNIT_STATE"] = "failed"; self.beat(); self.assertEqual(H.log[0][0], "POST")   # 경보 먼저
    def test_maintenance_suppresses_then_expires(self):
        os.environ["FAKE_UNIT_STATE"] = "failed"; self.beat("--maint-minutes", "30"); self.assertEqual(self.posts(), [])
        self.assertIn("점검 until", H.log[-1][2])
        open(self.d + "/state/maint", "w").write(str(int(time.time()) - 5)); self.beat(); self.assertEqual(self.codes(), ["A1-RUNNER-DOWN"])   # 만료되면 진짜 장애 노출
        os.remove(self.d + "/state/state.json"); open(self.d + "/state/maint", "w").write(str(int(time.time()) + 99999)); H.log.clear(); self.beat(); self.assertEqual(self.codes(), ["A1-RUNNER-DOWN"])  # 상한 초과 표시는 무시
    def test_stale_is_utc_safe_under_dst_zone(self):
        os.environ["TZ"] = "America/New_York"; time.tzset()
        try:
            now = time.time(); f = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 600)); self.assertFalse(a1_beat.stale(f, now))
        finally: os.environ.pop("TZ", None); time.tzset()
for _n in [n for n in dir(T) if n.startswith("test_")]: setattr(T2, _n, None)    # 상속 시험은 T 에서만 돌림
if __name__ == "__main__": unittest.main()
