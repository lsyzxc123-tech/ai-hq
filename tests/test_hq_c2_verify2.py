"""PR #123 독립 검증 2차 재현 → 회귀 시험 (결함 11개)."""
import hashlib
import json
from c2_result_helper import write_result
import os
import shutil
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
from test_hq_c2_gates import APPR, FP, NEVER, REAL, gate, reg  # noqa: E402

ENVS = {"host": {"fingerprint": FP}}


def inbox_file(tc, content):
    inbox = Path(tempfile.mkdtemp())
    tc.addCleanup(shutil.rmtree, inbox, True)
    (inbox / "c2").mkdir()
    f = inbox / "c2" / "r.json"
    f.write_text(json.dumps(content))
    p = mock.patch.object(gates, "INBOX", inbox)
    p.start()
    tc.addCleanup(p.stop)
    return "ai-hq-inbox:c2/r.json#" + hashlib.sha256(f.read_bytes()).hexdigest()


class GatesRound2(unittest.TestCase):
    def test_gate_without_real_method_cannot_be_met_by_any_result(self):
        basis = inbox_file(self, {"tool": "c2_host", "kind": "preflight", "result": "PASS", "commit": "a" * 40,
                                  "fingerprint": FP})
        d = gates.load()
        for gid in ("G-P5-EVIDENCE", "G-A3-TOCTOU", "G-A4-SIGN", "G-P2-MIGRATE", "G-P8-LEAK"):
            g = next(x for x in d["gates"] if x["id"] == gid)
            g["evidence"] = [dict(REAL, basis=basis, covers=[])]
            self.assertFalse(gates.gate_view(g, NEVER, ENVS)["met"]["real"], gid)

    def test_result_kind_and_tool_bound_to_covers(self):
        good = {"tool": "c2_host", "kind": "preflight", "result": "PASS", "commit": "a" * 40, "fingerprint": FP,
                "tool_sha": "t" * 64, "checks": [{"id": c, "result": "PASS"} for c in gates.RESULT_SCOPE["preflight"]]}
        for p in (mock.patch.object(gates, "TOOL_SHA_AT", lambda c: "t" * 64),
                  mock.patch.object(gates, "ATTEST_CHECK", lambda *a, **k: True)):
            p.start()
            self.addCleanup(p.stop)
        acc = {"preflight": ["V6"], "drill": ["V5"]}
        g = gate(checks=["V5", "V6"], ev=[dict(REAL, basis=inbox_file(self, good), covers=["V5", "V6"])], accepts=acc)
        self.assertFalse(gates.gate_view(g, NEVER, ENVS)["met"]["real"])      # a preflight never proves V5
        g = gate(checks=["V6"], ev=[dict(REAL, basis=inbox_file(self, dict(good, tool=None)), covers=["V6"])],
                 accepts=acc)
        self.assertFalse(gates.gate_view(g, NEVER, ENVS)["met"]["real"])      # not a c2_host result
        g = gate(checks=["V6"], ev=[dict(REAL, basis=inbox_file(self, good), covers=["V6"])], accepts=acc)
        self.assertTrue(gates.gate_view(g, NEVER, ENVS)["met"]["real"])

    def test_replacing_pass_must_retest_what_failed(self):
        with mock.patch.object(gates, "ARTIFACT_CHECK", lambda *a: True):
            g = gate(checks=["V5"], ev=[dict(REAL, covers=["V5"]), dict(REAL, result="FAIL", covers=["V5"]),
                                         dict(REAL, covers=[], replaces=1)])
            self.assertFalse(gates.gate_view(g, NEVER, ENVS)["met"]["real"])

    def test_one_signed_approval_one_decision(self):
        sig = dict(APPR, method="audit:7")
        steps = [{"id": s, "name": s, "state": "todo", "approval": None} for s in ("C1", "C2", "C3", "C4")]
        d = reg([gate("G-P8", "approval", ["C4.entry/signed"], [sig]), gate("G-A3", "approval", ["A3/signed"], [sig])],
                steps=steps, acts=[{"id": "A3", "name": "a", "state": "off", "after": []}])
        with mock.patch.object(gates, "SIGNED_CHECK", lambda n, w=None, **k: n == 7):
            self.assertTrue(any("more than one" in e for e in gates.errors(d, NEVER)))
            self.assertFalse(gates.readiness(d, NEVER)["activations"][0]["may_activate"])
        seen = []
        g = gate("G-A3", "approval", ["A3/signed"], [sig])
        with mock.patch.object(gates, "SIGNED_CHECK", lambda n, w=None, **k: seen.append(w) or w == "G-A3"):
            self.assertTrue(gates.gate_view(g, NEVER)["met"]["signed"])
        self.assertEqual(seen, ["G-A3"] * len(seen))                          # the check knows what is approved

    def test_odd_activation_after_does_not_crash(self):
        for after in (5, [{"x": 1}]):
            d = reg([], acts=[{"id": "A3", "name": "a", "state": "off", "after": after}])
            self.assertTrue(gates.errors(d, NEVER))
            self.assertTrue(gates.readiness(d, NEVER)["broken"])


class HostRound2(Host):
    def drill(self):
        return c2_host.drill(self.data, [self.ops], SHA, self.digest, {"drill_jobs": 2})

    def test_marker_symlink_refused(self):
        victim = Path(self.tmp.name) / "victim.txt"
        victim.write_text("keep me")
        try:
            os.symlink(victim, self.data / c2_host.MARKER)
        except (OSError, NotImplementedError):
            self.skipTest("no symlinks here")
        self.assertNotEqual(self.drill()["result"], "PASS")
        self.assertEqual(victim.read_text(), "keep me")

    def test_rename_or_mode_change_in_protected_dir_detected(self):
        orig = c2_host._drill_body

        def body(data, cfg):
            (self.ops / "live.db").rename(self.ops / "live.db.moved")
            return orig(data, cfg)
        with mock.patch.object(c2_host, "_drill_body", body):
            self.assertEqual(self.check(self.drill(), "protect"), "FAIL")

    def test_out_never_inside_repo_protected_or_data(self):
        for target in (self.ops / "live.db", self.ops / "new.json", ROOT / "c2-out.json", self.data / "o.json"):
            with self.assertRaises(SystemExit):
                c2_host.main(["preflight", "--data", str(self.data), "--protect", str(self.ops), "--commit", SHA,
                              "--expect", self.digest, "--out", str(target)])
        self.assertEqual((self.ops / "live.db").read_text(), "x")
        self.assertFalse((ROOT / "c2-out.json").exists())

    def test_more_credential_files_found(self):
        for rel in (".ssh/id_rsa_prod", ".kube/config", ".claude/.credentials.json", ".pgpass",
                    ".config/gcloud/application_default_credentials.json"):
            p = self.home / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("x")
            self.assertEqual(self.check(self.pre(), "credentials"), "FAIL", rel)
            shutil.rmtree(self.home)
            self.home.mkdir()

    def test_emptied_home_env_does_not_hide_real_home(self):
        try:
            import pwd
        except ImportError:
            self.skipTest("posix only")
        real_home = Path(self.tmp.name) / "realhome"
        real_home.mkdir()
        (real_home / ".git-credentials").write_text("x")
        with mock.patch.object(c2_host, "_homes", ORIG_HOMES), \
                mock.patch.object(pwd, "getpwuid", lambda uid: type("P", (), {"pw_dir": str(real_home)})()):
            self.assertEqual(self.check(self.pre(), "credentials"), "FAIL")

    def test_admin_account_fails(self):
        with mock.patch.object(c2_host, "IS_ADMIN", lambda: True):
            self.assertEqual(self.check(self.pre(), "account"), "FAIL")
        with mock.patch.object(c2_host, "IS_ADMIN", lambda: None):
            self.assertNotEqual(self.pre()["result"], "PASS")
        if os.name != "nt":
            with mock.patch.object(os, "geteuid", lambda: 0):
                self.assertTrue(ORIG_ADMIN())

    def test_suite_temp_files_confined_to_data_dir(self):
        seen = {}
        res = c2_host.suite(self.data, [self.ops], SHA, self.digest, run=ok_run("suite", seen))
        self.assertEqual(res["result"], "PASS")
        for k in ("TMPDIR", "TEMP", "TMP"):
            self.assertTrue(Path(seen[k]).resolve().is_relative_to(self.data.resolve()), k)


def ok_run(name, seen=None):
    def run(env):
        if seen is not None:
            seen.update(env)
        Path(env["TMPDIR"]).parent.joinpath(name + ".log").write_text("Ran 5 tests in 1s\n\nOK\n")
        write_result(env, 5)
        return 0
    return run


ORIG_HOMES = c2_host._homes
ORIG_ADMIN = c2_host._is_admin

if __name__ == "__main__":
    unittest.main()
