"""C2 실제 운영 통제 검증 종류 (#123 검토 12-07): keys·restore·soak·reboot·precall·leak 합성 시험.
실제 호스트 결과만 실제 PASS 로 인정된다 — 여기 PASS 는 도구가 맞게 판정하는지에 대한 합성 PASS."""
import os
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

    def test_soak_needs_full_duration_and_recovers_lost_lease(self):
        res = self.run_kind(c2_host.soak, 2, cfg={"clock": FakeClock(), "min_soak_minutes": 2})
        self.assertEqual(res["result"], "PASS", res["checks"])
        self.scope_ok(res)
        short = c2_host.soak(self.fresh("s2"), [self.ops], SHA, self.digest, 1, cfg={"clock": FakeClock()})
        self.assertEqual(next(c for c in short["checks"] if c["id"] == "duration")["result"], "FAIL")  # 60분 미만

    def test_reboot_needs_new_boot_and_old_queue_halts(self):
        soak = self.run_kind(c2_host.soak, 2, cfg={"clock": FakeClock("boot-a"), "min_soak_minutes": 2})
        d2 = Path(self.tmp.name) / "r"
        d2.mkdir()
        same = c2_host.reboot(d2, [self.ops], SHA, self.digest, soak, cfg={"clock": FakeClock("boot-a")})
        self.assertEqual(next(c for c in same["checks"] if c["id"] == "boot_changed")["result"], "FAIL")
        d3 = Path(self.tmp.name) / "r3"
        d3.mkdir()
        after = c2_host.reboot(d3, [self.ops], SHA, self.digest, soak, cfg={"clock": FakeClock("boot-b")})
        self.assertEqual(after["result"], "PASS", after["checks"])
        self.scope_ok(after)
        d4 = Path(self.tmp.name) / "r4"
        d4.mkdir()
        forged = c2_host.reboot(d4, [self.ops], SHA, self.digest, dict(soak, result="FAIL"),
                                cfg={"clock": FakeClock("boot-c")})
        self.assertNotEqual(forged["result"], "PASS")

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

    def test_precall_and_suite_are_separate_kinds(self):
        p = c2_host.precall(self.data, [self.ops], SHA, self.digest, run=lambda env: 0)
        self.assertEqual((p["kind"], p["result"]), ("precall", "PASS"))
        self.scope_ok(p)

    def test_every_kind_has_a_scope_and_judge_agrees(self):
        sys.path.insert(0, str(ROOT / "dashboard"))
        import gates
        self.assertEqual({k: tuple(v) for k, v in gates.RESULT_SCOPE.items()}, c2_host.SCOPE)


if __name__ == "__main__":
    unittest.main()
