"""C3 진입 관문 4개(G-1B-SIDEFX·G-P2-RESTORE·G-P2-MIGRATE·G-P4-SINGLE)의 실제 점검 종류 합성 시험.
점검 종류 = 그 관문의 통제 시험을 호스트에서 돌림(precall 방식) + 시험으로는 못 보이는 운영 사실 1개.
운영 사실을 아직 못 보이면 NOT_RUN 이라 종류 혼자서는 PASS 가 안 된다 (관문 기준을 낮추지 않음).
여기 PASS 는 도구가 맞게 판정하는지에 대한 합성 PASS 다 — 실제 PASS 는 그 호스트의 결과 파일로만 (dashboard/gates.py)."""
import json
from c2_result_helper import write_result
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "dashboard"))
import c2_host  # noqa: E402
import gates  # noqa: E402
from test_c2_host import SHA  # noqa: E402
from test_c2_kinds import FakeClock, Kinds  # noqa: E402

KINDS = {"sidefx": ("G-1B-SIDEFX", ["V5"], c2_host.SIDEFX_TESTS), "anchor": ("G-P2-RESTORE", ["V5"], c2_host.ANCHOR_TESTS),
         "migrate": ("G-P2-MIGRATE", [], c2_host.MIGRATE_TESTS), "single": ("G-P4-SINGLE", ["V1"], c2_host.SINGLE_TESTS),
         "sign": ("G-P6-SIGN", [], c2_host.SIGN_TESTS), "store": ("G-P7-STORE", ["V8"], c2_host.STORE_TESTS)}


def ran(kind, n=9, last="OK", rc=0):
    def run(env):
        Path(env["TMPDIR"]).parent.joinpath(kind + ".log").write_text("....\n" + "-" * 10 + "\nRan %d tests in 1s\n\n%s\n" % (n, last))
        write_result(env, n, last)
        return rc
    return run


class C3Kinds(Kinds):
    def fresh(self, name):
        d = Path(self.tmp.name) / name
        d.mkdir()
        return d

    def go(self, kind, data=None, **kw):
        fn = getattr(c2_host, kind)
        return fn(data or self.data, [self.ops], SHA, self.digest, cfg={"clock": FakeClock()}, **kw)

    def test_test_names_really_exist(self):
        """오타로 0개 시험이 도는 것을 막는다: 목록의 모든 이름이 실제로 불러와진다."""
        sys.path.insert(0, str(ROOT / "tests"))
        for kind, (_, _, names) in KINDS.items():
            suite = unittest.defaultTestLoader.loadTestsFromNames(names)
            bad = [t for t in self.flat(suite) if t.__class__.__name__ == "_FailedTest"]
            self.assertEqual(bad, [], kind)
            self.assertGreater(suite.countTestCases(), 0, kind)

    def flat(self, suite):
        for t in suite:
            if isinstance(t, unittest.TestSuite):
                yield from self.flat(t)
            else:
                yield t

    def test_every_kind_has_the_scope_and_its_gate_accepts_it(self):
        reg = json.loads((ROOT / "registry" / "stages.json").read_text(encoding="utf-8"))
        gate = {g["id"]: g for g in reg["gates"]}
        for kind, (gid, covers, _) in KINDS.items():
            self.assertEqual(gate[gid]["accepts"], {kind: covers}, gid)
            self.assertEqual(gate[gid]["require"], [kind], gid)
            self.assertEqual(gates.RESULT_SCOPE[kind], c2_host.SCOPE[kind])
        self.assertEqual(gates.structure_errors(reg), [])        # accepts ⊆ 관문 checks, require ⊆ accepts, 알려진 종류만

    def test_unproven_operation_fact_keeps_the_kind_from_passing(self):
        for kind in ("sidefx", "single", "sign", "store"):
            res = self.go(kind, self.fresh(kind), run=ran(kind))
            self.assertEqual(res["kind"], kind)
            self.assertEqual(self.check(res, kind), "PASS")
            self.assertEqual(self.check(res, "glue_in_operation" if kind in ("sidefx", "single") else "store_in_operation"), "NOT_RUN")
            if kind in ("sign", "store"):
                self.assertEqual(self.check(res, "store_host_probe"), "PASS")
            self.assertEqual(res["result"], "NOT_RUN", kind)
            self.scope_ok(res)

    def test_anchor_passes_only_when_the_queue_stops_a_restored_copy_itself(self):
        res = self.go("anchor", run=ran("anchor"))
        self.scope_ok(res)
        detect = self.check(res, "hub_restore_detect")
        self.assertEqual(detect, "PASS")          # 실제 기준점(hq_core.queue anchor)으로 복원본이 스스로 정지 (#370)
        self.assertEqual(res["result"], "PASS")

    def test_migrate_cannot_pass_while_the_alarm_is_not_wired(self):
        ok = self.go("migrate", run=ran("migrate"))
        self.assertEqual((self.check(ok, "migrate"), self.check(ok, "disk_alarm"), ok["result"]), ("PASS", "NOT_RUN", "NOT_RUN"))
        self.scope_ok(ok)
        for name, kw in (("f1", dict(run=ran("migrate", last="FAILED (failures=1)", rc=1))),
                         ("f0", dict(run=ran("migrate", n=0, last="NO TESTS RAN")))):
            self.assertEqual(self.go("migrate", self.fresh(name), **kw)["result"], "FAIL", name)

    def test_host_probe_fails_when_the_log_stops_keeping_its_promises(self):
        from unittest import mock
        from hq_core.signed_log import SignedLog
        for name, patch in (("mac", mock.patch.object(SignedLog, "_check_mac", lambda self, row: None)),
                            ("signature", mock.patch.object(SignedLog, "_check_signature", lambda self, e, n, g: None)),
                            ("nonce", mock.patch.object(SignedLog, "_take_nonce", lambda self, n: None)),
                            ("lock", mock.patch.object(SignedLog, "_lock", lambda self: __import__("contextlib").nullcontext()))):
            with patch:
                res = self.go("sign", self.fresh("p" + name), run=ran("sign"))
            self.assertEqual(self.check(res, "store_host_probe"), "FAIL", name)
            self.assertEqual(res["result"], "FAIL", name)

    def test_skipped_control_tests_are_not_a_pass(self):
        for kind in KINDS:
            res = self.go(kind, self.fresh("s" + kind), run=ran(kind, last="OK (skipped=1)"))
            self.assertEqual(self.check(res, kind), "FAIL", kind)
            self.assertEqual(res["result"], "FAIL", kind)

    def test_record_binds_each_kind_to_its_own_gate_only(self):
        inbox = Path(self.tmp.name) / "ai-hq-inbox"
        inbox.mkdir()
        reg = json.loads((ROOT / "registry" / "stages.json").read_text(encoding="utf-8"))
        for kind, (gid, covers, _) in KINDS.items():
            res = self.go(kind, self.fresh("r" + kind), run=ran(kind))
            f = inbox / (kind + ".json")
            f.write_text(json.dumps(res))
            rec = c2_host.record(f, "host-x", gid, covers, inbox=inbox, register=reg)
            self.assertEqual((rec["level"], rec["covers"]), ("real", covers))
            for other, (oid, _, _) in KINDS.items():
                if other != kind:
                    with self.assertRaises(ValueError):
                        c2_host.record(f, "host-x", oid, covers, inbox=inbox, register=reg)
            with self.assertRaises(ValueError):        # 이 종류는 SUITE·KEYS 같은 다른 관문 근거가 못 된다
                c2_host.record(f, "host-x", "G-C2-SUITE", [], inbox=inbox, register=reg)


if __name__ == "__main__":
    unittest.main()
