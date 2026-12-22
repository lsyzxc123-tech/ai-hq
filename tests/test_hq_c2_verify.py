"""PR #123 독립 검증 1차 재현 → 회귀 시험 (결함 15개, 고치기 전엔 실패)."""
import hashlib
import json
from c2_result_helper import write_result
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "dashboard"))
sys.path.insert(0, str(ROOT / "tools"))
import c2_host  # noqa: E402
import gates  # noqa: E402
from test_c2_host import SHA, Host  # noqa: E402
from test_hq_c2_gates import FP, NEVER, REAL, gate, reg  # noqa: E402

FAILR = dict(REAL, result="FAIL")
ENVS = {"host": {"fingerprint": FP}}


class GatesRound1(unittest.TestCase):
    def test_one_pass_clears_only_the_fail_it_names(self):
        f1 = dict(FAILR, basis="ai-hq-inbox:c2/a.json#" + "1" * 64)
        f2 = dict(FAILR, basis="ai-hq-inbox:c2/b.json#" + "2" * 64)
        g = gate(ev=[f1, f2, dict(REAL, replaces=0)])
        with mock.patch.object(gates, "ARTIFACT_CHECK", lambda *a: True):
            self.assertEqual(gates.gate_view(g, NEVER, ENVS)["real"], "FAIL")

    def test_unverified_pass_cannot_replace_a_fail(self):
        good = dict(REAL, basis="ai-hq-inbox:c2/good.json#" + "a" * 64)
        bad = dict(FAILR, basis="ai-hq-inbox:c2/fail.json#" + "b" * 64)
        bogus = dict(REAL, basis="ai-hq-inbox:c2/missing.json#" + "c" * 64, replaces=1)
        with mock.patch.object(gates, "ARTIFACT_CHECK", lambda p, d, r=None, a=None: p == "c2/good.json"):
            v = gates.gate_view(gate(ev=[good, bad, bogus]), NEVER, ENVS)
        self.assertFalse(v["met"]["real"])

    def test_basis_cannot_leave_the_inbox(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, d, True)
        f = d / "anything.json"
        f.write_text("{}")
        digest = hashlib.sha256(f.read_bytes()).hexdigest()
        self.assertFalse(gates.verify_artifact(f.as_posix(), digest))
        self.assertIsNone(gates.ARTIFACT.fullmatch("ai-hq-inbox:/tmp/x#" + "0" * 64))

    def test_result_file_must_say_what_the_record_says(self):
        inbox = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, inbox, True)
        (inbox / "c2").mkdir()
        f = inbox / "c2" / "r.json"

        def judge(content):
            f.write_text(json.dumps(content))
            rec = dict(REAL, basis="ai-hq-inbox:c2/r.json#" + hashlib.sha256(f.read_bytes()).hexdigest())
            with mock.patch.object(gates, "INBOX", inbox):
                return gates.gate_view(gate(ev=[rec]), NEVER, ENVS)["real"]
        ok = {"tool": "c2_host", "kind": "suite", "result": "PASS", "commit": REAL["commit"], "fingerprint": FP,
              "tool_sha": "t" * 64, "checks": [{"id": "suite", "result": "PASS"}, {"id": "protect", "result": "PASS"}]}
        for p in (mock.patch.object(gates, "TOOL_SHA_AT", lambda c: "t" * 64),
                  mock.patch.object(gates, "ATTEST_CHECK", lambda *a, **k: True)):
            p.start()
            self.addCleanup(p.stop)
        self.assertEqual(judge(ok), "PASS")
        self.assertEqual(judge(dict(ok, tool_sha="0" * 64)), "UNVERIFIED")                     # 다른 도구가 만듦
        self.assertEqual(judge(dict(ok, checks=[{"id": "suite", "result": "PASS"}])), "UNVERIFIED")  # 범위 빠짐
        self.assertEqual(judge(dict(ok, result="FAIL")), "UNVERIFIED")
        self.assertEqual(judge(dict(ok, fingerprint="0" * 64)), "UNVERIFIED")
        self.assertEqual(judge(dict(ok, commit="b" * 40)), "UNVERIFIED")

    def test_odd_input_does_not_crash(self):
        cases = [reg([gate(ev=["junk", dict(REAL, replaces=0)])]), reg([gate(checks=[{"x": 1}])]),
                 reg([gate(ev=[REAL])], envs={"host": "f" * 64})]
        for d in cases:
            try:
                errs = gates.errors(d, NEVER)
                gates.readiness(d, NEVER)
            except Exception as e:  # noqa: BLE001
                self.fail("crash: %r" % e)
            self.assertTrue(errs)

    def test_activation_approval_never_doubles_as_step_approval(self):
        g = gate("G-P8", "approval", req=["C4.entry/signed", "A3/signed"])
        steps = [{"id": s, "name": s, "state": "todo", "approval": None} for s in ("C1", "C2", "C3", "C4")]
        d = reg([g], steps=steps, acts=[{"id": "A3", "name": "a", "state": "off", "after": []}])
        self.assertTrue(any("approves one thing" in e for e in gates.errors(d, NEVER)))


class HostRound1(Host):
    def drill(self, data=None, **kw):
        return c2_host.drill(data or self.data, kw.get("protect", [self.ops]), SHA, self.digest, {"drill_jobs": 2})

    def test_drill_runs_its_own_preflight_on_its_own_directory(self):
        other = Path(self.tmp.name) / "elsewhere"
        other.mkdir()
        (other / "unrelated.txt").write_text("keep")
        res = self.drill(other)
        self.assertEqual(res["result"], "NOT_RUN")
        self.assertEqual(sorted(p.name for p in other.iterdir()), ["unrelated.txt"])   # nothing written

    def test_drill_rechecks_isolation_now(self):
        with mock.patch.object(c2_host, "CONNECT", lambda h, p: True):
            self.assertEqual(self.drill()["result"], "NOT_RUN")
        with mock.patch.dict(os.environ, {"GH_TOKEN": "x"}):
            self.assertEqual(self.drill()["result"], "NOT_RUN")
        self.assertFalse((self.data / "synthetic-queue.sqlite3").exists())

    def test_missing_or_oversized_protect_path_fails(self):
        self.assertEqual(self.check(self.pre(protect=[Path(self.tmp.name) / "typo"]), "protect"), "FAIL")
        for i in range(30):
            (self.ops / ("f%02d" % i)).write_text("x")
        with mock.patch.object(c2_host, "WALK_CAP", 5):
            self.assertEqual(self.check(self.pre(), "protect"), "FAIL")

    def test_key_and_url_named_secrets_found(self):
        for name in ("STRIPE_KEY", "OPENAI_KEY", "DATABASE_URL"):
            with mock.patch.dict(os.environ, {name: "x"}):
                self.assertEqual(self.check(self.pre(), "credentials"), "FAIL", name)

    def test_record_refuses_result_without_fingerprint_or_commit(self):
        inbox = Path(self.tmp.name) / "ai-hq-inbox"
        inbox.mkdir()
        f = inbox / "r.json"
        for content in ({"tool": "c2_host", "result": "PASS"}, {"tool": "c2_host", "result": "PASS", "fingerprint": FP},
                        [1]):
            f.write_text(json.dumps(content))
            with self.assertRaises(ValueError):
                c2_host.record(f, "c2-host", "G", [], inbox=inbox)

    def test_drill_on_missing_dir_is_not_run(self):
        self.assertEqual(self.drill(Path(self.tmp.name) / "nope")["result"], "NOT_RUN")

    def test_suite_result_and_output_stay_in_data_dir(self):
        res = c2_host.suite(self.data, [self.ops], SHA, self.digest, run=ok_run("suite"))
        self.assertEqual((res["result"], res["kind"], res["commit"]), ("PASS", "suite", SHA))
        self.assertEqual(c2_host.suite(Path(self.tmp.name) / "x", [self.ops], SHA, self.digest, run=ok_run("suite"))["result"],
                         "NOT_RUN")


def ok_run(name, seen=None):
    def run(env):
        if seen is not None:
            seen.update(env)
        Path(env["TMPDIR"]).parent.joinpath(name + ".log").write_text("Ran 5 tests in 1s\n\nOK\n")
        write_result(env, 5)
        return 0
    return run


if __name__ == "__main__":
    unittest.main()
