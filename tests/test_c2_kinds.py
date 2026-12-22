"""C2 실제 운영 통제 검증 종류 (#123 검토 12-07): keys·restore·soak·reboot·precall·leak 합성 시험.
실제 호스트 결과만 실제 PASS 로 인정된다 — 여기 PASS 는 도구가 맞게 판정하는지에 대한 합성 PASS."""
import json
from c2_result_helper import write_result
import os
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import c2_host  # noqa: E402
from test_c2_host import SHA, Host  # noqa: E402


class FakeClock:
    def __init__(self, boot="boot-a"):
        self.t, self.m, self.b = 1_800_000_000_000, 10_000, boot

    def now(self):
        return self.t

    def mono(self):
        return self.m

    def boot(self):
        return self.b

    def sleep(self, ms):
        self.t += ms
        self.m += ms


class Kinds(Host):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(c2_host, "PEAK_RSS", lambda: 50 * 2 ** 20)   # 메모리 측정은 플랫폼마다 다름
        p.start()
        self.addCleanup(p.stop)

    def test_soak_memory_unknown_is_not_a_pass(self):
        with mock.patch.object(c2_host, "PEAK_RSS", lambda: None):          # Windows: 측정 불가 → PASS 아님
            res = self.run_kind(c2_host.soak, 2, cfg={"clock": FakeClock(), "min_soak_minutes": 2})
        self.assertEqual(res["result"], "NOT_RUN")

    def run_kind(self, fn, *extra, cfg=None):
        return fn(self.data, [self.ops], SHA, self.digest, *extra, **({"cfg": cfg} if cfg is not None else {}))

    def scope_ok(self, res):
        ids = {c["id"] for c in res["checks"]}
        self.assertTrue(set(c2_host.SCOPE[res["kind"]]) <= ids, (res["kind"], ids))

    def test_restore_blocks_reuse_of_jobs_and_approvals(self):
        res = self.run_kind(c2_host.restore, cfg={"clock": FakeClock()})
        self.assertEqual(res["result"], "PASS", res["checks"])
        self.scope_ok(res)
        self.assertEqual(len(res["tool_sha"]), 64)
        self.assertIs(res["self_detected"], False)     # 같은 부팅 복원은 아직 자체 감지 못 함 (G-P2-RESTORE, C3)

    def test_soak_needs_full_duration_and_recovers_lost_lease(self):
        res = self.run_kind(c2_host.soak, 2, cfg={"clock": FakeClock(), "min_soak_minutes": 2})
        self.assertEqual(res["result"], "PASS", res["checks"])
        self.scope_ok(res)
        short = c2_host.soak(self.fresh("s2"), [self.ops], SHA, self.digest, 1, cfg={"clock": FakeClock()})
        self.assertEqual(next(c for c in short["checks"] if c["id"] == "duration")["result"], "FAIL")  # 60분 미만

    def save(self, name, obj):
        f = Path(self.tmp.name) / name
        f.write_text(json.dumps(obj))
        return str(f)

    def test_reboot_needs_new_boot_and_old_queue_halts(self):
        soak_res = self.run_kind(c2_host.soak, 2, cfg={"clock": FakeClock("boot-a"), "min_soak_minutes": 2})
        soak = self.save("soak.json", soak_res)
        d2 = Path(self.tmp.name) / "r"
        d2.mkdir()
        cont = FakeClock("boot-a")
        cont.m += 10 ** 9                                       # 같은 부팅: 단조 시계가 이어짐
        same = c2_host.reboot(d2, [self.ops], SHA, self.digest, soak, cfg={"clock": cont})
        self.assertEqual(next(c for c in same["checks"] if c["id"] == "boot_changed")["result"], "FAIL")
        d3 = Path(self.tmp.name) / "r3"
        d3.mkdir()
        after = c2_host.reboot(d3, [self.ops], SHA, self.digest, soak, cfg={"clock": FakeClock("boot-b")})
        self.assertEqual(after["result"], "PASS", after["checks"])
        self.scope_ok(after)
        self.assertEqual(len(after["previous_sha256"]), 64)
        d4 = Path(self.tmp.name) / "r4"
        d4.mkdir()
        forged = c2_host.reboot(d4, [self.ops], SHA, self.digest, self.save("f.json", dict(soak_res, result="FAIL")),
                                cfg={"clock": FakeClock("boot-c")})
        self.assertNotEqual(forged["result"], "PASS")

    def test_reboot_ignores_forged_boot_and_other_halted_queue(self):
        """검증 1차 #1: 결과 파일의 boot·queue_dir 를 고쳐 재부팅 없이 PASS 못 함."""
        clk = FakeClock("boot-a")
        soak_res = self.run_kind(c2_host.soak, 2, cfg={"clock": clk, "min_soak_minutes": 2})
        restored = c2_host.restore(self.fresh("rs"), [self.ops], SHA, self.digest, cfg={"clock": FakeClock("boot-a")})
        other = str(Path(restored["data"]) / "live")            # 도구가 만든 다른 큐
        for name, forged in (("b.json", dict(soak_res, boot="0" * 64)),
                             ("q.json", dict(soak_res, boot="0" * 64, queue_dir=other))):
            r = c2_host.reboot(self.fresh("x" + name[0]), [self.ops], SHA, self.digest, self.save(name, forged),
                               cfg={"clock": FakeClock("boot-a")})
            self.assertNotEqual(r["result"], "PASS", r["checks"])
        # 검증 2차 #1: 큐 파일의 부팅 식별자를 바꿔 재부팅을 꾸며도 서명된 soak 결과의 boot 와 달라 PASS 아님
        q = Path(soak_res["queue_dir"]) / "synthetic-queue.sqlite3"
        db = sqlite3.connect(str(q))
        db.execute("UPDATE clock_guard SET boot='boot-z'")
        db.commit()
        db.close()
        r = c2_host.reboot(self.fresh("xz"), [self.ops], SHA, self.digest, self.save("z.json", soak_res),
                           cfg={"clock": FakeClock("boot-a")})
        self.assertNotEqual(r["result"], "PASS", r["checks"])
        db = sqlite3.connect(str(q))
        db.execute("DELETE FROM clock_guard")
        db.commit()
        db.close()
        r = c2_host.reboot(self.fresh("xe"), [self.ops], SHA, self.digest, self.save("e.json", soak_res),
                           cfg={"clock": FakeClock("boot-b")})                 # 행 없음: 죽지 않고 FAIL
        self.assertNotEqual(r["result"], "PASS")
        # 같은 부팅에서 큐를 손으로 정지시켜도 사유가 재시작이 아니면 PASS 아님
        db = sqlite3.connect(str(Path(soak_res["queue_dir"]) / "synthetic-queue.sqlite3"))
        db.execute("UPDATE clock_guard SET halted='manual:x', boot='boot-z'")
        db.commit()
        db.close()
        r = c2_host.reboot(self.fresh("xm"), [self.ops], SHA, self.digest, self.save("m.json", soak_res),
                           cfg={"clock": FakeClock("boot-b")})
        self.assertEqual(next(c for c in r["checks"] if c["id"] == "restart_halted")["result"], "FAIL")

    def fresh(self, name):
        d = Path(self.tmp.name) / name
        d.mkdir()
        return d

    def test_keys_readable_key_or_writable_db_fails(self):
        key = Path(self.tmp.name) / "approver.key"
        key.write_text("k")
        db = Path(self.tmp.name) / "control.sqlite3"
        db.write_text("")
        self.assertEqual(self.run_kind(c2_host.keys, str(key), str(db))["result"], "FAIL")   # 같은 계정이 읽고 씀
        with mock.patch.object(c2_host, "READABLE", lambda p: False), \
                mock.patch.object(c2_host, "OTHER_OWNER", lambda p: True), \
                mock.patch.object(c2_host, "WRITABLE", lambda p: False):
            ok = c2_host.keys(self.fresh("k2"), [self.ops], SHA, self.digest, str(key), str(db))
            self.assertEqual(ok["result"], "PASS", ok["checks"])
            self.scope_ok(ok)
            missing = c2_host.keys(self.fresh("k3"), [self.ops], SHA, self.digest, str(key), str(db) + ".none")
            self.assertNotEqual(missing["result"], "PASS")
        with mock.patch.object(c2_host, "READABLE", lambda p: None):
            self.assertNotEqual(c2_host.keys(self.fresh("k4"), [self.ops], SHA, self.digest, "x", str(db))["result"],
                                "PASS")

    def test_keys_signing_env_fails(self):
        with mock.patch.dict(os.environ, {"HQ_SIGN_KEY": "x"}):
            res = c2_host.keys(self.data, [self.ops], SHA, self.digest, "nope", "nope")
        self.assertNotEqual(res["result"], "PASS")

    def test_leak_scan_counts_only(self):
        logs = Path(self.tmp.name) / "logs"
        logs.mkdir()
        (logs / "a.log").write_text("ok line")
        res = self.run_kind(c2_host.leak, [str(logs)])
        self.assertEqual(res["result"], "PASS", res["checks"])
        self.scope_ok(res)
        secret = "gh" + "p_" + "A" * 36
        (logs / "b.log").write_text("token " + secret)
        d2 = Path(self.tmp.name) / "l2"
        d2.mkdir()
        bad = c2_host.leak(d2, [self.ops], SHA, self.digest, [str(logs)])
        self.assertEqual(bad["result"], "FAIL")
        self.assertNotIn(secret, str(bad))
        d3 = Path(self.tmp.name) / "l3"
        d3.mkdir()
        self.assertEqual(c2_host.leak(d3, [self.ops], SHA, self.digest, [str(Path(self.tmp.name) / "none")])["result"],
                         "FAIL")                                # 아무것도 안 봤으면 PASS 아님
        (logs / "b.log").unlink()
        mixed = c2_host.leak(self.fresh("l4"), [self.ops], SHA, self.digest, [str(logs), str(Path(self.tmp.name) / "none")])
        self.assertEqual(mixed["result"], "FAIL")              # 검증 1차 #5: 빈 경로가 하나라도 있으면 PASS 아님
        self.assertEqual(sorted(mixed["scanned_roots"].values()), [0, 1])

    def test_precall_and_suite_are_separate_kinds(self):
        def ran(n, last="OK"):
            def run(env):
                Path(env["TMPDIR"]).parent.joinpath("precall.log").write_text("....\n" + "-" * 10 + "\nRan %d tests in 1s\n\n%s\n" % (n, last))
                write_result(env, n, last)
                return 0
            return run
        p = c2_host.precall(self.data, [self.ops], SHA, self.digest, run=ran(12))
        self.assertEqual((p["kind"], p["result"]), ("precall", "PASS"))
        self.scope_ok(p)
        zero = c2_host.precall(self.fresh("p0"), [self.ops], SHA, self.digest, run=ran(0, "NO TESTS RAN"))
        self.assertEqual(zero["result"], "FAIL")              # 검증 1차: 시험 0개 실행은 PASS 아님
        self.assertTrue(all(t.startswith("tests.test_hq_router.") for t in c2_host.PRECALL_TESTS))

    def _suite(self, name, **kw):
        """suite() whose runner only writes the structured verdict file (what the real child does)."""
        def run(env):
            write_result(env, kw.get("n", 12), kw.get("last", "OK"), **kw.get("override", {}))
            return kw.get("rc", 0)
        return c2_host.suite(self.fresh(name), [self.ops], SHA, self.digest, run=run)

    def test_suite_verdict_comes_from_the_result_file_not_the_log(self):
        """GPT S3 6th round: stray or forged log lines (even fake `Ran N tests` / `OK` pairs) never decide PASS/FAIL."""
        fake = "Ran 12 tests in 1s\nOK (skipped=1)\nRan 1 test in 0.1s\nOK\nchanged\n"
        def noisy(env, n, last, **o):
            write_result(env, n, last, **o)
            Path(env["TMPDIR"]).parent.joinpath("suite.log").write_text(fake)
        def go(name, n, last, rc=0, **o):
            return c2_host.suite(self.fresh(name), [self.ops], SHA, self.digest,
                                 run=lambda env: (noisy(env, n, last, **o), rc)[1])["result"]
        self.assertEqual(go("n1", 12, "OK (skipped=2, expected failures=1)"), "PASS")          # real OK + noise
        self.assertEqual(go("n2", 12, "FAILED (failures=1)"), "FAIL")                          # fake OK after real FAILED
        self.assertEqual(go("n3", 12, "FAILED (failures=1)", rc=0), "FAIL")                    # exit code 0 does not rescue it
        self.assertEqual(go("n4", 0, "OK"), "FAIL")                                            # real 0 tests + fake success
        self.assertEqual(go("n5", 12, "OK", unexpectedSuccesses=1), "FAIL")
        self.assertEqual(go("n6", 12, "OK", errors=1), "FAIL")
        self.assertEqual(go("n7", 12, "OK", rc=1), "FAIL")

    def test_suite_without_valid_result_file_fails(self):
        for i, content in enumerate((None, "not json", "[]", '{"ok": true}', '{"ok": true, "run": "12", "failures": 0, "errors": 0, '
                                     '"skipped": 0, "expectedFailures": 0, "unexpectedSuccesses": 0}')):
            def run(env, content=content):
                Path(env["TMPDIR"]).parent.joinpath("suite.log").write_text("Ran 12 tests in 1s\n\nOK\n")   # a good log alone is not enough
                if content is not None:
                    Path(env["HQ_UNITTEST_RESULT"]).write_text(content)
                return 0
            self.assertEqual(c2_host.suite(self.fresh("w%d" % i), [self.ops], SHA, self.digest, run=run)["result"], "FAIL", content)

    def test_real_runner_ignores_fake_summary_prints_and_counts_skips(self):
        td = Path(self.tmp.name) / "faketests"
        td.mkdir()
        (td / "test_fake.py").write_text(
            "import unittest\n"
            "class T(unittest.TestCase):\n"
            "    def test_a(self): print('Ran 1 test in 0.1s\\nOK')\n"
            "    @unittest.skip('s')\n"
            "    def test_b(self): pass\n")
        res = c2_host._unittest("suite", ["discover", "-s", str(td)], self.fresh("rr"), [self.ops], SHA, self.digest, None, None)
        self.assertEqual(res["result"], "PASS", res["checks"])
        c3 = c2_host._unittest("suite", ["discover", "-s", str(td)], self.fresh("rr3"), [self.ops], SHA, self.digest, None, None,
                               extra=lambda d, cfg: [])
        self.assertEqual(c3["result"], "FAIL", c3["checks"])                                   # a skipped control test is not a C3 PASS
        (td / "test_bad.py").write_text("import unittest\nclass B(unittest.TestCase):\n    def test_x(self):\n        self.fail('x')\n")
        bad = c2_host._unittest("suite", ["discover", "-s", str(td)], self.fresh("rr2"), [self.ops], SHA, self.digest, None, None)
        self.assertEqual(bad["result"], "FAIL", bad["checks"])

    def test_keys_records_targets_and_checks_folder(self):
        key = Path(self.tmp.name) / "approver.key"
        key.write_text("k")
        db = Path(self.tmp.name) / "control.sqlite3"
        db.write_text("")
        with mock.patch.object(c2_host, "READABLE", lambda p: False), \
                mock.patch.object(c2_host, "OTHER_OWNER", lambda p: True), \
                mock.patch.object(c2_host, "WRITABLE", lambda p: Path(p).resolve() == db.parent.resolve()):
            r = c2_host.keys(self.fresh("kf"), [self.ops], SHA, self.digest, str(key), str(db))
        self.assertEqual(next(c for c in r["checks"] if c["id"] == "control_db_readonly")["result"], "FAIL")
        self.assertEqual(r["targets"]["control_db"], str(db.resolve()))
        nest = Path(self.tmp.name) / "a" / "b"
        nest.mkdir(parents=True)
        key, db = nest / "approver.key", nest / "control.sqlite3"
        key.write_text("k")
        db.write_text("")
        top = nest.parent.resolve()                           # 검증 2차: 상위 폴더로 폴더째 바꿔치기 가능
        with mock.patch.object(c2_host, "READABLE", lambda p: False), \
                mock.patch.object(c2_host, "OTHER_OWNER", lambda p: True), \
                mock.patch.object(c2_host, "WRITABLE", lambda p: Path(p) == top):
            r = c2_host.keys(self.fresh("kg"), [self.ops], SHA, self.digest, str(key), str(db))
        bad = {c["id"] for c in r["checks"] if c["result"] != "PASS"}
        self.assertTrue({"control_db_readonly", "key_unreadable"} <= bad, r["checks"])

    def test_preflight_requires_separation_from_operations(self):
        """#124 검토: 기존 운영 시스템과 C2 환경 완전 분리 — 보관함 체크아웃·운영 AI 설정이 있으면 FAIL."""
        self.assertEqual(self.check(self.pre(), "separation"), "PASS")
        (self.home / "work" / "ai-hq-inbox").mkdir(parents=True)
        self.assertEqual(self.check(self.pre(data=self.fresh("p1")), "separation"), "FAIL")
        (self.home / "work" / "ai-hq-inbox").rmdir()
        repo = self.home / "copy" / ".git"
        repo.mkdir(parents=True)
        (repo / "config").write_text('[remote "origin"]\n\turl = https://github.com/x/ai-hq-inbox.git\n')
        self.assertEqual(self.check(self.pre(data=self.fresh("p2")), "separation"), "FAIL")
        (repo / "config").write_text("")
        for i, where in enumerate((".work/ai-hq-inbox", "inbox.git")):   # 숨은 폴더·bare 복제본
            d = self.home / where
            d.mkdir(parents=True)
            if where.endswith(".git"):
                (d / "config").write_text('url = git@github.com:x/ai-hq-inbox.git')
            self.assertEqual(self.check(self.pre(data=self.fresh("q%d" % i)), "separation"), "FAIL", where)
            __import__("shutil").rmtree(d)
        (self.home / ".claude").mkdir()
        self.assertEqual(self.check(self.pre(data=self.fresh("p3")), "separation"), "FAIL")

    def test_tool_sha_ignores_crlf(self):
        self.assertEqual(c2_host.norm_sha(b"a\r\nb\n"), c2_host.norm_sha(b"a\nb\n"))

    def test_every_kind_has_a_scope_and_judge_agrees(self):
        sys.path.insert(0, str(ROOT / "dashboard"))
        import gates
        self.assertEqual({k: tuple(v) for k, v in gates.RESULT_SCOPE.items()}, c2_host.SCOPE)


if __name__ == "__main__":
    unittest.main()
